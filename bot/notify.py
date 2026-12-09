"""Telegram messages (falls back to printing if no token is set)."""
import logging

from .http import post_json

log = logging.getLogger("notify")


async def send(session, cfg, text):
    tg = cfg["telegram"]
    name = cfg.get("bot_name")
    if name:
        text = f"[{name}] {text}"
    print("\n" + text + "\n", flush=True)
    if not tg.get("token") or not tg.get("chat_ids"):
        return
    for chat_id in tg["chat_ids"]:
        try:
            await post_json(session, f"https://api.telegram.org/bot{tg['token']}/sendMessage",
                            {"chat_id": chat_id, "text": text, "disable_web_page_preview": True})
        except Exception as e:  # never let a Telegram failure stop the bot
            log.warning("telegram send failed for %s: %s", chat_id, type(e).__name__)
