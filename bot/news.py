"""Very simple news layer: RSS headlines scored by keywords. Low weight, and used as a modifier only."""
import time
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

from .http import get_text

POS = ["surge", "rally", "soar", "jump", "breakout", "record high", "all-time high", "approval",
       "approves", "inflow", "inflows", "adoption", "bullish", "buys", "accumulate", "rate cut", "gains"]
NEG = ["crash", "plunge", "dump", "hack", "hacked", "exploit", "ban", "lawsuit", "sues", "outflow",
       "outflows", "liquidat", "bearish", "selloff", "sell-off", "rate hike", "fraud", "arrest", "drops", "falls"]


def score_headlines(items, now_ts, max_age_s):
    """items: list of (title, ts). Returns sentiment in [-1, 1] over recent headlines."""
    pos = neg = 0
    for title, ts in items:
        if now_ts - ts > max_age_s or ts > now_ts + 300:
            continue
        low = title.lower()
        pos += sum(1 for w in POS if w in low)
        neg += sum(1 for w in NEG if w in low)
    return (pos - neg) / (pos + neg + 3.0)


def parse_rss(xml_text):
    out = []
    root = ET.fromstring(xml_text)
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        pub = item.findtext("pubDate")
        if not title or not pub:
            continue
        try:
            ts = parsedate_to_datetime(pub).timestamp()
        except (TypeError, ValueError):
            continue
        out.append((title, ts))
    return out


async def fetch_headlines(session, feeds):
    items = []
    for url in feeds:
        try:
            items.extend(parse_rss(await get_text(session, url)))
        except Exception:
            continue
    return items


def in_macro_blackout(now_ts, events_utc, minutes):
    from datetime import datetime, timezone
    for e in events_utc or []:
        try:
            et = datetime.fromisoformat(str(e).replace("Z", "+00:00")).astimezone(timezone.utc).timestamp()
        except ValueError:
            continue
        if abs(now_ts - et) <= minutes * 60:
            return True
    return False
