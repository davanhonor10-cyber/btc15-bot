"""Main loop: find the active 15m market, predict at each checkpoint, log everything, alert on edge."""
import argparse
import asyncio
import logging
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import aiohttp

from . import binance, engine, news, notify, polymarket, whales
from .config import load_config
from .report import build_report, _paper_pnl
from .store import Store

log = logging.getLogger("bot")

FACTOR_LABELS = {
    "book_imbalance": "book", "taker_flow": "flow", "momentum": "momentum", "funding": "funding",
    "binance_big_trades": "big trades", "poly_whales": "poly whales", "tracked_wallets": "tracked wallets",
    "hyperliquid": "hyperliquid", "news": "news",
}


class State:
    def __init__(self):
        self.window = None
        self.market = None
        self.market_try = 0.0
        self.next_market = None
        self.next_try = 0.0
        self.pre_done = set()
        self.strike = None
        self.done = set()
        self.news_items = []
        self.news_ts = 0.0
        self.last_ok = time.time()
        self.warned = False
        self.summary_day = None
        self.limit_warned_day = None
        self.resolve_try = {}


def next_checkpoint(now, end, done, checkpoints, grace=30):
    """Earliest checkpoint not yet handled. Checkpoints we missed by more than `grace` seconds are dropped."""
    for cp in sorted(checkpoints, reverse=True):
        if cp in done:
            continue
        t = end - cp
        if now > t + grace:
            done.add(cp)
            continue
        return cp, t
    return None, None


def clock(ts, tz):
    return datetime.fromtimestamp(ts, tz).strftime("%H:%M")


def format_alert(res, cfg, seconds_left, end_ts, slug):
    tz = ZoneInfo(cfg["telegram"]["timezone"])
    st = cfg["staking"]
    stake = min(st["bankroll_usd"] * st["stake_pct"], st["bankroll_usd"] * st["max_stake_pct"])
    diff = res["price"] - res["strike"]
    parts = []
    for k, label in FACTOR_LABELS.items():
        if cfg["weights"].get(k, 0) > 0:
            parts.append(f"{label} {res['features'][k]:+.2f}")
    mins, secs = divmod(int(seconds_left), 60)
    lines = [
        f"BTC 15m | ends {clock(end_ts, tz)} | {mins}:{secs:02d} left",
        f"BET: {res['side']} | model {res['p_side'] * 100:.0f}% | Polymarket ask {res['ask'] * 100:.0f}c | "
        f"edge {res['edge'] * 100:+.1f} pts after {cfg['decision']['fee_buffer'] * 100:.0f} pt fee buffer | "
        f"confidence {engine.confidence_label(res['p_side'])}",
        f"BTC {res['price']:,.0f} vs strike ~{res['strike']:,.0f} ({diff:+,.0f}, Binance proxy)",
        "Factors: " + ", ".join(parts),
        f"Skip if the {res['side']} ask is above {res['max_ask_to_bet'] * 100:.0f}c.",
        f"Suggested stake: ${stake:.2f}",
        "CHECK the 'price to beat' on Polymarket before betting. It can differ from Binance by a few dollars.",
        f"https://polymarket.com/event/{slug}",
    ]
    if res.get("missing"):
        lines.append("Missing data: " + ", ".join(res["missing"]))
    return "\n".join(lines)


def local_day_start(now_ts, tz):
    d = datetime.fromtimestamp(now_ts, tz).replace(hour=0, minute=0, second=0, microsecond=0)
    return d.timestamp()


def handle_checkpoint(cfg, store, st, start, end, cp, res, now):
    """Log the prediction and return alert text if this one should be alerted. Pure of network calls."""
    left = end - now
    slug = st.market["slug"] if st.market else None
    text = None
    if (cp in cfg["alert_checkpoints"] and res.get("skipped_reason") is None
            and not store.window_alerted(start)):
        tz = ZoneInfo(cfg["telegram"]["timezone"])
        day0 = local_day_start(now, tz)
        if store.alerted_losses_since(day0) >= cfg["staking"]["max_daily_losses"]:
            if st.limit_warned_day != day0:
                st.limit_warned_day = day0
                text = ("Daily loss limit reached. No more alerts today. "
                        "Stop for the day and come back tomorrow.")
                store.add_prediction(start, cp, now, left, res, slug, alerted=False)
                return text
        else:
            text = format_alert(res, cfg, left, end, slug)
    store.add_prediction(start, cp, now, left, res, slug, alerted=text is not None)
    return text


def format_pre_alert(res, cfg, next_start, now, slug, is_bet, note=None):
    tz = ZoneInfo(cfg["telegram"]["timezone"])
    st = cfg["staking"]
    dc = cfg["decision"]
    stake = min(st["bankroll_usd"] * st["stake_pct"], st["bankroll_usd"] * st["max_stake_pct"])
    mins, secs = divmod(max(int(next_start - now), 0), 60)
    parts = [f"{label} {res['features'][k]:+.2f}" for k, label in FACTOR_LABELS.items()
             if cfg["weights"].get(k, 0) > 0]
    lines = [
        f"NEXT BTC 15m window starts {clock(next_start, tz)} (in {mins}:{secs:02d})",
        f"CALL: {res['side']} | model {res['p_side'] * 100:.0f}% | "
        f"confidence {engine.confidence_label(res['p_side'])}",
    ]
    if res.get("ask") is not None:
        pw = cfg["pre_window"]
        lines.append(f"Polymarket {res['side']} ask {res['ask'] * 100:.0f}c | edge {res['edge'] * 100:+.1f} pts "
                     f"after {dc['fee_buffer'] * 100:.0f} pt fee buffer")
        if is_bet:
            max_ask = res["p_side"] - dc["fee_buffer"] - pw["min_edge"]
            lines.append(f"VERDICT: BET {res['side']}. Suggested stake ${stake:.2f}. "
                         f"Skip if the ask is above {max_ask * 100:.0f}c.")
        else:
            why = note or res.get("skipped_reason") or "no edge"
            lines.append(f"VERDICT: NO EDGE, skip this window ({why}).")
    else:
        lines.append("Polymarket price for the next market is not available yet.")
        lines.append("VERDICT: no edge check possible, treat as skip unless you can see a good price.")
    lines.append(f"BTC now {res['price']:,.0f}")
    lines.append("Factors: " + ", ".join(parts))
    lines.append("There is no strike yet, so this call is only flow, book, momentum, whales and news. "
                 "Expect it to be close to a coin flip.")
    if res.get("missing"):
        lines.append("Missing data: " + ", ".join(res["missing"]))
    lines.append(f"https://polymarket.com/event/{slug}")
    return "\n".join(lines)


def handle_pre(cfg, store, st, next_start, res, now):
    """Log the pre-window call and return the message to send (or None)."""
    pw = cfg["pre_window"]
    slug = st.next_market["slug"] if st.next_market else polymarket.SLUG_FMT.format(start=next_start)
    is_bet = res.get("skipped_reason") is None
    note = None
    if is_bet:
        tz = ZoneInfo(cfg["telegram"]["timezone"])
        if store.alerted_losses_since(local_day_start(now, tz)) >= cfg["staking"]["max_daily_losses"]:
            is_bet, note = False, "daily loss limit reached, stop for today"
    text = format_pre_alert(res, cfg, next_start, now, slug, is_bet, note) if (is_bet or pw["always_send"]) else None
    store.add_prediction(next_start, -int(pw["seconds_before_start"]), now, next_start - now, res, slug,
                         alerted=is_bet)
    return text


async def collect(s, cfg, st, start, now, use_next=False):
    """Gather all data. use_next=True is the pre-window mode: no strike, and the Polymarket
    data comes from the NEXT market (whales since shortly before its start)."""
    h, sym, w = cfg["hosts"], cfg["symbol"], cfg["whales"]
    m = st.next_market if use_next else st.market
    need_strike = not use_next
    whale_since = start - 1200 if use_next else start
    calls = {
        "klines": binance.klines(s, h["spot"], sym, "1m", 31),
        "depth": binance.depth(s, h["spot"], sym, 20),
        "big": binance.big_trades(s, h["spot"], sym, int((now - 120) * 1000), w["binance_min_trade_usd"]),
        "fut": binance.futures(s, h["futures"], sym),
    }
    if need_strike and st.strike is None:
        calls["strike"] = binance.price_at_open(s, h["spot"], sym, start)
    if m:
        calls["book_up"] = polymarket.fetch_book(s, h["clob"], m["up_token"])
        calls["book_down"] = polymarket.fetch_book(s, h["clob"], m["down_token"])
        calls["poly_whale"] = whales.market_whale_flow(s, h["data"], m["condition_id"], whale_since,
                                                       w["poly_min_trade_usd"])
        if w["tracked_wallets"]:
            calls["tracked"] = whales.tracked_flow(s, h["data"], w["tracked_wallets"], m["condition_id"],
                                                   whale_since)
    if w["hyperliquid_wallets"]:
        calls["hl"] = whales.hyperliquid_net_btc(s, h["hyperliquid"], w["hyperliquid_wallets"])

    names = list(calls)
    results = await asyncio.gather(*calls.values(), return_exceptions=True)
    snap, errors = {"ts": now}, {}
    for n, r in zip(names, results):
        if isinstance(r, Exception):
            snap[n] = None
            errors[n] = str(r)[:140]
        else:
            snap[n] = r
    if need_strike:
        if st.strike is None and snap.get("strike") is not None:
            st.strike = snap["strike"]
        snap["strike"] = st.strike
    else:
        snap["strike"] = None

    if cfg["news"]["enabled"]:
        if now - st.news_ts > cfg["news"]["refresh_seconds"]:
            st.news_ts = now
            items = await news.fetch_headlines(s, cfg["news"]["feeds"])
            if items:
                st.news_items = items
        snap["news"] = (news.score_headlines(st.news_items, now, cfg["news"]["max_age_minutes"] * 60)
                        if st.news_items else None)
    return snap, errors


async def resolve_windows(s, cfg, store, st, now):
    h, sym = cfg["hosts"], cfg["symbol"]
    tz = ZoneInfo(cfg["telegram"]["timezone"])
    for w in store.unresolved_windows(now, cfg["window_seconds"]):
        ws = w["window_start"]
        end = ws + cfg["window_seconds"]
        if now < end + 20 or now - st.resolve_try.get(ws, 0) < 20:
            continue
        st.resolve_try[ws] = now
        up, source = None, None
        if w.get("slug"):
            try:
                up = await polymarket.fetch_resolution(s, h["gamma"], w["slug"])
                source = "polymarket"
            except Exception:
                up = None
        final = None
        try:
            final = await binance.price_at_close(s, h["spot"], sym, end)
        except Exception:
            pass
        if up is None and now > end + 240 and final is not None:
            try:
                strike = await binance.price_at_open(s, h["spot"], sym, ws)
            except Exception:
                strike = w.get("strike")
            if strike:
                up, source = final >= strike, "binance_proxy"
        if up is None:
            continue
        store.set_outcome(ws, w.get("strike"), final, up, source)
        row = store.alerted_row(ws)
        if row:
            won = (row["side"] == "UP") == up
            pnl = _paper_pnl({**row, "outcome_up": 1 if up else 0}, cfg["paper_fee_per_share"])
            msg = (f"Result for window ending {clock(end, tz)}: {'UP' if up else 'DOWN'} won. "
                   f"Alert ({row['side']} at {row['ask'] * 100:.0f}c) {'WON' if won else 'LOST'}. "
                   f"Paper P/L {pnl:+.2f} per share. (result source: {source})")
            await notify.send(s, cfg, msg)


async def run(cfg):
    store = Store(cfg["db_path"])
    st = State()
    tz = ZoneInfo(cfg["telegram"]["timezone"])
    win = cfg["window_seconds"]
    async with aiohttp.ClientSession() as s:
        now = time.time()
        loc = datetime.fromtimestamp(now, tz)
        if loc.hour >= cfg["telegram"]["daily_summary_hour_local"]:
            st.summary_day = loc.date()  # first summary is tomorrow morning
        await notify.send(s, cfg, "BTC15 bot started. Alert-only mode: it never places bets. "
                                  "Every prediction is logged for the scorecard.")
        last_ping = 0.0
        while True:
            try:
                now = time.time()
                start = int(now // win * win)
                end = start + win
                if st.window != start:
                    nm = st.next_market
                    st.window, st.strike, st.done = start, None, set()
                    st.market = nm if (nm and nm["start"] == start) else None
                    st.next_market = None
                    st.market_try = st.next_try = 0.0
                    st.pre_done = {p for p in st.pre_done if p >= start}
                if st.market is None and now - st.market_try > 10:
                    st.market_try = now
                    try:
                        st.market = await polymarket.fetch_market(s, cfg["hosts"]["gamma"], start)
                        log.info("market found: %s", st.market["slug"])
                    except Exception as e:
                        log.warning("market lookup failed: %s", e)

                pw = cfg["pre_window"]
                if pw["enabled"]:
                    if (st.next_market is None and end - now <= max(240, pw["seconds_before_start"] + 120)
                            and now - st.next_try > 10):
                        st.next_try = now
                        try:
                            st.next_market = await polymarket.fetch_market(s, cfg["hosts"]["gamma"], end)
                            log.info("next market found: %s", st.next_market["slug"])
                        except Exception as e:
                            log.warning("next market lookup failed: %s", e)
                    t_pre = end - pw["seconds_before_start"]
                    if end not in st.pre_done and t_pre <= now <= t_pre + 30:
                        st.pre_done.add(end)
                        snap, errors = await collect(s, cfg, st, end, now, use_next=True)
                        if errors:
                            log.warning("pre-window data problems: %s", errors)
                        res = engine.evaluate(snap, cfg, 0, end, pre=True)
                        if res["ok"]:
                            st.last_ok = time.time()
                            text = handle_pre(cfg, store, st, end, res, time.time())
                            log.info("PRE next=%s p_up=%.3f side=%s edge=%s skip=%s", end, res["p_up"],
                                     res["side"], res["edge"], res["skipped_reason"])
                            if text:
                                await notify.send(s, cfg, text)
                        else:
                            log.warning("pre-window call not scored: %s", res["reason"])
                        continue

                cp, t = next_checkpoint(now, end, st.done, cfg["checkpoints_seconds_left"])
                if cp is not None and now >= t:
                    st.done.add(cp)
                    snap, errors = await collect(s, cfg, st, start, now)
                    if errors:
                        log.warning("checkpoint %ss data problems: %s", cp, errors)
                    now2 = time.time()
                    res = engine.evaluate(snap, cfg, end - now2, now2)
                    if res["ok"]:
                        st.last_ok = now2
                        text = handle_checkpoint(cfg, store, st, start, end, cp, res, now2)
                        log.info("cp=%s p_base=%.3f p_up=%.3f side=%s edge=%s skip=%s", cp, res["p_base"],
                                 res["p_up"], res["side"], res["edge"], res["skipped_reason"])
                        if text:
                            await notify.send(s, cfg, text)
                    else:
                        log.warning("checkpoint %ss not scored: %s", cp, res["reason"])
                    continue

                if now - last_ping >= 30:
                    last_ping = now
                    try:
                        await binance.klines(s, cfg["hosts"]["spot"], cfg["symbol"], "1m", 1)
                        st.last_ok = now
                    except Exception as e:
                        log.warning("health ping failed: %s", e)

                await resolve_windows(s, cfg, store, st, now)

                if now - st.last_ok > cfg["health_stale_seconds"] and not st.warned:
                    st.warned = True
                    await notify.send(s, cfg, "WARNING: BTC15 bot has had no good market data for "
                                              f"{int(now - st.last_ok)}s. Check the VPS and logs.")
                elif st.warned and now - st.last_ok < 60:
                    st.warned = False
                    await notify.send(s, cfg, "BTC15 bot data feed recovered.")

                loc = datetime.fromtimestamp(now, tz)
                if (loc.hour >= cfg["telegram"]["daily_summary_hour_local"]
                        and st.summary_day != loc.date()):
                    st.summary_day = loc.date()
                    await notify.send(s, cfg, build_report(store, now - 86400, cfg, "Daily summary (24h)"))
            except Exception:
                log.exception("loop error")
                await asyncio.sleep(4)
            await asyncio.sleep(1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config.yaml")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    asyncio.run(run(load_config(a.config)))


if __name__ == "__main__":
    main()
