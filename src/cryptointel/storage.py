"""SQLite storage shared by every server process and the dashboard."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

# Append only. Each entry upgrades the schema by one version; PRAGMA user_version records how many ran.
MIGRATIONS = [
    """
    CREATE TABLE account (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        cash TEXT NOT NULL, deposits TEXT NOT NULL, realized_pnl TEXT NOT NULL, fees TEXT NOT NULL,
        halted INTEGER NOT NULL DEFAULT 0, opened_at TEXT NOT NULL
    );
    CREATE TABLE positions (asset TEXT PRIMARY KEY, quantity TEXT NOT NULL, cost_basis TEXT NOT NULL);
    CREATE TABLE orders (
        id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, pair TEXT NOT NULL, side TEXT NOT NULL,
        status TEXT NOT NULL, requested TEXT NOT NULL, filled TEXT NOT NULL, average_price TEXT, fee TEXT NOT NULL,
        realized_pnl TEXT, slippage_bps REAL, venue TEXT, reason TEXT
    );
    CREATE TABLE equity (time TEXT PRIMARY KEY, equity TEXT NOT NULL);
    CREATE TABLE trading_days (day TEXT PRIMARY KEY, start_equity TEXT NOT NULL);
    """,
    """
    CREATE TABLE alert_rules (
        id INTEGER PRIMARY KEY AUTOINCREMENT, pair TEXT NOT NULL, condition TEXT NOT NULL, threshold REAL,
        repeat_minutes INTEGER, active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL,
        last_fired_at TEXT, last_error TEXT
    );
    CREATE TABLE alert_events (
        id INTEGER PRIMARY KEY, rule_id INTEGER NOT NULL, time TEXT NOT NULL, message TEXT NOT NULL,
        read INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE signals (
        id INTEGER PRIMARY KEY, time TEXT NOT NULL, pair TEXT NOT NULL, source TEXT NOT NULL,
        direction TEXT NOT NULL, strength REAL NOT NULL, price REAL NOT NULL, horizon_seconds INTEGER NOT NULL,
        return_pct REAL
    );
    CREATE INDEX signals_open ON signals (pair, time) WHERE return_pct IS NULL;
    """,
    """
    CREATE TABLE decisions (
        id INTEGER PRIMARY KEY, time TEXT NOT NULL, pair TEXT NOT NULL, outcome TEXT NOT NULL,
        explanation TEXT NOT NULL, price REAL NOT NULL, trend TEXT NOT NULL, usd REAL, order_id INTEGER
    );
    """,
    """
    CREATE TABLE my_trades (
        id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, source TEXT NOT NULL, time TEXT NOT NULL, base TEXT NOT NULL,
        quote TEXT NOT NULL, side TEXT NOT NULL, quantity TEXT NOT NULL, price TEXT NOT NULL, fee TEXT NOT NULL,
        fee_asset TEXT NOT NULL, value_usd TEXT, fee_usd TEXT
    );
    """,
    """
    CREATE TABLE exits (
        asset TEXT PRIMARY KEY, stop REAL, target REAL, trail_pct REAL, high REAL NOT NULL, created_at TEXT NOT NULL,
        checked_at TEXT NOT NULL
    );
    """,
    """
    ALTER TABLE exits ADD COLUMN looked_at TEXT;
    ALTER TABLE exits ADD COLUMN error TEXT;
    """,
]


class Storage:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        # Statements are short and local, so they run directly on the event loop
        self.db = sqlite3.connect(path, timeout=5, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode = WAL")
        with self.transaction() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > len(MIGRATIONS):
                raise RuntimeError(f"{path} was created by a newer version of CryptoIntel")
            for script in MIGRATIONS[version:]:
                for statement in filter(str.strip, script.split(";")):  # executescript would end the transaction
                    db.execute(statement)
            db.execute(f"PRAGMA user_version = {len(MIGRATIONS)}")

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Take the write lock up front, so two processes cannot act on the same stale balance."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield self.db
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")

    def close(self) -> None:
        self.db.close()
