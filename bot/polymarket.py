"""Polymarket: find the active BTC 15-minute Up/Down market, read its order book and its result."""
import json

from .http import get_json

SLUG_FMT = "btc-updown-15m-{start}"


def _maybe_json(v):
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return v
    return v


def parse_market(raw, start_ts):
    """Turn a Gamma API market dict into the few fields we need."""
    outcomes = _maybe_json(raw.get("outcomes")) or ["Up", "Down"]
    tokens = _maybe_json(raw.get("clobTokenIds")) or []
    if len(tokens) < 2:
        raise ValueError("market has no token ids")
    names = [str(o).strip().lower() for o in outcomes]
    up_i = names.index("up") if "up" in names else 0
    down_i = names.index("down") if "down" in names else 1
    return {
        "start": start_ts,
        "slug": raw.get("slug") or SLUG_FMT.format(start=start_ts),
        "condition_id": raw.get("conditionId"),
        "up_token": tokens[up_i],
        "down_token": tokens[down_i],
        "up_index": up_i,
    }


async def fetch_market(session, gamma, start_ts):
    slug = SLUG_FMT.format(start=start_ts)
    data = await get_json(session, f"{gamma}/markets", {"slug": slug})
    if isinstance(data, dict):
        data = data.get("markets") or data.get("data") or []
    if not data:
        raise RuntimeError(f"market not found for slug {slug}")
    return parse_market(data[0], start_ts)


def parse_book(raw):
    bids = [(float(x["price"]), float(x["size"])) for x in raw.get("bids", [])]
    asks = [(float(x["price"]), float(x["size"])) for x in raw.get("asks", [])]
    best_bid = max((p for p, _ in bids), default=None)
    best_ask = min((p for p, _ in asks), default=None)
    ask_depth = 0.0
    if best_ask is not None:
        # dollars available within 2 cents of the best ask
        ask_depth = sum(p * s for p, s in asks if p <= best_ask + 0.02)
    return {"bid": best_bid, "ask": best_ask, "ask_depth_usd": ask_depth}


async def fetch_book(session, clob, token_id):
    raw = await get_json(session, f"{clob}/book", {"token_id": token_id})
    return parse_book(raw)


def parse_resolution(raw_list):
    """Return True if Up won, False if Down won, None if not resolved yet."""
    if not raw_list:
        return None
    m = raw_list[0]
    if not m.get("closed"):
        return None
    prices = _maybe_json(m.get("outcomePrices"))
    if not prices or len(prices) < 2:
        return None
    names = [str(o).strip().lower() for o in (_maybe_json(m.get("outcomes")) or ["Up", "Down"])]
    up_index = names.index("up") if "up" in names else 0
    up_p = float(prices[up_index])
    if up_p >= 0.99:
        return True
    if up_p <= 0.01:
        return False
    return None


async def fetch_resolution(session, gamma, slug):
    data = await get_json(session, f"{gamma}/markets", {"slug": slug})
    if isinstance(data, dict):
        data = data.get("markets") or data.get("data") or []
    return parse_resolution(data)
