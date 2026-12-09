"""Binance public market data (no API key needed)."""
from .http import get_json


def parse_klines(raw):
    out = []
    for k in raw:
        out.append({
            "t": int(k[0]), "o": float(k[1]), "h": float(k[2]), "l": float(k[3]),
            "c": float(k[4]), "v": float(k[5]), "close_t": int(k[6]), "tb": float(k[9]),
        })
    return out


async def klines(session, base, symbol, interval="1m", limit=31, start_ms=None):
    params = {"symbol": symbol, "interval": interval, "limit": limit}
    if start_ms is not None:
        params["startTime"] = start_ms
    return parse_klines(await get_json(session, f"{base}/api/v3/klines", params))


async def depth(session, base, symbol, limit=20):
    d = await get_json(session, f"{base}/api/v3/depth", {"symbol": symbol, "limit": limit})
    bids = [(float(p), float(q)) for p, q in d["bids"]]
    asks = [(float(p), float(q)) for p, q in d["asks"]]
    return {"bids": bids, "asks": asks}


def split_big_trades(trades, min_usd):
    """Sum aggressive-buy and aggressive-sell notional of trades at least min_usd."""
    buy = sell = 0.0
    for t in trades:
        usd = float(t["p"]) * float(t["q"])
        if usd < min_usd:
            continue
        if t["m"]:      # buyer is the maker, so the seller was the aggressor
            sell += usd
        else:
            buy += usd
    return buy, sell


async def big_trades(session, base, symbol, since_ms, min_usd):
    trades = await get_json(
        session, f"{base}/api/v3/aggTrades",
        {"symbol": symbol, "startTime": since_ms, "limit": 1000},
    )
    return split_big_trades(trades, min_usd)


async def futures(session, fbase, symbol):
    """Funding rate, open interest and global long/short ratio. Each part is optional."""
    out = {"funding": None, "open_interest": None, "ls_ratio": None}
    try:
        d = await get_json(session, f"{fbase}/fapi/v1/premiumIndex", {"symbol": symbol})
        out["funding"] = float(d["lastFundingRate"])
    except Exception:
        pass
    try:
        d = await get_json(session, f"{fbase}/fapi/v1/openInterest", {"symbol": symbol})
        out["open_interest"] = float(d["openInterest"])
    except Exception:
        pass
    try:
        d = await get_json(session, f"{fbase}/futures/data/globalLongShortAccountRatio",
                           {"symbol": symbol, "period": "5m", "limit": 1})
        out["ls_ratio"] = float(d[-1]["longShortRatio"])
    except Exception:
        pass
    if all(v is None for v in out.values()):
        raise RuntimeError("no futures data available")
    return out


async def price_at_open(session, base, symbol, ts):
    """Open price of the 1m candle that starts at ts (used as the window's strike proxy)."""
    ks = await klines(session, base, symbol, "1m", 1, start_ms=int(ts * 1000))
    if not ks or ks[0]["t"] != int(ts * 1000):
        raise RuntimeError("strike candle not available")
    return ks[0]["o"]


async def price_at_close(session, base, symbol, end_ts):
    """Close of the 1m candle that ends at end_ts (the last minute of the window)."""
    ks = await klines(session, base, symbol, "1m", 1, start_ms=int((end_ts - 60) * 1000))
    if not ks or ks[0]["t"] != int((end_ts - 60) * 1000):
        raise RuntimeError("closing candle not available")
    return ks[0]["c"]
