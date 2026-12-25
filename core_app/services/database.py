"""Connecting to the database, and bringing an older one up to date."""

from sqlalchemy import create_engine, inspect, text

POOLER = ".pooler.supabase.com"


def driver_url(url):
    """The same address, naming the installed PostgreSQL driver (psycopg 3)."""
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix) :]
    return url


def connection_settings(url):
    """(address, engine options) for this application's own database."""
    if not url:
        raise RuntimeError("SUPABASE_DB_URL environment variable is required and not set.")
    url = driver_url(url)
    if POOLER not in url:
        return url, {}
    # Session mode (5432) keeps one of only 15 connections for every open server copy, so a council
    # with many phones used them all up. Transaction mode (6543) shares them between requests; it
    # does not support prepared statements.
    return url.replace(f"{POOLER}:5432/", f"{POOLER}:6543/"), {
        "pool_size": 2,
        "max_overflow": 6,
        "pool_timeout": 15,
        "pool_recycle": 240,
        "pool_pre_ping": True,
        "connect_args": {"prepare_threshold": None, "connect_timeout": 10},
    }


def ping(url, timeout=10):
    """Writes one row, so that Supabase doesn't pause the project for inactivity."""
    engine = create_engine(driver_url(url), connect_args={"connect_timeout": timeout})
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE IF NOT EXISTS keep_alive (id INT PRIMARY KEY, pinged_at TIMESTAMP, note TEXT)"))
        conn.execute(
            text(
                "INSERT INTO keep_alive (id, pinged_at, note) VALUES (1, NOW(), 'keep-alive') "
                "ON CONFLICT (id) DO UPDATE SET pinged_at = NOW()"
            )
        )


# Columns introduced after the first release: create_all() never alters a table that exists
ADDED_COLUMNS = (("documents", "render_options", "TEXT"), ("council_members", "seen_at", "TIMESTAMP"))


def add_missing_columns(engine):
    guard = "IF NOT EXISTS " if engine.dialect.name == "postgresql" else ""
    for table, column, kind in ADDED_COLUMNS:
        if column not in {c["name"] for c in inspect(engine).get_columns(table)}:
            with engine.begin() as conn:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {guard}{column} {kind}"))
