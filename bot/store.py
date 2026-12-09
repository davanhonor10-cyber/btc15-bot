"""SQLite logging of every prediction and its real outcome."""
import json
import sqlite3
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS predictions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  window_start INTEGER NOT NULL,
  checkpoint INTEGER NOT NULL,
  ts REAL NOT NULL,
  seconds_left REAL,
  price REAL, strike REAL, sigma REAL,
  p_base REAL, p_up REAL,
  side TEXT, p_side REAL, ask REAL, edge REAL, spread REAL,
  skipped_reason TEXT,
  alerted INTEGER DEFAULT 0,
  features TEXT,
  slug TEXT,
  UNIQUE(window_start, checkpoint)
);
CREATE TABLE IF NOT EXISTS outcomes (
  window_start INTEGER PRIMARY KEY,
  strike REAL, final_price REAL,
  up INTEGER NOT NULL,
  source TEXT,
  ts REAL
);
"""


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def has_prediction(self, window_start, checkpoint):
        r = self.db.execute("SELECT 1 FROM predictions WHERE window_start=? AND checkpoint=?",
                            (window_start, checkpoint)).fetchone()
        return r is not None

    def add_prediction(self, window_start, checkpoint, ts, seconds_left, res, slug, alerted=False):
        self.db.execute(
            """INSERT OR IGNORE INTO predictions
            (window_start, checkpoint, ts, seconds_left, price, strike, sigma, p_base, p_up, side, p_side,
             ask, edge, spread, skipped_reason, alerted, features, slug)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (window_start, checkpoint, ts, seconds_left, res.get("price"), res.get("strike"), res.get("sigma"),
             res.get("p_base"), res.get("p_up"), res.get("side"), res.get("p_side"), res.get("ask"),
             res.get("edge"), res.get("spread"), res.get("skipped_reason"), 1 if alerted else 0,
             json.dumps({"features": res.get("features"), "missing": res.get("missing"), "adj": res.get("adj")}),
             slug))
        self.db.commit()

    def window_alerted(self, window_start):
        r = self.db.execute("SELECT 1 FROM predictions WHERE window_start=? AND alerted=1",
                            (window_start,)).fetchone()
        return r is not None

    def set_outcome(self, window_start, strike, final_price, up, source):
        self.db.execute("INSERT OR REPLACE INTO outcomes VALUES (?,?,?,?,?,?)",
                        (window_start, strike, final_price, 1 if up else 0, source, time.time()))
        self.db.commit()

    def unresolved_windows(self, now_ts, window_seconds):
        """Windows that have predictions, have ended, and have no outcome yet."""
        rows = self.db.execute(
            """SELECT p.window_start, MAX(p.strike) AS strike, MAX(p.slug) AS slug FROM predictions p
               LEFT JOIN outcomes o ON o.window_start = p.window_start
               WHERE o.window_start IS NULL AND p.window_start + ? <= ?
               GROUP BY p.window_start""", (window_seconds, now_ts)).fetchall()
        return [dict(r) for r in rows]

    def alerted_losses_since(self, since_ts):
        r = self.db.execute(
            """SELECT COUNT(*) AS n FROM predictions p JOIN outcomes o ON o.window_start = p.window_start
               WHERE p.alerted=1 AND p.ts >= ?
                 AND ((p.side='UP' AND o.up=0) OR (p.side='DOWN' AND o.up=1))""", (since_ts,)).fetchone()
        return r["n"]

    def alerted_count_since(self, since_ts):
        r = self.db.execute("SELECT COUNT(*) AS n FROM predictions WHERE alerted=1 AND ts>=?",
                            (since_ts,)).fetchone()
        return r["n"]

    def alerted_row(self, window_start):
        r = self.db.execute("SELECT * FROM predictions WHERE window_start=? AND alerted=1",
                            (window_start,)).fetchone()
        return dict(r) if r else None

    def joined_rows(self, since_ts):
        rows = self.db.execute(
            """SELECT p.*, o.up AS outcome_up FROM predictions p JOIN outcomes o
               ON o.window_start = p.window_start WHERE p.ts >= ? ORDER BY p.ts""", (since_ts,)).fetchall()
        return [dict(r) for r in rows]
