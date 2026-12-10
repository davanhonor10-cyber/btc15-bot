"""Whale signals: big Polymarket trades, tracked wallets, optional Hyperliquid positions."""
from .http import get_json, post_json


def signed_usd(trade):
    """+usd if the trade is bullish for BTC (buy Up / sell Down), -usd if bearish."""
    usd = float(trade["size"]) * float(trade["price"])
    outcome = str(trade.get("outcome", "")).strip().lower()
    side = str(trade.get("side", "")).upper()
    if outcome not in ("up", "down") or side not in ("BUY", "SELL"):
        return 0.0
    bullish = (outcome == "up") == (side == "BUY")
    return usd if bullish else -usd


def rows(resp):
    """Polymarket Data API v2 wraps rows as {"data": [...], "pagination": {...}}. Also accept a bare list."""
    if isinstance(resp, dict):
        return resp.get("data") or []
    return resp or []


def net_flow(trades, condition_id, since_ts, min_usd=0.0):
    """Net bullish minus bearish USD for trades in one market since since_ts."""
    net = 0.0
    count = 0
    for t in trades:
        tc = t.get("condition_id") or t.get("conditionId")   # v2 uses snake_case, v1 used camelCase
        if condition_id and tc is not None and str(tc).lower() != str(condition_id).lower():
            continue
        if float(t.get("timestamp", 0)) < since_ts:
            continue
        usd = abs(signed_usd(t))
        if usd < min_usd or usd == 0:
            continue
        net += signed_usd(t)
        count += 1
    return net, count


async def market_whale_flow(session, data_host, condition_id, since_ts, min_usd):
    # Data API v2 (v1 was retired on 2 Nov 2026): market filter is `condition`, rows are in `data`.
    resp = await get_json(session, f"{data_host}/v2/trades", {"condition": condition_id, "limit": 1000})
    return net_flow(rows(resp), condition_id, since_ts, min_usd)


async def tracked_flow(session, data_host, wallets, condition_id, since_ts):
    total, n = 0.0, 0
    for w in wallets:
        try:
            resp = await get_json(session, f"{data_host}/v2/trades",
                                  {"user": w, "start": int(since_ts), "limit": 100, "taker_only": "false"})
        except Exception:
            continue
        net, c = net_flow(rows(resp), condition_id, since_ts, 0.0)
        total += net
        n += c
    return total, n


async def hyperliquid_net_btc(session, host, wallets):
    """Net BTC perp notional (long positive) across the given Hyperliquid wallets."""
    net = 0.0
    for w in wallets:
        try:
            d = await post_json(session, f"{host}/info", {"type": "clearinghouseState", "user": w})
        except Exception:
            continue
        for ap in d.get("assetPositions", []):
            pos = ap.get("position", {})
            if pos.get("coin") == "BTC":
                net += float(pos.get("positionValue", 0)) * (1 if float(pos.get("szi", 0)) >= 0 else -1)
    return net
