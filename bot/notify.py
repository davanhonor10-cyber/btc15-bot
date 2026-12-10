"""Telegram messages (falls back to printing if no token is set)."""
import html
import logging
import re

from .http import post_json

log = logging.getLogger("notify")


def plain(text):
    return re.sub(r"<[^>]+>", "", html.unescape(text))


async def send(session, cfg, text, html_mode=False):
    """Send to every configured chat. html_mode=True allows <b>, <i>, <a> tags (compact styled messages)."""
    tg = cfg["telegram"]
    name = cfg.get("bot_name")
    if name and not html_mode:
        text = f"[{name}] {text}"
    print("\n" + (plain(text) if html_mode else text) + "\n", flush=True)
    if not tg.get("token") or not tg.get("chat_ids"):
        return
    url = f"https://api.telegram.org/bot{tg['token']}/sendMessage"
    for chat_id in tg["chat_ids"]:
        body = {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
        if html_mode:
            body["parse_mode"] = "HTML"
        try:
            await post_json(session, url, body)
        except Exception as e:
            if html_mode:   # if Telegram rejects the formatting, resend as plain text
                try:
                    await post_json(session, url, {"chat_id": chat_id, "text": plain(text),
                                                   "disable_web_page_preview": True})
                    continue
                except Exception:
                    pass
            log.warning("telegram send failed for %s: %s", chat_id, type(e).__name__)
