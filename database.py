import sqlite3, os
from contextlib import contextmanager

BASE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DATA_DIR = "/tmp/subwatch_data" if os.environ.get("VERCEL") else os.path.join(BASE, "instance")
DB_PATH = os.path.join(os.environ.get("DATA_DIR", DEFAULT_DATA_DIR), "subwatch.db")

@contextmanager
def get_db():
    """Yield a SQLite connection, commit or roll back on exit, and always close it."""
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def init_db():
    with get_db() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS users(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS subscriptions(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            name TEXT NOT NULL,
            category TEXT NOT NULL,
            price REAL NOT NULL,
            cycle TEXT NOT NULL CHECK(cycle IN ('monthly','yearly')),
            next_payment TEXT NOT NULL,
            notes TEXT DEFAULT '',
            status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','paused','cancelled')),
            logo TEXT DEFAULT '',
            payment_method TEXT DEFAULT '',
            is_trial INTEGER NOT NULL DEFAULT 0,
            trial_end TEXT DEFAULT '',
            auto_renew INTEGER NOT NULL DEFAULT 0,
            reminder_days INTEGER,
            expires_on TEXT DEFAULT '',
            is_essential INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS custom_categories(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            name TEXT NOT NULL,
            UNIQUE(user_id, name));
        CREATE TABLE IF NOT EXISTS payment_history(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            subscription_id INTEGER NOT NULL REFERENCES subscriptions(id) ON DELETE CASCADE,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            amount REAL NOT NULL,
            paid_on TEXT NOT NULL,
            payment_method TEXT DEFAULT '',
            notes TEXT DEFAULT '');
        CREATE TABLE IF NOT EXISTS price_history(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            subscription_id INTEGER NOT NULL REFERENCES subscriptions(id) ON DELETE CASCADE,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            old_price REAL NOT NULL,
            new_price REAL NOT NULL,
            changed_on TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS reminder_settings(
            user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
            renewal_days_before INTEGER NOT NULL DEFAULT 7,
            trial_days_before INTEGER NOT NULL DEFAULT 3,
            weekly_summary_enabled INTEGER NOT NULL DEFAULT 1,
            overdue_alerts_enabled INTEGER NOT NULL DEFAULT 1,
            monthly_budget REAL);
        """)
        cols = {row["name"] for row in db.execute("PRAGMA table_info(subscriptions)").fetchall()}
        migrations = [
            ("status", "ALTER TABLE subscriptions ADD COLUMN status TEXT NOT NULL DEFAULT 'active'"),
            ("logo", "ALTER TABLE subscriptions ADD COLUMN logo TEXT DEFAULT ''"),
            ("payment_method", "ALTER TABLE subscriptions ADD COLUMN payment_method TEXT DEFAULT ''"),
            ("is_trial", "ALTER TABLE subscriptions ADD COLUMN is_trial INTEGER NOT NULL DEFAULT 0"),
            ("trial_end", "ALTER TABLE subscriptions ADD COLUMN trial_end TEXT DEFAULT ''"),
            ("auto_renew", "ALTER TABLE subscriptions ADD COLUMN auto_renew INTEGER NOT NULL DEFAULT 0"),
            ("reminder_days", "ALTER TABLE subscriptions ADD COLUMN reminder_days INTEGER"),
            ("expires_on", "ALTER TABLE subscriptions ADD COLUMN expires_on TEXT DEFAULT ''"),
            ("is_essential", "ALTER TABLE subscriptions ADD COLUMN is_essential INTEGER NOT NULL DEFAULT 0"),
        ]
        for col, sql in migrations:
            if col not in cols:
                db.execute(sql)
        rcols = {row["name"] for row in db.execute("PRAGMA table_info(reminder_settings)").fetchall()}
        if "monthly_budget" not in rcols:
            db.execute("ALTER TABLE reminder_settings ADD COLUMN monthly_budget REAL")
