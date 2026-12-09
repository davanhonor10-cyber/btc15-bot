"""Features, probability model and bet decision. Pure functions, easy to test."""
import math
import statistics

from .news import in_macro_blackout

SIGMA_FLOOR = 0.0003  # minimum assumed 1-minute volatility (0.03%)


def norm_cdf(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def clip(x, lo, hi):
    return max(lo, min(hi, x))


def logit(p):
    return math.log(p / (1.0 - p))


def sigmoid(x):
    return 1.0 / (1.0 + math.exp(-x))


def baseline_prob(price, strike, sigma_1m, seconds_left):
    """Probability that price finishes at or above strike, assuming a driftless random walk."""
    minutes = max(seconds_left, 1.0) / 60.0
    sig = max(sigma_1m, SIGMA_FLOOR) * math.sqrt(minutes)
    z = math.log(price / strike) / sig
    return clip(norm_cdf(z), 0.02, 0.98)


def adjust_prob(p, factors, weights, cap):
    """Nudge the baseline in logit space by the weighted factors (each -1..+1)."""
    adj = sum(weights.get(k, 0.0) * v for k, v in factors.items())
    adj = clip(adj, -cap, cap)
    return sigmoid(logit(p) + adj), adj


def build_features(snap, cfg):
    """Return (features dict, sigma_1m, price, missing list). Missing factors become 0."""
    missing = []
    ks = snap["klines"]
    closed = ks[:-1] if len(ks) > 1 else ks
    closes = [k["c"] for k in closed]
    rets = [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes))]
    sigma = statistics.pstdev(rets) if len(rets) >= 5 else SIGMA_FLOOR
    sigma = max(sigma, SIGMA_FLOOR)

    d = snap["depth"]
    best_bid, best_ask = d["bids"][0][0], d["asks"][0][0]
    price = (best_bid + best_ask) / 2.0

    f = {}
    # order book imbalance, top 10 levels each side
    b = sum(q for _, q in d["bids"][:10])
    a = sum(q for _, q in d["asks"][:10])
    f["book_imbalance"] = (b - a) / (b + a) if (a + b) > 0 else 0.0

    # taker flow over the last 3 one-minute candles (including the live one)
    recent = ks[-3:]
    vol = sum(k["v"] for k in recent)
    f["taker_flow"] = clip(sum(2 * k["tb"] - k["v"] for k in recent) / vol, -1, 1) if vol > 0 else 0.0

    # 5-minute momentum measured in units of expected 5-minute volatility
    if len(closes) >= 5:
        mom = math.log(price / closes[-5]) / (sigma * math.sqrt(5))
        f["momentum"] = math.tanh(mom / 2.0)
    else:
        f["momentum"] = 0.0
        missing.append("momentum")

    w = cfg["whales"]
    big = snap.get("big")
    if big is None:
        f["binance_big_trades"] = 0.0
        missing.append("binance_big_trades")
    else:
        f["binance_big_trades"] = math.tanh((big[0] - big[1]) / w["binance_scale_usd"])

    fut = snap.get("fut")
    if fut is None or fut.get("funding") is None:
        f["funding"] = 0.0
        missing.append("funding")
    else:
        # very positive funding means crowded longs, so lean slightly the other way
        f["funding"] = -math.tanh(fut["funding"] / 0.0005)

    pw = snap.get("poly_whale")
    if pw is None:
        f["poly_whales"] = 0.0
        missing.append("poly_whales")
    else:
        f["poly_whales"] = math.tanh(pw[0] / w["poly_scale_usd"])

    if w.get("tracked_wallets"):
        tw = snap.get("tracked")
        if tw is None:
            f["tracked_wallets"] = 0.0
            missing.append("tracked_wallets")
        else:
            f["tracked_wallets"] = math.tanh(tw[0] / w["tracked_scale_usd"])
    else:
        f["tracked_wallets"] = 0.0

    if w.get("hyperliquid_wallets"):
        hl = snap.get("hl")
        f["hyperliquid"] = math.tanh(hl / 20e6) if hl is not None else 0.0
        if hl is None:
            missing.append("hyperliquid")
    else:
        f["hyperliquid"] = 0.0

    if cfg["news"]["enabled"]:
        n = snap.get("news")
        if n is None:
            f["news"] = 0.0
            missing.append("news")
        else:
            f["news"] = clip(n, -1, 1)
    else:
        f["news"] = 0.0

    return f, sigma, price, missing


def confidence_label(p_side):
    if p_side >= 0.70:
        return "High"
    if p_side >= 0.62:
        return "Medium"
    return "Low"


def decide(p_up, book_up, book_down, cfg, in_blackout):
    """Pick the better side and apply the no-trade filters.

    Returns dict with side, p_side, ask, edge, spread, skipped_reason (None means the bet qualifies).
    """
    dc = cfg["decision"]
    options = []
    for side, p, book in (("UP", p_up, book_up), ("DOWN", 1.0 - p_up, book_down)):
        if book and book.get("ask") is not None:
            options.append((p - book["ask"] - dc["fee_buffer"], side, p, book))
    if not options:
        return {"side": "UP" if p_up >= 0.5 else "DOWN", "p_side": max(p_up, 1 - p_up), "ask": None,
                "edge": None, "spread": None, "skipped_reason": "no_polymarket_book"}
    options.sort(key=lambda x: x[0], reverse=True)
    edge, side, p_side, book = options[0]
    ask = book["ask"]
    spread = (ask - book["bid"]) if book.get("bid") is not None else None

    reason = None
    if in_blackout:
        reason = "macro_event_blackout"
    elif p_side < dc["min_prob"]:
        reason = "prob_below_min"
    elif edge < dc["min_edge"]:
        reason = "edge_below_min"
    elif ask > dc["max_ask"]:
        reason = "ask_too_high"
    elif spread is not None and spread > dc["max_spread"]:
        reason = "spread_too_wide"
    elif book.get("ask_depth_usd", 0) < dc["min_ask_depth_usd"]:
        reason = "thin_book"
    return {"side": side, "p_side": p_side, "ask": ask, "edge": edge, "spread": spread,
            "skipped_reason": reason}


def evaluate(snap, cfg, seconds_left, now_ts, pre=False):
    """Full pipeline for one checkpoint. Returns a result dict (never raises on missing optional data).

    pre=True is the "before the window starts" mode: there is no strike yet, so the baseline is a
    coin flip (0.5) and the whole call comes from the factors (flow, book, momentum, whales, news).
    """
    if not snap.get("klines") or not snap.get("depth") or (not pre and snap.get("strike") is None):
        return {"ok": False, "reason": "missing_core_data"}
    feats, sigma, price, missing = build_features(snap, cfg)
    if pre:
        strike = price
        p_base = 0.5
        pw = cfg["pre_window"]
        cfg = {**cfg, "decision": {**cfg["decision"], "min_prob": pw["min_prob"], "min_edge": pw["min_edge"]}}
    else:
        strike = snap["strike"]
        p_base = baseline_prob(price, strike, sigma, seconds_left)
    p_up, adj = adjust_prob(p_base, feats, cfg["weights"], cfg["logit_cap"])
    blackout = in_macro_blackout(now_ts, cfg["decision"].get("macro_events_utc"),
                                 cfg["decision"]["macro_blackout_minutes"])
    dec = decide(p_up, snap.get("book_up"), snap.get("book_down"), cfg, blackout)
    dc = cfg["decision"]
    max_ask_to_bet = dec["p_side"] - dc["fee_buffer"] - dc["min_edge"]
    return {"ok": True, "price": price, "strike": strike, "sigma": sigma, "p_base": p_base,
            "p_up": p_up, "adj": adj, "features": feats, "missing": missing,
            "max_ask_to_bet": max_ask_to_bet, **dec}
