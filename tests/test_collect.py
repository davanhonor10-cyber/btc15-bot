"""Integration test: run the real HTTP code paths against a fake local server that mimics the APIs."""
import asyncio
import json
import time

import aiohttp
from aiohttp import web

from bot import engine, polymarket
from bot.config import load_config
from bot.main import State, collect, resolve_windows
from bot.store import Store

TOK_UP, TOK_DOWN, COND = "111", "222", "0xcond"


def candle(t, o, c, v=10.0, tb=6.0):
    return [t, str(o), str(max(o, c)), str(min(o, c)), str(c), str(v), t + 59999, "0", 100, str(tb), "0", "0"]


async def klines(request):
    q = request.query
    if "startTime" in q:
        t = int(q["startTime"])
        return web.json_response([candle(t, 97000.0, 97100.0)])
    base = int(time.time() // 60 * 60 * 1000) - 31 * 60000
    return web.json_response([candle(base + i * 60000, 97000 + (i % 4) * 8, 97000 + ((i + 1) % 4) * 8)
                              for i in range(31)])


async def depth(request):
    return web.json_response({"bids": [["97049.5", "6"]] * 20, "asks": [["97050.5", "4"]] * 20})


async def agg(request):
    return web.json_response([{"p": "97050", "q": "6", "m": False}, {"p": "97050", "q": "0.01", "m": True}])


async def prem(request):
    return web.json_response({"lastFundingRate": "0.0001"})


async def oi(request):
    return web.json_response({"openInterest": "85000.5"})


async def ls(request):
    return web.json_response([{"longShortRatio": "1.2"}])


async def markets(request):
    slug = request.query["slug"]
    return web.json_response([{
        "slug": slug, "conditionId": COND, "outcomes": json.dumps(["Up", "Down"]),
        "clobTokenIds": json.dumps([TOK_UP, TOK_DOWN]), "closed": True,
        "outcomePrices": json.dumps(["1", "0"]),
    }])


async def book(request):
    if request.query["token_id"] == TOK_UP:
        return web.json_response({"bids": [{"price": "0.53", "size": "100"}], "asks": [{"price": "0.55", "size": "200"}]})
    return web.json_response({"bids": [{"price": "0.44", "size": "100"}], "asks": [{"price": "0.46", "size": "200"}]})


async def trades(request):
    return web.json_response([{"conditionId": COND, "outcome": "Up", "side": "BUY", "size": 40000,
                               "price": 0.5, "timestamp": int(time.time()), "proxyWallet": "0xw"}])


async def rss(request):
    return web.Response(text=("<rss><channel><item><title>Bitcoin rally continues</title>"
                              "<pubDate>Tue, 08 Dec 2026 12:00:00 GMT</pubDate></item></channel></rss>"))


def make_app():
    app = web.Application()
    app.router.add_get("/api/v3/klines", klines)
    app.router.add_get("/api/v3/depth", depth)
    app.router.add_get("/api/v3/aggTrades", agg)
    app.router.add_get("/fapi/v1/premiumIndex", prem)
    app.router.add_get("/fapi/v1/openInterest", oi)
    app.router.add_get("/futures/data/globalLongShortAccountRatio", ls)
    app.router.add_get("/markets", markets)
    app.router.add_get("/book", book)
    app.router.add_get("/trades", trades)
    app.router.add_get("/rss", rss)
    return app


def test_collect_evaluate_and_resolve(tmp_path):
    async def scenario():
        runner = web.AppRunner(make_app())
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        base = f"http://127.0.0.1:{port}"

        cfg = load_config("config.yaml")
        for k in cfg["hosts"]:
            cfg["hosts"][k] = base
        cfg["news"]["feeds"] = [base + "/rss"]
        cfg["whales"]["tracked_wallets"] = ["0xw"]
        cfg["telegram"]["token"] = ""

        now = time.time()
        start = int(now // 900 * 900)
        async with aiohttp.ClientSession() as s:
            st = State()
            st.market = await polymarket.fetch_market(s, base, start)
            assert st.market["up_token"] == TOK_UP

            snap, errors = await collect(s, cfg, st, start, now)
            assert errors == {}, errors
            assert snap["strike"] == 97000.0
            assert snap["book_up"]["ask"] == 0.55 and snap["book_down"]["ask"] == 0.46
            assert snap["big"][0] > 0 and snap["fut"]["funding"] == 0.0001
            assert snap["poly_whale"][0] == 20000 and snap["tracked"][0] == 20000

            res = engine.evaluate(snap, cfg, 240, time.time())
            assert res["ok"] and res["missing"] == [] or res["missing"] == ["news"]
            assert 0.0 < res["p_up"] < 1.0

            # resolution path: an old window with a stored prediction gets its result from the "market"
            store = Store(str(tmp_path / "r.db"))
            old = start - 1800
            store.add_prediction(old, 240, old + 660, 240, {**res, "skipped_reason": None}, f"btc-updown-15m-{old}",
                                 alerted=False)
            st.resolve_try = {}
            await resolve_windows(s, cfg, store, st, now)
            rows = store.db.execute("SELECT up, source FROM outcomes").fetchall()
            assert [(r["up"], r["source"]) for r in rows] == [(1, "polymarket")]
        await runner.cleanup()

    asyncio.run(scenario())
