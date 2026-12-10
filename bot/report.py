"""Honest scorecard: calibration, direction accuracy and paper profit after fees."""
import argparse
import time

from .config import load_config
from .store import Store


def cp_label(cp):
    if cp < 0:
        return f"{-cp}s before start"
    return f"{cp // 60}:{cp % 60:02d} left"


def _won(row):
    return (row["side"] == "UP") == bool(row["outcome_up"])


def _paper_pnl(row, fee):
    """Profit per share bought at the ask: win pays 1 - ask, loss costs ask; fee both ways."""
    if row["ask"] is None:
        return None
    return ((1.0 - row["ask"]) if _won(row) else -row["ask"]) - fee


def compute_stats(rows, fee):
    out = {"n": len(rows)}
    if not rows:
        return out
    out["brier_base"] = sum((r["p_base"] - r["outcome_up"]) ** 2 for r in rows) / len(rows)
    out["brier_model"] = sum((r["p_up"] - r["outcome_up"]) ** 2 for r in rows) / len(rows)
    out["direction_acc"] = sum(1 for r in rows if (r["p_up"] >= 0.5) == bool(r["outcome_up"])) / len(rows)
    return out


def bet_stats(rows, fee):
    rows = [r for r in rows if r["ask"] is not None]
    if not rows:
        return {"n": 0}
    wins = sum(1 for r in rows if _won(r))
    pnl = sum(_paper_pnl(r, fee) for r in rows)
    staked = sum(r["ask"] for r in rows)
    return {"n": len(rows), "win_rate": wins / len(rows), "pnl": pnl,
            "roi": pnl / staked if staked else 0.0,
            "avg_edge": sum(r["edge"] for r in rows if r["edge"] is not None) / len(rows)}


def build_report(store, since_ts, cfg, label="Report"):
    fee = cfg["paper_fee_per_share"]
    rows = store.joined_rows(since_ts)
    lines = [f"{label}: {len(rows)} logged predictions with known results"]
    if not rows:
        lines.append("Nothing to score yet. Let the bot run for more windows.")
        return "\n".join(lines)

    s = compute_stats(rows, fee)
    lines.append(f"Calibration (Brier, lower is better, coin flip = 0.250): "
                 f"baseline {s['brier_base']:.3f} | full model {s['brier_model']:.3f}")
    lines.append(f"Direction right {s['direction_acc'] * 100:.1f}% of the time (all logged predictions)")
    helps = s["brier_model"] < s["brier_base"]
    lines.append("The extra factors are " + ("helping calibration so far." if helps
                 else "NOT helping calibration so far. Consider lowering their weights."))

    lines.append("")
    lines.append("Paper bets that passed every filter, by timing (profit per 1 share, after fees):")
    for cp in sorted({r["checkpoint"] for r in rows}, reverse=True):
        q = [r for r in rows if r["checkpoint"] == cp and r["skipped_reason"] is None]
        b = bet_stats(q, fee)
        if b["n"] == 0:
            lines.append(f"  {cp_label(cp)}: no qualifying bets")
        else:
            lines.append(f"  {cp_label(cp)}: {b['n']} bets, win {b['win_rate'] * 100:.0f}%, "
                         f"P/L {b['pnl']:+.2f}, ROI {b['roi'] * 100:+.1f}%")

    al = [r for r in rows if r["alerted"]]
    b = bet_stats(al, fee)
    lines.append("")
    if b["n"] == 0:
        lines.append("Alerts sent: none scored yet.")
    else:
        lines.append(f"Alerts actually sent: {b['n']}, win {b['win_rate'] * 100:.0f}%, "
                     f"P/L {b['pnl']:+.2f} per share, ROI {b['roi'] * 100:+.1f}%")

    n = b["n"]
    lines.append("")
    if n < 100:
        lines.append(f"Verdict: only {n} scored alerts. That is far too few to judge. "
                     "Keep paper trading (aim for 300 or more).")
    elif b["roi"] > 0.02:
        lines.append("Verdict: positive so far after fees, but check it holds across different days "
                     "and market conditions before using real money.")
    else:
        lines.append("Verdict: no clear edge after fees so far. Do not bet real money on these signals.")
    return "\n".join(lines)


def build_short_report(store, since_ts, cfg):
    """Compact scorecard for the daily Telegram message."""
    fee = cfg["paper_fee_per_share"]
    rows = store.joined_rows(since_ts)
    if not rows:
        return "\U0001F4C8 Daily summary \u00b7 nothing to score yet"
    s = compute_stats(rows, fee)
    bets = bet_stats([r for r in rows if r["alerted"]], fee)
    lines = [
        "\U0001F4C8 <b>Daily summary</b> (24h)",
        f"\U0001F3AF {s['n']} calls \u00b7 direction right {s['direction_acc'] * 100:.0f}%",
        f"\U0001F9EE Brier {s['brier_model']:.3f} (coin flip 0.250)",
    ]
    if bets["n"]:
        lines.append(f"\U0001F4B0 {bets['n']} BETs \u00b7 win {bets['win_rate'] * 100:.0f}% \u00b7 "
                     f"P/L {bets['pnl']:+.2f}/share \u00b7 ROI {bets['roi'] * 100:+.0f}%")
    else:
        lines.append("\U0001F4B0 no BET verdicts scored yet")
    lines.append("\u2139\uFE0F Too early to judge until ~300 BETs" if bets["n"] < 100 else "\u2139\uFE0F Check it holds across days")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hours", type=float, default=24 * 7)
    ap.add_argument("--config", default="config.yaml")
    a = ap.parse_args()
    cfg = load_config(a.config)
    store = Store(cfg["db_path"])
    print(build_report(store, time.time() - a.hours * 3600, cfg, f"Last {a.hours:g}h"))


if __name__ == "__main__":
    main()
