'''pipeline/neon/neon_connect.py '''
"""
Neon (Postgres) connection helpers.

- get_engine(): builds a SQLAlchemy engine from DATABASE_URL and attaches
  table-read tracing to it.
- read_sql_table_traced(): drop-in for pd.read_sql_table that logs the read.

DATABASE_URL comes from the environment. In a Modal container that is the
'neon-credentials' secret. Locally it comes from the shell, or from .env if
the shell doesn't set it (load_dotenv uses override=False).
"""
import hashlib
import os
import datetime
import re
import time
from pathlib import Path
import pandas as pd
from sqlalchemy import create_engine, event, text
from dotenv import load_dotenv
load_dotenv(Path(__file__).resolve().parents[2] / ".env", override=False)

from container import container  #container exists in container.py at bottom

_TABLE_RE = re.compile(r'\bFROM\s+"?(\w+)"?', re.IGNORECASE)
#his regex is designed to extract a table name following a FROM clause in a SQL string. 
# Because your decorator intercepts before_cursor_execute, it receives a statement argument—which contains the raw SQL query text

_url_fingerprint_printed = False  # TEMPORARY: print the fingerprint once per process


def _print_url_fingerprint(url: str) -> None:
    """TEMPORARY auth diagnostic. Prints a non-secret fingerprint of DATABASE_URL
    (length, short sha256, head/tail, host) so the Modal container's value can be
    compared with the local .env value. The password itself is never printed.
    Remove once the auth problem is solved."""
    global _url_fingerprint_printed
    if _url_fingerprint_printed:
        return
    _url_fingerprint_printed = True
    host = url.split("@")[-1].split("/")[0]
    print("DBURL len:", len(url),
          "sha:", hashlib.sha256(url.encode()).hexdigest()[:8],
          "head:", repr(url[:22]),
          "tail:", repr(url[-10:]),
          "host:", host)


# @event.listens_for is a built-in SQLAlchemy decorator used to hook custom logic into the database's lifecycle. 
#Instead of waiting for an application event (like a user logging in), 
# this decorator intercepts low-level database actions right as they are passing through SQLAlchemy.

def _attach_table_tracing(engine):
    """Attach a before_cursor_execute listener that records every table read
    (parsed from the SQL text) with container.record_table_read. Returns the engine."""
    @event.listens_for(engine, "before_cursor_execute")   #"before_cursor_execute" (The Hook): This is a specific core SQLAlchemy event. 
    #It fires immediately before a raw SQL query string is sent to the database driver (like psycopg2 or sqlite3)
    #The function you define right under @event.listens_for will run automatically every time a database query is executed
    def _log_tables(conn, cursor, statement, params, context, executemany):
        for match in _TABLE_RE.finditer(statement):
            container.record_table_read(match.group(1))
    return engine


# ---- Timing instrumentation ----
# Counts new connections and statements, and the time spent in each, so a run
# shows whether the time goes to connection setup, many small queries, or a few
# big ones (useful on high-latency links such as a VPN exit far away).  Result
# fetch time is NOT included in the per-statement numbers (the
# after_cursor_execute hook fires when execute returns, before rows are fetched);
# the per-dependency timings in container.py include fetch time.
_db_stats = {"engines": 0, "connects": 0, "connect_s": 0.0, "queries": 0, "query_s": 0.0}
_connect_t0 = []
_SLOW_QUERY_S = 1.0


def _attach_timing(engine):
    _db_stats["engines"] += 1

    @event.listens_for(engine, "do_connect")
    def _connect_start(dialect, conn_rec, cargs, cparams):
        _connect_t0.append(time.perf_counter())

    @event.listens_for(engine, "connect")
    def _connect_end(dbapi_conn, conn_rec):
        dt = time.perf_counter() - _connect_t0.pop() if _connect_t0 else 0.0
        _db_stats["connects"] += 1
        _db_stats["connect_s"] += dt
        print(f"[timing] new Neon connection #{_db_stats['connects']}: {dt:.2f}s")

    @event.listens_for(engine, "before_cursor_execute")
    def _q_start(conn, cursor, statement, params, context, executemany):
        context._bos_t0 = time.perf_counter()

    @event.listens_for(engine, "after_cursor_execute")
    def _q_end(conn, cursor, statement, params, context, executemany):
        dt = time.perf_counter() - getattr(context, "_bos_t0", time.perf_counter())
        _db_stats["queries"] += 1
        _db_stats["query_s"] += dt
        if dt >= _SLOW_QUERY_S:
            print(f"[timing] slow statement {dt:.2f}s (executemany={executemany}): "
                  f"{' '.join(statement.split())[:90]}")
    return engine


def print_db_stats(label: str = ""):
    s = _db_stats
    print(f"[timing] DB totals {label}: engines={s['engines']}  "
          f"connections={s['connects']} ({s['connect_s']:.1f}s)  "
          f"statements={s['queries']} ({s['query_s']:.1f}s, excl. row fetch)")


_engines = {}   # branch -> shared engine (one per process)


def get_engine(branch: str = "production"):
    """Return the shared, traced SQLAlchemy engine for the given branch.

    The engine is created once per process and reused by every caller, so its
    connection pool keeps connections open between callers.  Every new
    connection costs several network round trips (TCP + TLS + Postgres auth),
    which is very noticeable over a high-latency link such as a distant VPN exit.

    Only "production" exists; it reads DATABASE_URL from the environment.
    Raises KeyError if DATABASE_URL is unset, ValueError for an unknown branch.
    """
    if branch in _engines:
        return _engines[branch]

    url = os.environ["DATABASE_URL"]
    # _print_url_fingerprint(url)  # TEMPORARY auth diagnostic -- disabled; un-comment to debug Modal auth

    urls = {
        "production": url,
    }
    if branch not in urls:
        raise ValueError(f"Unknown branch {branch!r}; expected one of {sorted(urls)}")

    # pool_recycle: replace connections older than 5 min (Neon drops idle ones).
    # No pool_pre_ping: it would add a round trip to every checkout.
    engine = create_engine(urls[branch], pool_recycle=300)
    _engines[branch] = _attach_timing(_attach_table_tracing(engine))
    return _engines[branch]


def read_table(table_name, conn):
    """Fast replacement for pd.read_sql_table: one plain SELECT, no reflection.

    pd.read_sql_table first reflects the table (several catalog queries, i.e.
    several network round trips) just to learn column types.  This does a single
    SELECT instead, then reproduces the one dtype conversion read_sql_table did
    that matters here: DATE / TIMESTAMP columns come back as datetime64, not as
    Python date objects.
    """
    df = pd.read_sql(text(f'SELECT * FROM "{table_name}"'), conn)
    for col in df.columns:
        if df[col].dtype == object:
            non_null = df[col].dropna()
            if len(non_null) and non_null.map(
                    lambda v: isinstance(v, (datetime.date, datetime.datetime))).all():
                df[col] = pd.to_datetime(df[col])
    return df


def read_sql_table_traced(table_name, conn, **kwargs):
    """Drop-in replacement for pd.read_sql_table that also logs the read.
    The fast path is a plain SELECT, which the before_cursor_execute tracing
    hook already logs (it parses 'FROM "<table>"'), so it is not logged twice.
    Extra kwargs (index_col, parse_dates, ...) are not supported by the fast
    path; those calls fall back to pd.read_sql_table, which bypasses the hook
    and so is logged explicitly."""
    if kwargs:
        container.record_table_read(table_name)
        return pd.read_sql_table(table_name, conn, **kwargs)
    return read_table(table_name, conn)