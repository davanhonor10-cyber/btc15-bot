"""Load config.yaml and secrets from the environment (.env)."""
import os

import yaml
from dotenv import load_dotenv


def load_config(path: str = "config.yaml") -> dict:
    load_dotenv()
    with open(path, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    cfg["telegram"]["token"] = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    ids = os.getenv("TELEGRAM_CHAT_IDS", "")
    cfg["telegram"]["chat_ids"] = [c.strip() for c in ids.split(",") if c.strip()]
    return cfg
