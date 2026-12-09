import json
import math
import time

import pytest

from bot import binance, engine, news, polymarket, whales
from bot.config import load_config
from bot.main import State, format_pre_alert, handle_checkpoint, handle_pre, next_checkpoint
from bot.report import build_report
from bot.store import Store


@pytest.fixture
def cfg():
    c = load_config("config.yaml")
    c["telegram"]["token"] = ""
    c["checkpoints_seconds_left"] = [600, 420, 240, 120]   # in-window mode is off by default; test it on
    c["alert_checkpoints"] = [240]
    return c


def make_klines(n=31, price=97000.0, step=5.0, vol=10.0, tb_frac=0.5):
    ks = []
    for i in range(n):
        p = price + (i % 5) * step
        ks.append({"t": i * 60000, "o": p, "h": p, "l": p, "c": p, "v": vol, "close_t": 0, "tb": vol * tb_frac})
    return ks


def make_snap(price=97050.0, strike=97000.0, ask_up=0.55, ask_down=0.47, tb_frac=0.5):
    return {
        "klines": make_klines(tb_frac=tb_frac),
        "depth": {"bids": [(price - 0.5, 5.0)] * 10, "asks": [(price + 0.5, 5.0)] * 10},
        "big": (0.0, 0.0), "fut": {"funding": 0.0001, "open_interest": 1.0, "ls_ratio": 1.0},
        "strike": strike,
        "book_up": {"bid": ask_up - 0.02, "ask": ask_up, "ask_depth_usd": 500},
        "book_down": {"bid": ask_down - 0.02, "ask": ask_down, "ask_depth_usd": 500},
        "poly_whale": (0.0, 0), "tracked": None, "hl": None, "news": 0.0,
    }


# ---------- model ----------
def test_baseline_is_half_at_strike_and_monotonic():
    assert engine.baseline_prob(97000, 97000, 0.0006, 300) == pytest.approx(0.5, abs=1e-6)
    lo = engine.baseline_prob(96950, 97000, 0.0006, 300)
    hi = engine.baseline_prob(97050, 97000, 0.0006, 300)
    assert lo < 0.5 < hi


def test_baseline_gets_more_certain_as_time_runs_out():
    early = engine.baseline_prob(97050, 97000, 0.0006, 600)
    late = engine.baseline_prob(97050, 97000, 0.0006, 30)
    assert late > early > 0.5


def test_adjustment_is_capped_and_directional():
    p, adj = engine.adjust_prob(0.5, {"a": 1.0, "b": 1.0}, {"a": 2.0, "b": 2.0}, 0.8)
    assert adj == pytest.approx(0.8)
    assert p == pytest.approx(engine.sigmoid(0.8))
    p2, _ = engine.adjust_prob(0.5, {"a": -1.0}, {"a": 0.3}, 0.8)
    assert p2 < 0.5


def test_zero_weights_leave_baseline_unchanged(cfg):
    for k in cfg["weights"]:
        cfg["weights"][k] = 0.0
    res = engine.evaluate(make_snap(), cfg, 240, time.time())
    assert res["p_up"] == pytest.approx(res["p_base"])


def test_evaluate_handles_missing_optional_data(cfg):
    snap = make_snap()
    snap["fut"] = None
    snap["big"] = None
    snap["poly_whale"] = None
    snap["news"] = None
    res = engine.evaluate(snap, cfg, 240, time.time())
    assert res["ok"]
    assert {"funding", "binance_big_trades", "poly_whales", "news"} <= set(res["missing"])


def test_evaluate_needs_core_data(cfg):
    snap = make_snap()
    snap["strike"] = None
    assert engine.evaluate(snap, cfg, 240, time.time())["ok"] is False


def test_buy_pressure_raises_probability(cfg):
    base = engine.evaluate(make_snap(tb_frac=0.5), cfg, 240, time.time())["p_up"]
    buy = engine.evaluate(make_snap(tb_frac=0.9), cfg, 240, time.time())["p_up"]
    assert buy > base


# ---------- decision ----------
def book(ask, bid=None, depth=500):
    return {"bid": bid if bid is not None else ask - 0.02, "ask": ask, "ask_depth_usd": depth}


def test_decision_picks_edge_side(cfg):
    d = engine.decide(0.70, book(0.55), book(0.47), cfg, False)
    assert d["side"] == "UP"
    assert d["edge"] == pytest.approx(0.70 - 0.55 - cfg["decision"]["fee_buffer"])
    assert d["skipped_reason"] is None


def test_decision_picks_down_when_model_bearish(cfg):
    d = engine.decide(0.25, book(0.30), book(0.62), cfg, False)
    assert d["side"] == "DOWN"
    assert d["skipped_reason"] is None


@pytest.mark.parametrize("p_up,bu,bd,blackout,reason", [
    (0.56, book(0.40), book(0.62), False, "prob_below_min"),
    (0.65, book(0.62), book(0.40), False, "edge_below_min"),
    (0.98, book(0.90), book(0.12), False, "ask_too_high"),
    (0.70, book(0.55, bid=0.40), book(0.47), False, "spread_too_wide"),
    (0.70, book(0.55, depth=1), book(0.47), False, "thin_book"),
    (0.70, book(0.55), book(0.47), True, "macro_event_blackout"),
])
def test_decision_filters(cfg, p_up, bu, bd, blackout, reason):
    assert engine.decide(p_up, bu, bd, cfg, blackout)["skipped_reason"] == reason


def test_decision_without_polymarket_book(cfg):
    d = engine.decide(0.7, None, None, cfg, False)
    assert d["skipped_reason"] == "no_polymarket_book" and d["edge"] is None


# ---------- parsing ----------
def test_binance_big_trade_split():
    trades = [{"p": "100000", "q": "5", "m": False}, {"p": "100000", "q": "4", "m": True},
              {"p": "100000", "q": "0.1", "m": False}]
    buy, sell = binance.split_big_trades(trades, 250000)
    assert buy == 500000 and sell == 400000


def test_parse_market_and_book_and_resolution():
    raw = {"slug": "btc-updown-15m-900", "conditionId": "0xabc", "outcomes": '["Down","Up"]',
           "clobTokenIds": '["tokDown","tokUp"]'}
    m = polymarket.parse_market(raw, 900)
    assert m["up_token"] == "tokUp" and m["down_token"] == "tokDown"
    b = polymarket.parse_book({"bids": [{"price": "0.40", "size": "10"}, {"price": "0.45", "size": "5"}],
                               "asks": [{"price": "0.60", "size": "100"}, {"price": "0.55", "size": "50"},
                                        {"price": "0.90", "size": "999"}]})
    assert b["bid"] == 0.45 and b["ask"] == 0.55
    assert b["ask_depth_usd"] == pytest.approx(0.55 * 50 + 0.60 * 100 * 0)  # 0.60 is > ask+0.02
    res = {"closed": True, "outcomes": '["Down","Up"]', "outcomePrices": '["0","1"]'}
    assert polymarket.parse_resolution([res]) is True
    res2 = {"closed": True, "outcomes": '["Up","Down"]', "outcomePrices": '["0","1"]'}
    assert polymarket.parse_resolution([res2]) is False
    assert polymarket.parse_resolution([{"closed": False}]) is None
    assert polymarket.parse_resolution([]) is None


def test_whale_direction():
    t = lambda o, s, size=100000, px=0.5: {"outcome": o, "side": s, "size": size, "price": px,
                                          "timestamp": 1000, "conditionId": "c"}
    assert whales.signed_usd(t("Up", "BUY")) > 0
    assert whales.signed_usd(t("Down", "SELL")) > 0
    assert whales.signed_usd(t("Down", "BUY")) < 0
    assert whales.signed_usd(t("Up", "SELL")) < 0
    net, n = whales.net_flow([t("Up", "BUY"), t("Down", "BUY", size=40000), t("Up", "BUY", size=1)],
                             "c", 900, min_usd=10000)
    assert n == 2 and net == pytest.approx(50000 - 20000)
    assert whales.net_flow([t("Up", "BUY")], "other", 900)[1] == 0
    assert whales.net_flow([t("Up", "BUY")], "c", 2000)[1] == 0  # too old


def test_news_scoring_and_blackout():
    now = 1_000_000.0
    items = [("Bitcoin surges to record high on ETF inflows", now - 600),
             ("Exchange hacked, funds stolen", now - 7200)]
    assert news.score_headlines(items, now, 3600) > 0
    assert news.score_headlines([items[1]], now, 3600) == 0
    xml = ("<rss><channel><item><title>BTC rally</title>"
           "<pubDate>Tue, 08 Dec 2026 12:00:00 GMT</pubDate></item></channel></rss>")
    assert news.parse_rss(xml)[0][0] == "BTC rally"
    from datetime import datetime, timezone
    ev = datetime(2026, 12, 10, 13, 30, tzinfo=timezone.utc).timestamp()
    assert news.in_macro_blackout(ev + 600, ["2026-12-10T13:30:00Z"], 15)
    assert not news.in_macro_blackout(ev + 3600, ["2026-12-10T13:30:00Z"], 15)


# ---------- checkpoints ----------
def test_next_checkpoint_order_and_missed():
    done = set()
    end = 1800
    cps = [600, 420, 240, 120]
    assert next_checkpoint(1200, end, done, cps) == (600, 1200)
    done.add(600)
    assert next_checkpoint(1200, end, done, cps) == (420, 1380)
    # bot started late: 600 and 420 are missed by more than the grace period, so 240 is next
    done = set()
    assert next_checkpoint(1500, end, done, cps)[0] == 240
    assert {600, 420} <= done


# ---------- end to end with fake data ----------
def test_full_checkpoint_alert_log_and_report(cfg, tmp_path):
    store = Store(str(tmp_path / "t.db"))
    st = State()
    st.market = {"slug": "btc-updown-15m-900"}
    start, end = 900, 1800
    now = end - 240.0
    snap = make_snap(price=97080.0, strike=97000.0, ask_up=0.50, ask_down=0.52, tb_frac=0.7)
    res = engine.evaluate(snap, cfg, 240, now)
    assert res["skipped_reason"] is None and res["side"] == "UP"

    # a non-alert checkpoint is logged but not alerted
    assert handle_checkpoint(cfg, store, st, start, end, 600, res, end - 600.0) is None
    text = handle_checkpoint(cfg, store, st, start, end, 240, res, now)
    assert text and "BET: UP" in text and "polymarket.com/event/btc-updown-15m-900" in text
    assert store.window_alerted(start)

    # only one alert per window
    assert handle_checkpoint(cfg, store, st, start, end, 240, res, now) is None

    store.set_outcome(start, 97000.0, 97100.0, True, "test")
    rep = build_report(store, 0, cfg)
    assert "2 logged predictions" in rep and "Alerts actually sent: 1" in rep
    assert "win 100%" in rep


def test_daily_loss_limit_stops_alerts(cfg, tmp_path):
    cfg["staking"]["max_daily_losses"] = 1
    store = Store(str(tmp_path / "t2.db"))
    st = State()
    st.market = {"slug": "s"}
    now = time.time()
    snap = make_snap(price=97080.0, strike=97000.0, ask_up=0.50, ask_down=0.52, tb_frac=0.7)
    res = engine.evaluate(snap, cfg, 240, now)
    w1 = int(now // 900 * 900) - 1800
    assert handle_checkpoint(cfg, store, st, w1, w1 + 900, 240, res, now) is not None
    store.set_outcome(w1, 97000.0, 96000.0, False, "test")  # the UP alert lost
    w2 = w1 + 900
    msg = handle_checkpoint(cfg, store, st, w2, w2 + 900, 240, res, now)
    assert msg and "Daily loss limit" in msg
    w3 = w2 + 900
    assert handle_checkpoint(cfg, store, st, w3, w3 + 900, 240, res, now) is None


def test_unresolved_windows(tmp_path, cfg):
    store = Store(str(tmp_path / "t3.db"))
    st = State()
    res = engine.evaluate(make_snap(), cfg, 240, 1.0)
    handle_checkpoint(cfg, store, st, 900, 1800, 600, res, 1200.0)
    assert store.unresolved_windows(1500, 900) == []
    assert [w["window_start"] for w in store.unresolved_windows(1801, 900)] == [900]
    store.set_outcome(900, 97000.0, 97010.0, True, "t")
    assert store.unresolved_windows(1801, 900) == []


# ---------- pre-window mode ----------
def pre_snap(tb_frac=0.5, **kw):
    s = make_snap(tb_frac=tb_frac, **kw)
    s["strike"] = None   # no strike exists before the window starts
    return s


def test_pre_mode_needs_no_strike_and_starts_at_coin_flip(cfg):
    for k in cfg["weights"]:
        cfg["weights"][k] = 0.0
    res = engine.evaluate(pre_snap(), cfg, 0, time.time(), pre=True)
    assert res["ok"] and res["p_base"] == 0.5 and res["p_up"] == pytest.approx(0.5)
    # the same snapshot is rejected in normal mode because it has no strike
    assert engine.evaluate(pre_snap(), cfg, 240, time.time())["ok"] is False


def test_pre_mode_direction_follows_factors(cfg):
    up = engine.evaluate(pre_snap(tb_frac=0.95), cfg, 0, time.time(), pre=True)
    dn = engine.evaluate(pre_snap(tb_frac=0.05), cfg, 0, time.time(), pre=True)
    assert up["p_up"] > 0.5 > dn["p_up"]
    assert up["side"] == "UP" and dn["side"] == "DOWN"


def test_pre_mode_uses_its_own_thresholds(cfg):
    cfg["pre_window"]["min_prob"] = 0.99
    res = engine.evaluate(pre_snap(tb_frac=0.95), cfg, 0, time.time(), pre=True)
    assert res["skipped_reason"] == "prob_below_min"
    cfg["pre_window"]["min_prob"] = 0.51
    cfg["pre_window"]["min_edge"] = 0.0
    res = engine.evaluate(pre_snap(tb_frac=0.95, ask_up=0.50, ask_down=0.52), cfg, 0, time.time(), pre=True)
    assert res["skipped_reason"] is None and res["side"] == "UP"


def test_handle_pre_logs_and_formats(cfg, tmp_path):
    cfg["pre_window"].update(min_prob=0.51, min_edge=0.0)
    store = Store(str(tmp_path / "p.db"))
    st = State()
    st.next_market = {"slug": "btc-updown-15m-1800"}
    now = 1740.0
    res = engine.evaluate(pre_snap(tb_frac=0.95, ask_up=0.50, ask_down=0.52), cfg, 0, 1800.0, pre=True)
    text = handle_pre(cfg, store, st, 1800, res, now)
    assert "CALL: UP" in text and "VERDICT: BET UP" in text and "btc-updown-15m-1800" in text
    assert store.window_alerted(1800)
    row = store.db.execute("SELECT checkpoint, alerted FROM predictions").fetchone()
    assert (row["checkpoint"], row["alerted"]) == (-60, 1)


def test_handle_pre_no_edge_still_sends_call_when_always_send(cfg, tmp_path):
    store = Store(str(tmp_path / "p2.db"))
    st = State()
    res = engine.evaluate(pre_snap(tb_frac=0.5, ask_up=0.60, ask_down=0.60), cfg, 0, 1800.0, pre=True)
    assert res["skipped_reason"] is not None
    text = handle_pre(cfg, store, st, 1800, res, 1740.0)
    assert text and "NO EDGE" in text and "CALL:" in text
    assert not store.window_alerted(1800)
    cfg["pre_window"]["always_send"] = False
    assert handle_pre(cfg, store, st, 2700, res, 2640.0) is None


def test_pre_alert_when_next_market_price_missing(cfg):
    snap = pre_snap()
    snap["book_up"] = snap["book_down"] = None
    res = engine.evaluate(snap, cfg, 0, 1800.0, pre=True)
    assert res["skipped_reason"] == "no_polymarket_book"
    text = format_pre_alert(res, cfg, 1800, 1740.0, "slug", False)
    assert "not available yet" in text and "CALL:" in text


def test_pre_window_report_label(cfg, tmp_path):
    store = Store(str(tmp_path / "p3.db"))
    st = State()
    cfg["pre_window"].update(min_prob=0.51, min_edge=0.0)
    res = engine.evaluate(pre_snap(tb_frac=0.95, ask_up=0.50, ask_down=0.52), cfg, 0, 1800.0, pre=True)
    handle_pre(cfg, store, st, 1800, res, 1740.0)
    store.set_outcome(1800, 97000.0, 97100.0, True, "t")
    rep = build_report(store, 0, cfg)
    assert "60s before start: 1 bets, win 100%" in rep
