"""Run this FIRST on your server: python -m bot.check

Part 1 tests that each data source is reachable from this machine.
Part 2 shows the live market, strike proxy, factors and what the model thinks right now.
It does not log anything, send Telegram messages or place bets.
"""
import asyncio
import time

import aiohttp

from . import engine, polymarket
from .config import load_config
from .http import get_json
from .main import State, collect

TESTS = [
    ("Binance spot", "spot", "/api/v3/ping", None),
    ("Binance futures", "futures", "/fapi/v1/ping", None),
    ("Polymarket Gamma", "gamma", "/markets", {"limit": 1}),
    ("Polymarket CLOB", "clob", "/time", None),
    ("Polymarket data API", "data", "/v2/trades", {"limit": 1}),
    ("Hyperliquid", "hyperliquid", None, None),
]


async def main():
    cfg = load_config()
    async with aiohttp.ClientSession() as s:
        print("PART 1: connectivity")
        for name, key, path, params in TESTS:
            if path is None:
                print(f"  {name:22s} (skipped, only needed if you add Hyperliquid wallets)")
                continue
            try:
                await get_json(s, cfg["hosts"][key] + path, params, retries=0)
                print(f"  {name:22s} OK")
            except Exception as e:
                print(f"  {name:22s} FAIL  {e}")
        print("\nPART 2: live view of the current 15-minute window")
        now = time.time()
        win = cfg["window_seconds"]
        start = int(now // win * win)
        end = start + win
        st = State()
        try:
            st.market = await polymarket.fetch_market(s, cfg["hosts"]["gamma"], start)
            print(f"  market: {st.market['slug']}")
        except Exception as e:
            print(f"  market lookup FAILED: {e}")
            print("  (The bot can still log predictions, but it cannot compute edge without the market.)")
        snap, errors = await collect(s, cfg, st, start, now)
        for k, v in errors.items():
            print(f"  data problem [{k}]: {v}")
        res = engine.evaluate(snap, cfg, end - time.time(), time.time())
        if not res["ok"]:
            print("  cannot score right now:", res["reason"])
            return
        print(f"  seconds left: {end - time.time():.0f}")
        print(f"  BTC {res['price']:,.1f} | strike proxy (Binance 1m open at window start) {res['strike']:,.1f}")
        print(f"  1-minute volatility {res['sigma'] * 100:.3f}% | baseline P(up) {res['p_base']:.3f} "
              f"| adjusted P(up) {res['p_up']:.3f}")
        for k, v in res["features"].items():
            print(f"    factor {k:20s} {v:+.3f}  (weight {cfg['weights'].get(k, 0)})")
        if res["missing"]:
            print("  missing factors:", ", ".join(res["missing"]))
        print(f"  best side {res['side']} ask {res['ask']} edge {res['edge']} -> "
              f"{'WOULD ALERT' if res['skipped_reason'] is None else 'skip: ' + res['skipped_reason']}")
        print("\nCompare the strike proxy with 'Price to beat' on the Polymarket page for this market.")

        print("\nPART 3: what the PRE-WINDOW call would be right now (next window start "
              f"{end}, market opens in {end - time.time():.0f}s)")
        try:
            st.next_market = await polymarket.fetch_market(s, cfg["hosts"]["gamma"], end)
            print(f"  next market: {st.next_market['slug']}")
        except Exception as e:
            print(f"  next market lookup: {e} (normal if Polymarket has not created it yet)")
        snap2, errors2 = await collect(s, cfg, st, end, time.time(), use_next=True)
        for k, v in errors2.items():
            print(f"  data problem [{k}]: {v}")
        pre = engine.evaluate(snap2, cfg, 0, end, pre=True)
        if pre["ok"]:
            print(f"  CALL: {pre['side']} | P(up) {pre['p_up']:.3f} | ask {pre['ask']} | edge {pre['edge']} | "
                  f"{'BET' if pre['skipped_reason'] is None else 'no bet: ' + pre['skipped_reason']}")
        else:
            print("  cannot score:", pre["reason"])


if __name__ == "__main__":
    asyncio.run(main())
