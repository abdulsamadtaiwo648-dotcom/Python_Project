"""Database connections, compatibility wrapper, and schema initialization."""

import logging
import os
import queue
import re
import secrets
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

try:
    import psycopg2
    import psycopg2.extras
    HAS_PSYCOPG2 = True
except ImportError:
    HAS_PSYCOPG2 = False

class CursorWrapper:
    def __init__(self, cursor, lastrowid=None):
        self._cursor = cursor
        self.lastrowid = lastrowid

    def fetchone(self):
        return self._cursor.fetchone()

    def fetchall(self):
        return self._cursor.fetchall()

    def __getattr__(self, name):
        return getattr(self._cursor, name)

# Tables known to have no generated `id` column (their key is something else).
# Anything else is looked up in the database once and remembered.
_TABLES_WITHOUT_ID = {"otp_codes", "subscriptions", "client_ops", "provider_plans", "user_login_attempts", "staff_members", "request_minutes", "request_errors"}
_TABLE_HAS_ID = {}


class DBWrapper:
    def __init__(self, conn, is_postgres=False, release=None):
        self.conn = conn
        self.is_postgres = is_postgres
        # With a pool, `release` takes the connection back; otherwise the connection is closed.
        self._release = release

    def _table_has_id(self, table):
        """Can an INSERT into this table ask PostgreSQL for RETURNING id?"""
        if not table or table in _TABLES_WITHOUT_ID:
            return False
        if table not in _TABLE_HAS_ID:
            cur = self.conn.cursor()
            cur.execute(
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_schema = current_schema() AND table_name = %s AND column_name = 'id'",
                (table,),
            )
            _TABLE_HAS_ID[table] = cur.fetchone() is not None
        return _TABLE_HAS_ID[table]

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        broken = False
        if exc_type is not None:
            if hasattr(self.conn, "rollback"):
                try:
                    self.conn.rollback()
                except Exception:
                    broken = True
        else:
            if hasattr(self.conn, "commit"):
                try:
                    self.conn.commit()
                except Exception:
                    broken = True
        if self._release is not None:
            self._release(self.conn, broken=broken)
        elif hasattr(self.conn, "close"):
            try:
                self.conn.close()
            except Exception:
                pass

    def execute(self, sql, params=()):
        if self.is_postgres:
            pg_sql = sql.replace("?", "%s")
            if "CREATE TABLE" in pg_sql.upper():
                pg_sql = pg_sql.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "SERIAL PRIMARY KEY")
                pg_sql = pg_sql.replace("REAL", "NUMERIC")

            cur = self.conn.cursor()
            is_insert = "INSERT INTO" in pg_sql.upper()
            insert_match = re.match(r"\s*INSERT\s+INTO\s+([\w.\"]+)", pg_sql, re.IGNORECASE)
            insert_table = insert_match.group(1).split(".")[-1].strip('"').lower() if insert_match else ""
            # Some tables (OTP codes, subscriptions, ...) have no generated id.
            # Asking PostgreSQL for RETURNING id on them makes the insert fail.
            should_return_id = (
                is_insert
                and "RETURNING" not in pg_sql.upper()
                and self._table_has_id(insert_table)
            )
            if should_return_id:
                pg_sql += " RETURNING id"

            cur.execute(pg_sql, params)

            last_id = None
            if is_insert and "RETURNING" in pg_sql.upper():
                try:
                    row = cur.fetchone()
                    if row:
                        if isinstance(row, dict) and "id" in row:
                            last_id = row["id"]
                        elif hasattr(row, "__getitem__"):
                            last_id = row[0]
                except Exception:
                    last_id = None
            return CursorWrapper(cur, lastrowid=last_id)
        else:
            cur = self.conn.cursor()
            cur.execute(sql, params)
            return cur

    def commit(self):
        if hasattr(self.conn, "commit"):
            self.conn.commit()

    def rollback(self):
        """Undo the open transaction, e.g. after a unique violation that another request caused."""
        self.conn.rollback()

# --- PostgreSQL connection pool ----------------------------------------------
# Opening a connection to Neon costs a network round trip and a login. Connections are kept and
# reused between requests. DB_POOL_MAX sets the most open at once (default 5; 0 turns pooling off).

def _pool_size():
    try:
        return max(0, int(os.environ.get("DB_POOL_MAX", "5")))
    except ValueError:
        return 5


def _pg_connect(url):
    return psycopg2.connect(
        url, cursor_factory=psycopg2.extras.RealDictCursor, connect_timeout=10,
        keepalives=1, keepalives_idle=30, keepalives_interval=10, keepalives_count=3,
    )


def _close_quietly(conn):
    try:
        conn.close()
    except Exception:
        pass


def _alive(conn):
    """Is a pooled connection still open on the server? Neon closes idle connections, so check before reuse."""
    if getattr(conn, "closed", 1):
        return False
    try:
        cur = conn.cursor()
        cur.execute("SELECT 1")
        cur.fetchone()
        cur.close()
        conn.rollback()
        return True
    except Exception:
        return False


class _PostgresPool:
    """Idle connections kept for reuse. A request takes one, or opens a new one when none is idle, so a
    request that needs a second connection while it holds one never waits on itself. At most `size`
    connections are kept idle; any extra are closed when released. Neon's pooler manages the total
    number of server connections."""

    def __init__(self, url, size, connect=None):
        self.url = url
        self.size = size
        self._connect = connect or _pg_connect
        self._idle = queue.LifoQueue()

    def acquire(self):
        while True:
            try:
                conn = self._idle.get_nowait()
            except queue.Empty:
                return self._connect(self.url)
            if _alive(conn):
                return conn
            _close_quietly(conn)

    def release(self, conn, broken=False):
        try:
            if broken or getattr(conn, "closed", 1):
                _close_quietly(conn)
                return
            conn.rollback()  # leave no transaction open for the next request
            if self._idle.qsize() < self.size:
                self._idle.put(conn)
            else:
                _close_quietly(conn)
        except Exception:
            _close_quietly(conn)


_pool = None
_pool_lock = threading.Lock()


def _postgres_pool(url, size):
    global _pool
    with _pool_lock:
        if _pool is None or _pool.url != url or _pool.size != size:
            _pool = _PostgresPool(url, size)
        return _pool


def get_db():
    database_url = os.environ.get("DATABASE_URL")
    if database_url and HAS_PSYCOPG2:
        database_url = database_url.strip()
        if database_url.startswith("postgres://"):
            database_url = database_url.replace("postgres://", "postgresql://", 1)
        elif database_url.startswith("postgresql+psycopg://"):
            database_url = database_url.replace("postgresql+psycopg://", "postgresql://", 1)
        elif database_url.startswith("postgresql+psycopg2://"):
            database_url = database_url.replace("postgresql+psycopg2://", "postgresql://", 1)
        size = _pool_size()
        if size == 0:
            return DBWrapper(_pg_connect(database_url), is_postgres=True)
        pool = _postgres_pool(database_url, size)
        return DBWrapper(pool.acquire(), is_postgres=True, release=pool.release)
    else:
        database_path = os.environ.get(
            "SQLITE_DATABASE_PATH",
            os.path.join(os.path.dirname(__file__), "solobiz.db"),
        )
        conn = sqlite3.connect(database_path)
        conn.row_factory = sqlite3.Row
        return DBWrapper(conn, is_postgres=False)

def init_admin_db():
    """Create the separate super-admin accounts and admin audit storage."""
    with get_db() as db:
        if db.is_postgres:
            db.execute("""
                CREATE TABLE IF NOT EXISTS super_admins (
                    id SERIAL PRIMARY KEY,
                    email TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    session_version INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP::TEXT
                )
            """)
        else:
            db.execute("""
                CREATE TABLE IF NOT EXISTS super_admins (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    email TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    session_version INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS admin_login_attempts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fingerprint TEXT UNIQUE NOT NULL,
                attempts INTEGER NOT NULL,
                window_started TEXT NOT NULL,
                blocked_until TEXT
            )
        """ if not db.is_postgres else """
            CREATE TABLE IF NOT EXISTS admin_login_attempts (
                id SERIAL PRIMARY KEY,
                fingerprint TEXT UNIQUE NOT NULL,
                attempts INTEGER NOT NULL,
                window_started TEXT NOT NULL,
                blocked_until TEXT
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS admin_audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                admin_id INTEGER NOT NULL,
                action TEXT NOT NULL,
                target_type TEXT NOT NULL,
                target_id TEXT,
                reason TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """ if not db.is_postgres else """
            CREATE TABLE IF NOT EXISTS admin_audit_logs (
                id SERIAL PRIMARY KEY,
                admin_id INTEGER NOT NULL,
                action TEXT NOT NULL,
                target_type TEXT NOT NULL,
                target_id TEXT,
                reason TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP::TEXT
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS user_activity_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                event_type TEXT NOT NULL,
                summary TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """ if not db.is_postgres else """
            CREATE TABLE IF NOT EXISTS user_activity_logs (
                id SERIAL PRIMARY KEY,
                user_id TEXT NOT NULL,
                event_type TEXT NOT NULL,
                summary TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP::TEXT
            )
        """)
        db.execute(
            "CREATE INDEX IF NOT EXISTS idx_user_activity_user_time "
            "ON user_activity_logs (user_id, created_at)"
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS idx_admin_audit_logs_created_at "
            "ON admin_audit_logs (created_at)"
        )
        if db.is_postgres:
            db.execute(
                "ALTER TABLE super_admins ADD COLUMN IF NOT EXISTS "
                "is_active INTEGER NOT NULL DEFAULT 1"
            )
            db.execute(
                "ALTER TABLE super_admins ADD COLUMN IF NOT EXISTS "
                "session_version INTEGER NOT NULL DEFAULT 1"
            )
            db.execute(
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS "
                "account_status TEXT NOT NULL DEFAULT 'active'"
            )
        else:
            admin_columns = {
                row["name"] for row in db.execute("PRAGMA table_info(super_admins)").fetchall()
            }
            if "is_active" not in admin_columns:
                db.execute(
                    "ALTER TABLE super_admins ADD COLUMN is_active INTEGER NOT NULL DEFAULT 1"
                )
            if "session_version" not in admin_columns:
                db.execute(
                    "ALTER TABLE super_admins ADD COLUMN session_version INTEGER NOT NULL DEFAULT 1"
                )
            users_table = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'users'"
            ).fetchone()
            if users_table:
                columns = {row["name"] for row in db.execute("PRAGMA table_info(users)").fetchall()}
                if "account_status" not in columns:
                    db.execute(
                        "ALTER TABLE users ADD COLUMN account_status TEXT NOT NULL DEFAULT 'active'"
                    )
        # Admin portal: test-account marker, admin roles, support ticket references.
        # Existing admins become owners, so nobody loses access when this runs.
        if db.is_postgres:
            db.execute(
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS "
                "is_test_account INTEGER NOT NULL DEFAULT 0"
            )
            db.execute(
                "ALTER TABLE super_admins ADD COLUMN IF NOT EXISTS "
                "role TEXT NOT NULL DEFAULT 'owner'"
            )
            db.execute("ALTER TABLE admin_audit_logs ADD COLUMN IF NOT EXISTS ticket_ref TEXT")
        else:
            _add_sqlite_column_if_missing(db, "super_admins", "role", "TEXT NOT NULL DEFAULT 'owner'")
            _add_sqlite_column_if_missing(db, "admin_audit_logs", "ticket_ref", "TEXT")
            if db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'users'").fetchone():
                _add_sqlite_column_if_missing(db, "users", "is_test_account", "INTEGER NOT NULL DEFAULT 0")
        db.execute(
            "CREATE INDEX IF NOT EXISTS idx_user_activity_event_time "
            "ON user_activity_logs (event_type, created_at)"
        )
        db.commit()


def _add_sqlite_column_if_missing(db, table, column, definition):
    columns = {row["name"] for row in db.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in columns:
        db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

def init_push_subscriptions_table():
    """Browser push subscriptions: one row per device that turned on alerts.
    Created before the account-deletion triggers that clean it up."""
    with get_db() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS push_subscriptions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                endpoint TEXT UNIQUE NOT NULL,
                p256dh TEXT NOT NULL,
                auth TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)
        db.execute("CREATE INDEX IF NOT EXISTS idx_push_subscriptions_user ON push_subscriptions (user_id)")
        db.commit()


def init_client_ops_table():
    """Operations queued on a device while offline and replayed later. The id
    the device sends is remembered so a replay that already landed (but whose
    answer was lost) is not applied twice."""
    with get_db() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS client_ops (
                user_id TEXT NOT NULL,
                op_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (user_id, op_id)
            )
        """)
        # Replays only happen within days; keep a generous 60 days of ids.
        cutoff = (datetime.now(timezone.utc) - timedelta(days=60)).isoformat()
        db.execute("DELETE FROM client_ops WHERE created_at < ?", (cutoff,))
        db.commit()


def init_billing_tables():
    """Subscriptions (one row per account), payment attempts/records, and the
    Flutterwave payment-plan ids created for each plan and price."""
    with get_db() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS subscriptions (
                user_id TEXT PRIMARY KEY,
                plan TEXT NOT NULL,
                trial_ends_at TEXT,
                period_end TEXT,
                cancel_at_period_end INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS payments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                plan TEXT NOT NULL,
                amount REAL NOT NULL,
                currency TEXT NOT NULL,
                tx_ref TEXT UNIQUE NOT NULL,
                provider_tx_id TEXT UNIQUE,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)
        db.execute("CREATE INDEX IF NOT EXISTS idx_payments_user ON payments (user_id)")
        db.execute("""
            CREATE TABLE IF NOT EXISTS provider_plans (
                plan TEXT NOT NULL,
                amount REAL NOT NULL,
                provider_plan_id TEXT NOT NULL,
                PRIMARY KEY (plan, amount)
            )
        """)
        db.commit()


def init_staff_table():
    """Staff accounts created by a business owner: which owner they work for,
    their role and the pages they may use. The staff person's login is a normal
    users row whose password the owner set."""
    with get_db() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS staff_members (
                user_id TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL,
                role TEXT NOT NULL,
                pages TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)
        db.execute("CREATE INDEX IF NOT EXISTS idx_staff_owner ON staff_members (owner_id)")
        db.commit()


def init_website_tables():
    """Business websites (one per account) and the images they use.

    Images live in the database because the host's disk is wiped on deploy.
    Created before the account-deletion triggers that clean them up."""
    with get_db() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS business_websites (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT UNIQUE NOT NULL,
                slug TEXT UNIQUE NOT NULL,
                draft TEXT NOT NULL,
                published TEXT,
                is_published INTEGER NOT NULL DEFAULT 0,
                published_at TEXT,
                updated_at TEXT NOT NULL
            )
        """)
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS website_media (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                token TEXT UNIQUE NOT NULL,
                content_type TEXT NOT NULL,
                data %s NOT NULL,
                size INTEGER NOT NULL,
                created_at TEXT NOT NULL
            )
            """ % ("BYTEA" if db.is_postgres else "BLOB")
        )
        db.execute("CREATE INDEX IF NOT EXISTS idx_website_media_user ON website_media (user_id)")
        db.commit()


def _baseline_schema():
    """Version 1 of the schema: every table, column, trigger and one-time repair the app
    has ever needed. Each step is written to be safe to run again, but it now runs once."""
    init_push_subscriptions_table()
    init_client_ops_table()
    init_billing_tables()
    init_staff_table()
    init_website_tables()
    database_url = os.environ.get("DATABASE_URL")
    if database_url and HAS_PSYCOPG2:
        # PostgreSQL Cloud Migration & Table Initialization
        tables = [
            """CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                email TEXT UNIQUE NOT NULL,
                password TEXT,
                first_name TEXT,
                last_name TEXT
            )""",
            """CREATE TABLE IF NOT EXISTS expenses (
                id SERIAL PRIMARY KEY,
                user_id TEXT NOT NULL,
                amount NUMERIC NOT NULL,
                category TEXT NOT NULL,
                description TEXT,
                date TEXT
            )""",
            """CREATE TABLE IF NOT EXISTS business_profiles (
                id SERIAL PRIMARY KEY,
                user_id TEXT UNIQUE NOT NULL,
                company_name TEXT,
                business_phone TEXT,
                business_address TEXT,
                instagram_handle TEXT,
                whatsapp_number TEXT,
                store_policy TEXT,
                brand_color TEXT DEFAULT '#1d4ed8',
                logo_url TEXT,
                store_slug TEXT,
                profile_updated_at TEXT,
                profile_change_reason TEXT,
                profile_change_note TEXT
            )""",
            """CREATE TABLE IF NOT EXISTS income (
                id SERIAL PRIMARY KEY,
                user_id TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                total_value NUMERIC NOT NULL DEFAULT 0,
                amount_paid NUMERIC NOT NULL DEFAULT 0,
                customer_name TEXT,
                payment_mode TEXT DEFAULT 'Cash',
                date TEXT,
                receipt_id TEXT,
                checkout_id TEXT,
                checkout_line_id TEXT,
                inventory_item_id INTEGER,
                quantity INTEGER NOT NULL DEFAULT 1,
                unit_price NUMERIC NOT NULL DEFAULT 0
            )""",
            """CREATE TABLE IF NOT EXISTS inventory_presets (
                id SERIAL PRIMARY KEY,
                user_id TEXT NOT NULL,
                item_name TEXT NOT NULL,
                price NUMERIC NOT NULL,
                stock INTEGER DEFAULT 0,
                track_stock INTEGER NOT NULL DEFAULT 0
            )""",
            """CREATE TABLE IF NOT EXISTS user_activity_logs (
                id SERIAL PRIMARY KEY,
                user_id TEXT NOT NULL,
                event_type TEXT NOT NULL,
                summary TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP::TEXT
            )"""
        ]
        for tbl_sql in tables:
            try:
                with get_db() as db:
                    db.execute(tbl_sql)
                    db.commit()
            except Exception as e:
                print(f"Table init note: {e}", flush=True)

        migrations = [
            "ALTER TABLE users ALTER COLUMN id DROP DEFAULT",
            "ALTER TABLE users ALTER COLUMN id TYPE TEXT USING id::TEXT",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS first_name TEXT",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS last_name TEXT",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS account_status TEXT NOT NULL DEFAULT 'active'",
            "ALTER TABLE expenses ALTER COLUMN user_id DROP DEFAULT",
            "ALTER TABLE expenses ALTER COLUMN user_id TYPE TEXT USING user_id::TEXT",
            "ALTER TABLE income ALTER COLUMN user_id DROP DEFAULT",
            "ALTER TABLE income ALTER COLUMN user_id TYPE TEXT USING user_id::TEXT",
            "ALTER TABLE business_profiles ALTER COLUMN user_id DROP DEFAULT",
            "ALTER TABLE business_profiles ALTER COLUMN user_id TYPE TEXT USING user_id::TEXT",
            "ALTER TABLE income ADD COLUMN IF NOT EXISTS receipt_id TEXT",
            "ALTER TABLE income ADD COLUMN IF NOT EXISTS description TEXT DEFAULT ''",
            "ALTER TABLE income ADD COLUMN IF NOT EXISTS total_value NUMERIC DEFAULT 0",
            "ALTER TABLE income ADD COLUMN IF NOT EXISTS amount_paid NUMERIC DEFAULT 0",
            "ALTER TABLE income ADD COLUMN IF NOT EXISTS payment_mode TEXT DEFAULT 'Cash'",
            "ALTER TABLE income ADD COLUMN IF NOT EXISTS checkout_id TEXT",
            "ALTER TABLE income ADD COLUMN IF NOT EXISTS checkout_line_id TEXT",
            "ALTER TABLE income ADD COLUMN IF NOT EXISTS inventory_item_id INTEGER",
            "ALTER TABLE income ADD COLUMN IF NOT EXISTS quantity INTEGER NOT NULL DEFAULT 1",
            "ALTER TABLE income ADD COLUMN IF NOT EXISTS unit_price NUMERIC NOT NULL DEFAULT 0",
            "ALTER TABLE inventory_presets ADD COLUMN IF NOT EXISTS track_stock INTEGER NOT NULL DEFAULT 0",
            "UPDATE inventory_presets SET track_stock = 1 WHERE stock > 0 AND track_stock = 0",
            # Optional bulk pricing: `bulk_price` buys `bulk_quantity` units.
            "ALTER TABLE inventory_presets ADD COLUMN IF NOT EXISTS bulk_quantity INTEGER",
            "ALTER TABLE inventory_presets ADD COLUMN IF NOT EXISTS bulk_price NUMERIC",
            # Stock at or below this level triggers a low-stock alert.
            "ALTER TABLE inventory_presets ADD COLUMN IF NOT EXISTS low_stock_threshold INTEGER NOT NULL DEFAULT 3",
            # Public website: which products show, and an optional photo.
            "ALTER TABLE inventory_presets ADD COLUMN IF NOT EXISTS show_on_website INTEGER NOT NULL DEFAULT 1",
            "ALTER TABLE inventory_presets ADD COLUMN IF NOT EXISTS image_url TEXT",
            "ALTER TABLE income ADD COLUMN IF NOT EXISTS sale_type TEXT NOT NULL DEFAULT 'unit'",
            "ALTER TABLE income ADD COLUMN IF NOT EXISTS bundle_count INTEGER",
            "ALTER TABLE income ADD COLUMN IF NOT EXISTS bundle_size INTEGER",
            "ALTER TABLE business_profiles ADD COLUMN IF NOT EXISTS instagram_handle TEXT",
            "ALTER TABLE business_profiles ADD COLUMN IF NOT EXISTS whatsapp_number TEXT",
            "ALTER TABLE business_profiles ADD COLUMN IF NOT EXISTS store_policy TEXT",
            "ALTER TABLE business_profiles ADD COLUMN IF NOT EXISTS brand_color TEXT DEFAULT '#1d4ed8'",
            "ALTER TABLE business_profiles ADD COLUMN IF NOT EXISTS logo_url TEXT",
            "ALTER TABLE business_profiles ADD COLUMN IF NOT EXISTS store_slug TEXT",
            "ALTER TABLE business_profiles ADD COLUMN IF NOT EXISTS profile_updated_at TEXT",
            "ALTER TABLE business_profiles ADD COLUMN IF NOT EXISTS profile_change_reason TEXT",
            "ALTER TABLE business_profiles ADD COLUMN IF NOT EXISTS profile_change_note TEXT",
            "UPDATE business_profiles SET profile_updated_at = CURRENT_TIMESTAMP::TEXT WHERE profile_updated_at IS NULL",
            """CREATE TABLE IF NOT EXISTS otp_codes (
                email TEXT NOT NULL,
                purpose TEXT NOT NULL,
                code_hash TEXT NOT NULL,
                payload TEXT,
                attempts INTEGER DEFAULT 0,
                expires TEXT NOT NULL,
                last_sent TEXT NOT NULL,
                PRIMARY KEY (email, purpose)
            )""",
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_business_profiles_store_slug ON business_profiles (store_slug)",
            "CREATE INDEX IF NOT EXISTS idx_user_activity_user_time ON user_activity_logs (user_id, created_at)",
        ]
        for alter_cmd in migrations:
            try:
                with get_db() as db:
                    db.execute(alter_cmd)
                    db.commit()
            except Exception as e:
                print(f"Migration note for '{alter_cmd}': {e}", flush=True)

        # Direct SQL deletion of a user must also remove every account-owned
        # row and any registration/reset code tied to that email.
        try:
            with get_db() as db:
                db.execute("""
                    CREATE OR REPLACE FUNCTION solobiz_cleanup_deleted_user() RETURNS TRIGGER AS $$
                    BEGIN
                        DELETE FROM expenses WHERE user_id = OLD.id;
                        DELETE FROM income WHERE user_id = OLD.id;
                        DELETE FROM business_profiles WHERE user_id = OLD.id;
                        DELETE FROM inventory_presets WHERE user_id = OLD.id;
                        DELETE FROM user_activity_logs WHERE user_id = OLD.id;
                        DELETE FROM push_subscriptions WHERE user_id = OLD.id;
                        DELETE FROM business_websites WHERE user_id = OLD.id;
                        DELETE FROM website_media WHERE user_id = OLD.id;
                        DELETE FROM subscriptions WHERE user_id = OLD.id;
                        DELETE FROM otp_codes WHERE LOWER(email) = LOWER(OLD.email);
                        RETURN OLD;
                    END;
                    $$ LANGUAGE plpgsql
                """)
                db.execute("DROP TRIGGER IF EXISTS solobiz_user_delete_cleanup ON users")
                db.execute("""
                    CREATE TRIGGER solobiz_user_delete_cleanup
                    AFTER DELETE ON users
                    FOR EACH ROW EXECUTE FUNCTION solobiz_cleanup_deleted_user()
                """)
                for table in ("expenses", "income", "business_profiles", "inventory_presets", "user_activity_logs"):
                    db.execute(
                        f"DELETE FROM {table} WHERE NOT EXISTS "
                        f"(SELECT 1 FROM users WHERE users.id = {table}.user_id)"
                    )
                db.commit()
        except Exception as cleanup_error:
            logging.error("Could not install account deletion cleanup: %s", cleanup_error, exc_info=True)

        # Fail-safe: verify and convert user_id column types to TEXT
        for target_table, target_col in [("users", "id"), ("expenses", "user_id"), ("income", "user_id"), ("business_profiles", "user_id")]:
            try:
                with get_db() as db:
                    res = db.execute(f"""
                        SELECT data_type
                        FROM information_schema.columns
                        WHERE table_name = '{target_table}' AND column_name = '{target_col}'
                    """).fetchone()
                    if res:
                        col_type = str(res["data_type"] if isinstance(res, dict) and "data_type" in res else (res[0] if hasattr(res, "__getitem__") else "")).lower()
                        if "int" in col_type:
                            print(f"{target_table}.{target_col} is '{col_type}'. Converting to TEXT...", flush=True)
                            db.execute(f"ALTER TABLE {target_table} ALTER COLUMN {target_col} DROP DEFAULT")
                            db.execute(f"ALTER TABLE {target_table} ALTER COLUMN {target_col} TYPE TEXT USING {target_col}::TEXT")
                            db.commit()
                            print(f"{target_table}.{target_col} converted to TEXT successfully!", flush=True)
            except Exception as col_ex:
                print(f"Fail-safe conversion note for {target_table}.{target_col}: {col_ex}", flush=True)
    else:
        with get_db() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY,
                    email TEXT UNIQUE NOT NULL,
                    password TEXT,
                    first_name TEXT,
                    last_name TEXT
                )
            """)
            user_columns = {row["name"] for row in db.execute("PRAGMA table_info(users)").fetchall()}
            if "first_name" not in user_columns:
                db.execute("ALTER TABLE users ADD COLUMN first_name TEXT")
            if "last_name" not in user_columns:
                db.execute("ALTER TABLE users ADD COLUMN last_name TEXT")
            if "account_status" not in user_columns:
                db.execute("ALTER TABLE users ADD COLUMN account_status TEXT NOT NULL DEFAULT 'active'")
            db.execute("""
                CREATE TABLE IF NOT EXISTS expenses (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT,
                    amount REAL NOT NULL,
                    category TEXT NOT NULL,
                    description TEXT,
                    date TEXT
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS business_profiles (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT UNIQUE,
                    company_name TEXT,
                    business_phone TEXT,
                    business_address TEXT,
                    instagram_handle TEXT,
                    whatsapp_number TEXT,
                    store_policy TEXT,
                    brand_color TEXT DEFAULT '#1d4ed8',
                    logo_url TEXT,
                    store_slug TEXT,
                    profile_updated_at TEXT,
                    profile_change_reason TEXT,
                    profile_change_note TEXT
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS income (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT,
                    description TEXT NOT NULL,
                    total_value REAL NOT NULL,
                    amount_paid REAL NOT NULL,
                    customer_name TEXT,
                    payment_mode TEXT DEFAULT 'Cash',
                    date TEXT,
                    receipt_id TEXT,
                    checkout_id TEXT,
                    checkout_line_id TEXT,
                    inventory_item_id INTEGER,
                    quantity INTEGER NOT NULL DEFAULT 1,
                    unit_price REAL NOT NULL DEFAULT 0
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS inventory_presets (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL,
                    item_name TEXT NOT NULL,
                    price REAL NOT NULL,
                    stock INTEGER DEFAULT 0,
                    track_stock INTEGER NOT NULL DEFAULT 0
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS user_activity_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """)
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_user_activity_user_time "
                "ON user_activity_logs (user_id, created_at)"
            )
            for col_name, col_type in [
                ("instagram_handle", "TEXT"),
                ("whatsapp_number", "TEXT"),
                ("store_policy", "TEXT"),
                ("brand_color", "TEXT DEFAULT '#1d4ed8'"),
                ("logo_url", "TEXT"),
                ("store_slug", "TEXT"),
                ("profile_updated_at", "TEXT"),
                ("profile_change_reason", "TEXT"),
                ("profile_change_note", "TEXT"),
            ]:
                try:
                    db.execute(f"ALTER TABLE business_profiles ADD COLUMN {col_name} {col_type}")
                except Exception:
                    pass
            db.execute(
                "UPDATE business_profiles SET profile_updated_at = ? WHERE profile_updated_at IS NULL",
                (datetime.now(timezone.utc).isoformat(),)
            )
            try:
                db.execute("ALTER TABLE income ADD COLUMN receipt_id TEXT")
            except Exception:
                pass
            for table, column, column_type in [
                ("income", "checkout_id", "TEXT"),
                ("income", "checkout_line_id", "TEXT"),
                ("income", "inventory_item_id", "INTEGER"),
                ("income", "quantity", "INTEGER NOT NULL DEFAULT 1"),
                ("income", "unit_price", "REAL NOT NULL DEFAULT 0"),
                ("inventory_presets", "track_stock", "INTEGER NOT NULL DEFAULT 0"),
                ("inventory_presets", "bulk_quantity", "INTEGER"),
                ("inventory_presets", "bulk_price", "REAL"),
                ("inventory_presets", "low_stock_threshold", "INTEGER NOT NULL DEFAULT 3"),
                ("inventory_presets", "show_on_website", "INTEGER NOT NULL DEFAULT 1"),
                ("inventory_presets", "image_url", "TEXT"),
                ("income", "sale_type", "TEXT NOT NULL DEFAULT 'unit'"),
                ("income", "bundle_count", "INTEGER"),
                ("income", "bundle_size", "INTEGER"),
            ]:
                try:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {column_type}")
                except Exception:
                    pass
            db.execute("UPDATE inventory_presets SET track_stock = 1 WHERE stock > 0 AND track_stock = 0")
            db.execute("""
                CREATE TABLE IF NOT EXISTS otp_codes (
                    email TEXT NOT NULL,
                    purpose TEXT NOT NULL,
                    code_hash TEXT NOT NULL,
                    payload TEXT,
                    attempts INTEGER DEFAULT 0,
                    expires TEXT NOT NULL,
                    last_sent TEXT NOT NULL,
                    PRIMARY KEY (email, purpose)
                )
            """)
            try:
                db.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS idx_business_profiles_store_slug "
                    "ON business_profiles (store_slug)"
                )
            except Exception:
                pass
            db.execute("DROP TRIGGER IF EXISTS solobiz_user_delete_cleanup")
            db.execute("""
                CREATE TRIGGER solobiz_user_delete_cleanup
                AFTER DELETE ON users
                BEGIN
                    DELETE FROM expenses WHERE user_id = OLD.id;
                    DELETE FROM income WHERE user_id = OLD.id;
                    DELETE FROM business_profiles WHERE user_id = OLD.id;
                    DELETE FROM inventory_presets WHERE user_id = OLD.id;
                    DELETE FROM user_activity_logs WHERE user_id = OLD.id;
                    DELETE FROM push_subscriptions WHERE user_id = OLD.id;
                    DELETE FROM business_websites WHERE user_id = OLD.id;
                    DELETE FROM website_media WHERE user_id = OLD.id;
                    DELETE FROM subscriptions WHERE user_id = OLD.id;
                    DELETE FROM otp_codes WHERE LOWER(email) = LOWER(OLD.email);
                END
            """)
            for table in ("expenses", "income", "business_profiles", "inventory_presets", "user_activity_logs"):
                db.execute(
                    f"DELETE FROM {table} WHERE NOT EXISTS "
                    f"(SELECT 1 FROM users WHERE users.id = {table}.user_id)"
                )
            db.commit()

    # Repair legacy duplicate storefront slugs so one public URL cannot expose
    # another user's business profile.
    try:
        with get_db() as db:
            rows = db.execute(
                "SELECT id, user_id, store_slug FROM business_profiles "
                "WHERE store_slug IS NOT NULL ORDER BY id ASC"
            ).fetchall()
            seen_slugs = set()
            for row in rows:
                item = dict(row)
                slug = str(item.get("store_slug") or "").strip()
                slug_key = slug.lower()
                if not slug or slug_key not in seen_slugs:
                    if slug:
                        seen_slugs.add(slug_key)
                    continue

                base_slug = slug
                owner_suffix = re.sub(r"[^a-z0-9]", "", str(item.get("user_id", "")).lower())[-8:] or "vendor"
                candidate = f"{base_slug}-{owner_suffix}"
                counter = 2
                while candidate.lower() in seen_slugs:
                    candidate = f"{base_slug}-{owner_suffix}-{counter}"
                    counter += 1
                db.execute(
                    "UPDATE business_profiles SET store_slug = ? WHERE id = ?",
                    (candidate, item["id"])
                )
                seen_slugs.add(candidate.lower())
            db.commit()
    except Exception as repair_error:
        print(f"Storefront slug repair note: {repair_error}", flush=True)

    # Failed sign-in counters for the user login form. Rows are keyed by a
    # keyed hash of the email so raw addresses are not stored here. The id
    # column exists because the PostgreSQL wrapper appends RETURNING id.
    with get_db() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS user_login_attempts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fingerprint TEXT UNIQUE NOT NULL,
                attempts INTEGER NOT NULL,
                window_started TEXT NOT NULL,
                blocked_until TEXT
            )
        """)
        db.commit()


def _drop_floor_tables():
    """Migration 0002: the community Floor tables. Runs only once DROP_FLOOR_TABLES is set,
    so an older release that still uses them keeps working (blue-green deploys). Returns
    False, so it is not recorded, until the variable is set."""
    if (os.environ.get("DROP_FLOOR_TABLES") or "").strip().lower() not in ("1", "true", "yes"):
        return False
    # Children before parents so foreign keys never block the drop.
    for table in ("community_vote", "sabi_plug_recommendation", "sabi_plug_request", "street_tip", "market_mood"):
        try:
            with get_db() as db:
                db.execute(f"DROP TABLE IF EXISTS {table}")
                db.commit()
        except Exception as drop_error:
            logging.warning("Could not drop removed Floor table %s: %s", table, drop_error)
    return True


def _add_user_test_account():
    """Migration 0003: the admin test-account marker on users. Users are excluded from
    adoption figures only when an admin sets this. Returns False while the users table
    does not exist yet, so the step is retried on a later start instead of being skipped."""
    with get_db() as db:
        if db.is_postgres:
            table = db.execute("SELECT 1 FROM information_schema.tables WHERE table_name = 'users'").fetchone()
            if not table:
                return False
            db.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS is_test_account INTEGER NOT NULL DEFAULT 0")
        else:
            table = db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'users'").fetchone()
            if not table:
                return False
            columns = {row["name"] for row in db.execute("PRAGMA table_info(users)").fetchall()}
            if "is_test_account" not in columns:
                db.execute("ALTER TABLE users ADD COLUMN is_test_account INTEGER NOT NULL DEFAULT 0")
        db.commit()
    return True


def _request_telemetry_tables():
    """Migration 0004: per-minute request counts and server-error records for System status.
    Stores route templates, status classes, durations and request IDs only."""
    with get_db() as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS request_minutes ("
            "minute TEXT NOT NULL, route TEXT NOT NULL, status_class TEXT NOT NULL, "
            "n INTEGER NOT NULL DEFAULT 0, total_ms INTEGER NOT NULL DEFAULT 0, "
            "ms_lt_250 INTEGER NOT NULL DEFAULT 0, ms_lt_500 INTEGER NOT NULL DEFAULT 0, "
            "ms_lt_1000 INTEGER NOT NULL DEFAULT 0, ms_lt_2500 INTEGER NOT NULL DEFAULT 0, "
            "ms_lt_5000 INTEGER NOT NULL DEFAULT 0, ms_gte_5000 INTEGER NOT NULL DEFAULT 0, "
            "PRIMARY KEY (minute, route, status_class))"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS request_errors ("
            "request_id TEXT PRIMARY KEY, created_at TEXT NOT NULL, route TEXT NOT NULL, "
            "status INTEGER NOT NULL, duration_ms INTEGER NOT NULL)"
        )
        db.execute("CREATE INDEX IF NOT EXISTS idx_request_errors_created ON request_errors (created_at)")

def _client_op_status_column():
    """Migration 0005: offline operations are claimed (pending) before they are applied, then
    marked done. Rows that already exist were applied, so they start as done."""
    with get_db() as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS client_ops ("
            "user_id TEXT NOT NULL, op_id TEXT NOT NULL, created_at TEXT NOT NULL, "
            "status TEXT NOT NULL DEFAULT 'done', PRIMARY KEY (user_id, op_id))"
        )
        if db.is_postgres:
            db.execute("ALTER TABLE client_ops ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'done'")
        else:
            columns = {row["name"] for row in db.execute("PRAGMA table_info(client_ops)").fetchall()}
            if "status" not in columns:
                db.execute("ALTER TABLE client_ops ADD COLUMN status TEXT NOT NULL DEFAULT 'done'")
        db.commit()
    return True


def _business_dates():
    """Migration 0007: sales and expenses get the business date they belong to (entry_date,
    YYYY-MM-DD) and the real time they were entered (entered_at). Existing rows keep their
    saved date; their business date is the day they were saved."""
    with get_db() as db:
        for table in ("income", "expenses"):
            if db.is_postgres:
                db.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS entry_date TEXT")
                db.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS entered_at TEXT")
            else:
                existing = {row["name"] for row in db.execute(f"PRAGMA table_info({table})").fetchall()}
                if "entry_date" not in existing:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN entry_date TEXT")
                if "entered_at" not in existing:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN entered_at TEXT")
            db.execute(f"UPDATE {table} SET entry_date = substr(date, 1, 10) WHERE entry_date IS NULL")
            db.execute(f"CREATE INDEX IF NOT EXISTS idx_{table}_entry_date ON {table} (user_id, entry_date)")
        db.commit()
    return True


def _expense_categories():
    """Migration 0008: each business keeps its own expense categories. The table starts empty;
    a business's list is created the first time it is needed, with the defaults and the names
    it already used."""
    with get_db() as db:
        if db.is_postgres:
            db.execute("""CREATE TABLE IF NOT EXISTS expense_categories (
                id SERIAL PRIMARY KEY,
                user_id TEXT NOT NULL,
                name TEXT NOT NULL,
                archived INTEGER NOT NULL DEFAULT 0,
                created_at TEXT
            )""")
        else:
            db.execute("""CREATE TABLE IF NOT EXISTS expense_categories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                name TEXT NOT NULL,
                archived INTEGER NOT NULL DEFAULT 0,
                created_at TEXT
            )""")
        db.execute("CREATE INDEX IF NOT EXISTS idx_expense_categories_user ON expense_categories (user_id)")
        db.commit()
    return True


def _money_in():
    """Migration 0009: money in that is not a sale (owner capital, loans, refunds, other)."""
    with get_db() as db:
        if db.is_postgres:
            db.execute("""CREATE TABLE IF NOT EXISTS money_in (
                id SERIAL PRIMARY KEY,
                user_id TEXT NOT NULL,
                amount NUMERIC NOT NULL,
                kind TEXT NOT NULL,
                description TEXT,
                date TEXT,
                entry_date TEXT,
                entered_at TEXT
            )""")
        else:
            db.execute("""CREATE TABLE IF NOT EXISTS money_in (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                amount REAL NOT NULL,
                kind TEXT NOT NULL,
                description TEXT,
                date TEXT,
                entry_date TEXT,
                entered_at TEXT
            )""")
        db.execute("CREATE INDEX IF NOT EXISTS idx_money_in_user_day ON money_in (user_id, entry_date)")
        db.commit()
    return True


def _create_missing_default_accounts(db):
    """Give every business owner a default Cash account if they have no accounts. Staff members are
    not businesses and get none. Safe to call often."""
    now = datetime.now(timezone.utc)
    db.execute(
        """INSERT INTO accounts (user_id, name, is_default, archived, opening_kobo, opening_date, created_at)
           SELECT u.id, 'Cash', 1, 0, 0, ?, ? FROM users u
           WHERE u.id NOT IN (SELECT user_id FROM staff_members)
             AND NOT EXISTS (SELECT 1 FROM accounts a WHERE a.user_id = u.id)""",
        (now.strftime("%Y-%m-%d"), now.isoformat()),
    )


def _accounts():
    """Migration 0010: accounts. Each business gets one default account named Cash. Expenses and
    Money In are linked to the default account. Safe to rerun: every step checks what is there."""
    with get_db() as db:
        if db.is_postgres:
            db.execute("""CREATE TABLE IF NOT EXISTS accounts (
                id SERIAL PRIMARY KEY,
                user_id TEXT NOT NULL,
                name TEXT NOT NULL,
                is_default INTEGER NOT NULL DEFAULT 0,
                archived INTEGER NOT NULL DEFAULT 0,
                opening_kobo BIGINT NOT NULL DEFAULT 0,
                opening_date TEXT,
                created_at TEXT
            )""")
            db.execute("ALTER TABLE expenses ADD COLUMN IF NOT EXISTS account_id INTEGER")
            db.execute("ALTER TABLE money_in ADD COLUMN IF NOT EXISTS account_id INTEGER")
        else:
            db.execute("""CREATE TABLE IF NOT EXISTS accounts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                name TEXT NOT NULL,
                is_default INTEGER NOT NULL DEFAULT 0,
                archived INTEGER NOT NULL DEFAULT 0,
                opening_kobo INTEGER NOT NULL DEFAULT 0,
                opening_date TEXT,
                created_at TEXT
            )""")
            for table in ("expenses", "money_in"):
                _add_sqlite_column_if_missing(db, table, "account_id", "INTEGER")
        # At most one default per business, enforced by the database itself.
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_accounts_one_default ON accounts (user_id) WHERE is_default = 1")
        db.execute("CREATE INDEX IF NOT EXISTS idx_accounts_user ON accounts (user_id)")
        _create_missing_default_accounts(db)
        # Existing records belong to the default account. Only rows without an account are touched.
        for table in ("expenses", "money_in"):
            db.execute(
                f"""UPDATE {table} SET account_id = (
                       SELECT a.id FROM accounts a WHERE a.user_id = {table}.user_id AND a.is_default = 1)
                   WHERE account_id IS NULL"""
            )
        db.commit()
    return True


def _account_flows():
    """Migration 0011: the sale payments ledger, transfers, and the Money In type names.
    Each sale that already has a paid amount gets one approximate payment, dated to the sale and
    counted on the default account. Safe to rerun."""
    import logging
    from api.payments import backfill_sale_payments  # local import: api imports this module
    with get_db() as db:
        if db.is_postgres:
            db.execute("""CREATE TABLE IF NOT EXISTS sale_payments (
                id SERIAL PRIMARY KEY,
                user_id TEXT NOT NULL,
                income_id INTEGER NOT NULL,
                account_id INTEGER,
                amount_kobo BIGINT NOT NULL,
                payment_date TEXT NOT NULL,
                is_approximate INTEGER NOT NULL DEFAULT 0,
                created_at TEXT
            )""")
            db.execute("ALTER TABLE money_in ADD COLUMN IF NOT EXISTS from_account_id INTEGER")
        else:
            db.execute("""CREATE TABLE IF NOT EXISTS sale_payments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                income_id INTEGER NOT NULL,
                account_id INTEGER,
                amount_kobo INTEGER NOT NULL,
                payment_date TEXT NOT NULL,
                is_approximate INTEGER NOT NULL DEFAULT 0,
                created_at TEXT
            )""")
            _add_sqlite_column_if_missing(db, "money_in", "from_account_id", "INTEGER")
        db.execute("CREATE INDEX IF NOT EXISTS idx_sale_payments_income ON sale_payments (user_id, income_id)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_sale_payments_account ON sale_payments (user_id, account_id)")
        # Money In types: the old kinds become the labels the owner now chooses from.
        for old, new in (("Owner's capital", "Owner contribution"), ("Loan received", "Loan"), ("Other money in", "Other income")):
            db.execute("UPDATE money_in SET kind = ? WHERE kind = ?", (new, old))
        _create_missing_default_accounts(db)
        db.execute(
            """UPDATE sale_payments SET account_id = (
                   SELECT a.id FROM accounts a WHERE a.user_id = sale_payments.user_id AND a.is_default = 1)
               WHERE account_id IS NULL"""
        )
        added = backfill_sale_payments(db)
        logging.getLogger("solobiz.migrations").info("0011: %s sale payment(s) backfilled as approximate", added)
        db.commit()
    return True


def _import_batches():
    """Migration 0012: import batches, so an import can be undone and can't be applied twice."""
    with get_db() as db:
        if db.is_postgres:
            db.execute("""CREATE TABLE IF NOT EXISTS import_batches (
                id SERIAL PRIMARY KEY,
                user_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                batch_key TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT,
                undone_at TEXT,
                kept_count INTEGER NOT NULL DEFAULT 0
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS import_batch_rows (
                id SERIAL PRIMARY KEY,
                batch_id INTEGER NOT NULL,
                table_name TEXT NOT NULL,
                record_id INTEGER NOT NULL,
                fingerprint TEXT NOT NULL
            )""")
        else:
            db.execute("""CREATE TABLE IF NOT EXISTS import_batches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                batch_key TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT,
                undone_at TEXT,
                kept_count INTEGER NOT NULL DEFAULT 0
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS import_batch_rows (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                batch_id INTEGER NOT NULL,
                table_name TEXT NOT NULL,
                record_id INTEGER NOT NULL,
                fingerprint TEXT NOT NULL
            )""")
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_import_batches_key ON import_batches (user_id, batch_key)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_import_batch_rows_batch ON import_batch_rows (batch_id)")
        db.commit()
    return True


# ---------------------------------------------------------------------------
# Schema migrations. Each step runs once per database and is recorded in
# schema_migrations. A new change to the schema is a new function appended to
# MIGRATIONS below. Never edit a migration that has already shipped.
# ---------------------------------------------------------------------------
def _profile_lock():
    """Migration 0013: the business profile lock. setup_completed_at starts the 7-day grace period;
    identity_changed_at starts the 90-day lock when name, phone or address changes after grace;
    identity_change_reason keeps the reason given for that change. Existing profiles are set up
    already, so they get a setup date long in the past: no grace period, and their next change
    of a locked field starts the lock."""
    with get_db() as db:
        if db.is_postgres:
            db.execute("ALTER TABLE business_profiles ADD COLUMN IF NOT EXISTS setup_completed_at TEXT")
            db.execute("ALTER TABLE business_profiles ADD COLUMN IF NOT EXISTS identity_changed_at TEXT")
            db.execute("ALTER TABLE business_profiles ADD COLUMN IF NOT EXISTS identity_change_reason TEXT")
        else:
            existing = {row["name"] for row in db.execute("PRAGMA table_info(business_profiles)").fetchall()}
            for column in ("setup_completed_at", "identity_changed_at", "identity_change_reason"):
                if column not in existing:
                    db.execute(f"ALTER TABLE business_profiles ADD COLUMN {column} TEXT")
        db.execute(
            "UPDATE business_profiles SET setup_completed_at = ? WHERE setup_completed_at IS NULL AND company_name IS NOT NULL AND company_name <> ''",
            ("1970-01-01T00:00:00+00:00",),
        )
        db.commit()


_BUSINESS_ID_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"  # no 0/O or 1/I/L, so it reads aloud clearly


def new_business_id(db):
    """A new SoloBiz business ID, SB- and eight characters, not used by any other business."""
    while True:
        candidate = "SB-" + "".join(secrets.choice(_BUSINESS_ID_ALPHABET) for _ in range(8))
        if not db.execute("SELECT 1 FROM business_profiles WHERE business_id = ?", (candidate,)).fetchone():
            return candidate


def _receipt_identity():
    """Migration 0014: the RC number (optional, typed by the owner) and the business ID (generated by
    SoloBiz, never typed) printed on receipts. Existing profiles get a business ID here. Neither field
    is part of the profile lock."""
    with get_db() as db:
        if db.is_postgres:
            db.execute("ALTER TABLE business_profiles ADD COLUMN IF NOT EXISTS rc_number TEXT")
            db.execute("ALTER TABLE business_profiles ADD COLUMN IF NOT EXISTS business_id TEXT")
        else:
            existing = {row["name"] for row in db.execute("PRAGMA table_info(business_profiles)").fetchall()}
            for column in ("rc_number", "business_id"):
                if column not in existing:
                    db.execute(f"ALTER TABLE business_profiles ADD COLUMN {column} TEXT")
        for row in db.execute("SELECT id FROM business_profiles WHERE business_id IS NULL OR business_id = ''").fetchall():
            db.execute("UPDATE business_profiles SET business_id = ? WHERE id = ?", (new_business_id(db), row["id"]))
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_business_profiles_business_id ON business_profiles(business_id)")
        db.commit()


def _receipt_proofs():
    """Migration 0015: the signed proof of each receipt, issued the first time it is printed or
    checked. Stored so every copy of a receipt carries the same code."""
    with get_db() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS receipt_proofs (
            user_id TEXT NOT NULL,
            receipt_id TEXT NOT NULL,
            business_id TEXT NOT NULL,
            total_value TEXT NOT NULL,
            issued_at TEXT NOT NULL,
            code TEXT NOT NULL,
            PRIMARY KEY (user_id, receipt_id)
        )""")
        db.execute("CREATE INDEX IF NOT EXISTS idx_receipt_proofs_business ON receipt_proofs(business_id, receipt_id)")
        db.commit()


def _sale_payment_accounts():
    """Migration 0016: every sale payment has an account. A payment with none is put on the business's
    default account, as it was before the owner could choose one. Safe to rerun: rows that already
    have an account are not touched."""
    with get_db() as db:
        db.execute(
            """UPDATE sale_payments SET account_id = (
                   SELECT a.id FROM accounts a WHERE a.user_id = sale_payments.user_id AND a.is_default = 1)
               WHERE account_id IS NULL"""
        )
        db.commit()


def _complimentary_pro():
    """Migration 0017: the complimentary Pro grant on each subscription record. All four columns are
    empty for every existing business, which means no grant. Safe to rerun."""
    with get_db() as db:
        if db.is_postgres:
            for column in ("complimentary_until TEXT", "complimentary_reason TEXT",
                           "complimentary_granted_at TEXT", "complimentary_granted_by TEXT"):
                db.execute(f"ALTER TABLE subscriptions ADD COLUMN IF NOT EXISTS {column}")
        else:
            existing = {row["name"] for row in db.execute("PRAGMA table_info(subscriptions)").fetchall()}
            for column in ("complimentary_until", "complimentary_reason", "complimentary_granted_at", "complimentary_granted_by"):
                if column not in existing:
                    db.execute(f"ALTER TABLE subscriptions ADD COLUMN {column} TEXT")
        db.commit()


def _daily_reminders():
    """Migration 0018: the daily WhatsApp reminder settings (one row per owner) and the send log.
    reminder_sends allows one reminder per owner per Lagos day (test messages are not counted).
    Only new tables and indexes: nothing existing changes. Safe to rerun."""
    with get_db() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS whatsapp_reminders (
            user_id TEXT PRIMARY KEY,
            phone_e164 TEXT,
            enabled INTEGER NOT NULL DEFAULT 0,
            send_hour INTEGER NOT NULL DEFAULT 20,
            opted_in_at TEXT,
            opted_out_at TEXT,
            updated_at TEXT NOT NULL
        )""")
        if db.is_postgres:
            db.execute("""CREATE TABLE IF NOT EXISTS reminder_sends (
                id SERIAL PRIMARY KEY,
                user_id TEXT NOT NULL,
                local_date TEXT NOT NULL,
                channel TEXT NOT NULL,
                status TEXT NOT NULL,
                provider_message_id TEXT,
                error TEXT,
                created_at TEXT NOT NULL
            )""")
        else:
            db.execute("""CREATE TABLE IF NOT EXISTS reminder_sends (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                local_date TEXT NOT NULL,
                channel TEXT NOT NULL,
                status TEXT NOT NULL,
                provider_message_id TEXT,
                error TEXT,
                created_at TEXT NOT NULL
            )""")
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_reminder_sends_one_per_day ON reminder_sends (user_id, local_date) WHERE channel <> 'test'")
        db.execute("CREATE INDEX IF NOT EXISTS idx_reminder_sends_message ON reminder_sends (provider_message_id)")
        db.commit()


def _session_version_and_receipt_index():
    """Migration 0019: users.session_version signs out every device when a password changes (each
    session carries the version it was made with), and an index for looking up a receipt number."""
    with get_db() as db:
        if db.is_postgres:
            db.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS session_version INTEGER NOT NULL DEFAULT 0")
        else:
            existing = {row["name"] for row in db.execute("PRAGMA table_info(users)").fetchall()}
            if "session_version" not in existing:
                db.execute("ALTER TABLE users ADD COLUMN session_version INTEGER NOT NULL DEFAULT 0")
        db.execute("CREATE INDEX IF NOT EXISTS idx_income_receipt ON income (user_id, receipt_id)")
        db.commit()


def _column_type(db, table, column):
    """The declared type of one column, lower case, or None when the table or column is missing."""
    if db.is_postgres:
        row = db.execute(
            "SELECT data_type FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = ? AND column_name = ?",
            (table, column),
        ).fetchone()
        return str(dict(row)["data_type"]).lower() if row else None
    for info in db.execute(f"PRAGMA table_info({table})").fetchall():
        info = dict(info)
        if info["name"] == column:
            return str(info["type"] or "").lower()
    return None


def _unique_checkout_lines():
    """Migration 0020: one saved row per line of a checkout. A double tap or two racing requests could
    save the same line twice and decrement stock twice. The extra rows are merged into the first row:
    their stock is returned, their payments move to the first row, and they are deleted. Then a unique
    index stops a line being saved twice."""
    from api.payments import sync_amount_paid  # local import: api imports this module

    log = logging.getLogger("solobiz.migrations")
    with get_db() as db:
        groups = [dict(g) for g in db.execute(
            """SELECT user_id, checkout_id, checkout_line_id, MIN(id) AS keep_id FROM income
               WHERE checkout_id IS NOT NULL AND checkout_line_id IS NOT NULL
               GROUP BY user_id, checkout_id, checkout_line_id HAVING COUNT(*) > 1"""
        ).fetchall()]
        merged = 0
        for group in groups:
            extras = [dict(r) for r in db.execute(
                "SELECT id, inventory_item_id, quantity FROM income "
                "WHERE user_id = ? AND checkout_id = ? AND checkout_line_id = ? AND id <> ? ORDER BY id",
                (group["user_id"], group["checkout_id"], group["checkout_line_id"], group["keep_id"]),
            ).fetchall()]
            for extra in extras:
                if extra["inventory_item_id"] is not None and extra["quantity"]:
                    db.execute(
                        "UPDATE inventory_presets SET stock = stock + ? WHERE id = ? AND user_id = ? AND track_stock = 1",
                        (extra["quantity"], extra["inventory_item_id"], group["user_id"]),
                    )
                db.execute(
                    "UPDATE sale_payments SET income_id = ? WHERE user_id = ? AND income_id = ?",
                    (group["keep_id"], group["user_id"], extra["id"]),
                )
                db.execute("DELETE FROM income WHERE id = ? AND user_id = ?", (extra["id"], group["user_id"]))
                merged += 1
            sync_amount_paid(db, group["user_id"], group["keep_id"])
        db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_income_checkout_line "
            "ON income (user_id, checkout_id, checkout_line_id) WHERE checkout_id IS NOT NULL"
        )
        db.commit()
    log.info("0020: %s duplicate checkout line(s) merged", merged)


ORPHAN_TABLES = ("expenses", "income", "business_profiles", "inventory_presets", "user_activity_logs")


def _remove_orphans():
    """Migration 0021: rows whose owner no longer exists, left behind before account deletion removed
    them. Each table's count is logged before it is deleted. A table whose user_id type does not match
    users.id is skipped rather than matched wrongly. Startup itself never deletes rows."""
    log = logging.getLogger("solobiz.migrations")
    with get_db() as db:
        owner_type = _column_type(db, "users", "id")
        if owner_type is None:
            return
        for table in ORPHAN_TABLES:
            if _column_type(db, table, "user_id") != owner_type:
                log.warning("0021: %s skipped, its user_id type does not match users.id", table)
                continue
            where = f"NOT EXISTS (SELECT 1 FROM users WHERE users.id = {table}.user_id)"
            count = dict(db.execute(f"SELECT COUNT(*) AS n FROM {table} WHERE {where}").fetchone())["n"]
            log.info("0021: %s orphan row(s) found in %s", count, table)
            if count:
                db.execute(f"DELETE FROM {table} WHERE {where}")
        db.commit()


def _whatsapp_number_verification():
    """Migration 0022: a reminder number gets reminders only after its 6-digit code is confirmed.
    verified_at is set on confirmation. Existing rows have no verified_at, so they count as unverified."""
    with get_db() as db:
        if db.is_postgres:
            db.execute("ALTER TABLE whatsapp_reminders ADD COLUMN IF NOT EXISTS verified_at TEXT")
        elif _column_type(db, "whatsapp_reminders", "verified_at") is None:
            db.execute("ALTER TABLE whatsapp_reminders ADD COLUMN verified_at TEXT")
        db.commit()


MIGRATIONS = [
    ("0001_baseline", _baseline_schema),
    ("0002_drop_floor_tables", _drop_floor_tables),
    ("0003_user_test_account", _add_user_test_account),
    ("0004_request_telemetry", _request_telemetry_tables),
    ("0005_client_op_status", _client_op_status_column),
    ("0007_business_dates", _business_dates),
    ("0008_expense_categories", _expense_categories),
    ("0009_money_in", _money_in),
    ("0010_accounts", _accounts),
    ("0011_account_flows", _account_flows),
    ("0012_import_batches", _import_batches),
    ("0013_profile_lock", _profile_lock),
    ("0014_receipt_identity", _receipt_identity),
    ("0015_receipt_proofs", _receipt_proofs),
    ("0016_sale_payment_accounts", _sale_payment_accounts),
    ("0017_complimentary_pro", _complimentary_pro),
    ("0018_daily_reminders", _daily_reminders),
    ("0019_session_version", _session_version_and_receipt_index),
    ("0020_unique_checkout_lines", _unique_checkout_lines),
    ("0021_remove_orphans", _remove_orphans),
    ("0022_whatsapp_verified", _whatsapp_number_verification),
]

_MIGRATION_LOCK_ID = 730001  # PostgreSQL advisory lock: one server migrates at a time


def _ensure_migrations_table(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        "version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    db.commit()


def run_migrations(migrations=None):
    """Apply every migration not yet recorded, in order. Returns the names applied now.
    On a database that is already up to date this is one query and nothing else."""
    migrations = MIGRATIONS if migrations is None else migrations
    with get_db() as db:
        _ensure_migrations_table(db)
        recorded = {dict(r)["version"] for r in db.execute("SELECT version FROM schema_migrations").fetchall()}
    if all(name in recorded for name, _ in migrations):
        return []
    applied_now = []
    is_postgres = bool(os.environ.get("DATABASE_URL") and HAS_PSYCOPG2)
    lock_db = get_db()
    try:
        if is_postgres:
            lock_db.execute("SELECT pg_advisory_lock(%s)" % _MIGRATION_LOCK_ID)
        with get_db() as db:
            _ensure_migrations_table(db)
        for name, step in migrations:
            with get_db() as db:
                done = db.execute("SELECT 1 FROM schema_migrations WHERE version = ?", (name,)).fetchone()
            if done:
                continue
            logging.info("Applying schema migration %s", name)
            if step() is False:          # not ready yet (e.g. waiting for a flag): try again next start
                continue
            with get_db() as db:
                db.execute(
                    "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                    (name, datetime.now(timezone.utc).isoformat()),
                )
                db.commit()
            applied_now.append(name)
    finally:
        if is_postgres:
            try:
                lock_db.execute("SELECT pg_advisory_unlock(%s)" % _MIGRATION_LOCK_ID)
            except Exception:
                logging.exception("Could not release the migration lock")
        try:
            lock_db.close()
        except Exception:
            pass
    return applied_now


def init_db():
    """Bring the database up to date. Safe to call on every start: only missing steps run."""
    run_migrations()
