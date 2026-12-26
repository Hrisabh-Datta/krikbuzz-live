"""Single-writer SQLite store. Ball insert, match snapshot and scoring are atomic."""
import sqlite3
import json
from pathlib import Path
from contextlib import contextmanager
from .cricket import new_innings, scorecard, bucket_for, prediction_points

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY, email TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
  password_hash TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('fan','admin'))
);
CREATE TABLE IF NOT EXISTS sessions (
  digest TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), expires REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS match_state (
  id TEXT PRIMARY KEY, seq INTEGER NOT NULL, state TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS balls (
  match_id TEXT NOT NULL, seq INTEGER NOT NULL, innings INTEGER NOT NULL,
  over_no INTEGER NOT NULL, payload TEXT NOT NULL, commentary TEXT,
  PRIMARY KEY(match_id,seq)
);
CREATE INDEX IF NOT EXISTS balls_over ON balls(match_id,innings,over_no);
CREATE TABLE IF NOT EXISTS predictions (
  match_id TEXT NOT NULL, user_id INTEGER NOT NULL REFERENCES users(id),
  innings INTEGER NOT NULL, over_no INTEGER NOT NULL, bucket TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending', points INTEGER NOT NULL DEFAULT 0,
  actual TEXT, PRIMARY KEY(match_id,user_id,innings,over_no)
);
CREATE TABLE IF NOT EXISTS chat (
  id INTEGER PRIMARY KEY AUTOINCREMENT, match_id TEXT NOT NULL,
  user_id INTEGER NOT NULL REFERENCES users(id), text TEXT NOT NULL, created REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS chat_rate ON chat(user_id,created);
CREATE INDEX IF NOT EXISTS chat_match ON chat(match_id,id);
CREATE TABLE IF NOT EXISTS summaries (
  match_id TEXT NOT NULL, innings INTEGER NOT NULL, payload TEXT NOT NULL,
  PRIMARY KEY(match_id,innings)
);
"""


class Store:
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA busy_timeout=5000")
        self.db.executescript(SCHEMA)
        self.db.execute("INSERT OR IGNORE INTO match_state VALUES('demo',0,?)", (json.dumps(new_innings()),))

    @contextmanager
    def transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def state(self):
        row = self.db.execute("SELECT seq,state FROM match_state WHERE id='demo'").fetchone()
        return row["seq"], json.loads(row["state"])

    def balls(self, since, through=None):
        query = "SELECT payload,commentary FROM balls WHERE match_id='demo' AND seq>?"
        args = [since]
        if through is not None:
            query += " AND seq<=?"
            args.append(through)
        rows = self.db.execute(query + " ORDER BY seq", args)
        return [{**json.loads(r["payload"]), **({"commentary": r["commentary"]} if r["commentary"] else {})} for r in rows]

    def latest_balls(self, limit=40):
        rows = self.db.execute("SELECT payload,commentary FROM balls WHERE match_id='demo' ORDER BY seq DESC LIMIT ?", (limit,))
        return list(reversed([{**json.loads(r["payload"]), **({"commentary": r["commentary"]} if r["commentary"] else {})} for r in rows]))

    def board(self):
        rows = self.db.execute("""
            SELECT u.id AS userId,u.name, SUM(p.points) AS points,
                   SUM(CASE WHEN p.status='scored' THEN 1 ELSE 0 END) AS played,
                   SUM(CASE WHEN p.points=10 THEN 1 ELSE 0 END) AS correct
            FROM predictions p JOIN users u ON u.id=p.user_id WHERE p.match_id='demo'
            GROUP BY u.id ORDER BY points DESC, correct DESC, u.name ASC, u.id ASC LIMIT 100
        """)
        entries = [dict(r) for r in rows]
        return [{**entry, "rank": i + 1} for i, entry in enumerate(entries)]

    def predictions(self, uid):
        rows = self.db.execute("SELECT innings,over_no AS 'over',bucket,status,points,actual FROM predictions WHERE match_id='demo' AND user_id=? ORDER BY innings DESC,over_no DESC LIMIT 50", (uid,))
        return [dict(r) for r in rows]

    def chat(self, limit=50):
        rows = self.db.execute("SELECT c.id,c.user_id AS userId,u.name,c.text,c.created AS timestamp FROM chat c JOIN users u ON u.id=c.user_id WHERE c.match_id='demo' ORDER BY c.id DESC LIMIT ?", (limit,))
        return list(reversed([dict(r) for r in rows]))

    def settle(self, innings, over, total):
        actual = bucket_for(total)
        guesses = self.db.execute("SELECT user_id,bucket FROM predictions WHERE match_id='demo' AND innings=? AND over_no=? AND status='pending'", (innings,over)).fetchall()
        for row in guesses:
            self.db.execute("UPDATE predictions SET status='scored',points=?,actual=? WHERE match_id='demo' AND user_id=? AND innings=? AND over_no=?",
                            (prediction_points(row["bucket"],actual), actual,row["user_id"],innings,over))

    def void_pending(self, innings):
        self.db.execute("UPDATE predictions SET status='void' WHERE match_id='demo' AND innings=? AND status='pending'", (innings,))
