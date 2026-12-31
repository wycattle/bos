import io
import re
import time
import pandas as pd
from sqlalchemy import text


class FormatForNeon:
    """
    Generic Modal-side type coercion + safe write for a DataFrame going to Neon.

    Two ways to type columns:
    - `schema`: {column_name: kind} for columns with stable, known names
      (kind in 'int' | 'float' | 'date' | 'text' | 'bool')
    - `positional_rules`: [(start_idx, end_idx, kind), ...] for columns
      whose *names* change per run (e.g. tenday's rolling
      10-day date columns) but whose *position* is fixed.
      Applied by df.columns[start_idx:end_idx], not by name.
      Use end_idx=None for an open-ended run (e.g. ipiv_pivot_table's
      variable number of lact_num columns) — matches from start_idx
      to however many columns actually exist that run.

    Only handles type fidelity (dtype + real None for missing).
    Display formatting stays in bos_dashboard.
    """

    write_log = []   # (table, shape, seconds, recreated) for every write_conn this run

    _PG_TYPE_MAP = {
        "integer": "int"    , "bigint": "int"       , "smallint": "int",
        "text": "text"      , "varchar": "text"     , "char": "text",
        "date": "date"      , "timestamp": "date"   , "boolean": "bool",
        "timestamptz": "date", 
        "double precision": "float" , "real": "float",
        "numeric": "float"          , "float": "float", 
        
    }

    def __init__(self, schema: dict = None, 
                 positional_rules: list = None,  
                 sort_by: list = None):
        self.spec = {}
        for col, pg_type in (schema or {}).items():
            self.spec[col] = self._normalize_kind(pg_type)
        self.positional_rules = positional_rules or []
        # sort_by: list of (column, direction) tuples, applied left-to-right.
        self.sort_by = sort_by or []

    def _sort(self, df: pd.DataFrame) -> pd.DataFrame:
        if not self.sort_by:
            return df
        cols = [c for c, _ in self.sort_by]
        asc  = [d.lower() != "desc" for _, d in self.sort_by]
        return df.sort_values(cols, ascending=asc, kind="stable").reset_index(drop=True)

    # NOTE: apply() and apply_indexed_date() must each be defined EXACTLY
    # ONCE in this class. A Python class body executes top-to-bottom, so a
    # second `def apply(...)` anywhere below silently overwrites the first
    # in the class namespace — no error, no warning, the first definition
    # (and its call to self._sort()) just becomes permanently unreachable.
    # This has already happened twice in this file's history (both methods,
    # independently) and cost real debugging time each time because nothing
    # *fails* — sort_by is silently ignored instead. If you're tempted to
    # add a variant of either method, rename it (e.g. apply_v2) rather than
    # redefining apply/apply_indexed_date, or the same bug recurs.
    def apply(self, df: pd.DataFrame) -> pd.DataFrame:
        out = df.copy()
        if out.index.name in self.spec and out.index.name not in out.columns:
            out = out.reset_index()   # e.g. index named 'datex'
        for idx, col in enumerate(out.columns):
            kind = self.spec.get(col) or self._kind_for_positional(idx)
            out[col] = self._coerce_column(out[col], kind)
        return self._sort(out)

    def apply_indexed_date(self, df: pd.DataFrame, index_name: str = "date") -> pd.DataFrame:
        out = df.copy()
        out.index = pd.to_datetime(out.index, errors="coerce")
        out.index.name = index_name
        out = out.reset_index()
        for idx, col in enumerate(out.columns):
            if col == index_name:
                continue
            kind = self.spec.get(col) or self._kind_for_positional(idx)
            out[col] = self._coerce_column(out[col], kind)
        return self._sort(out)

    def _normalize_kind(self, pg_type: str) -> str:
        key = pg_type.strip().lower()
        key = re.sub(r"\s+primary key$", "", key)
        key = re.sub(r"\s+not null$", "", key)
        if key in {"int", "float", "date", "text", "bool"}:
            return key
        return self._PG_TYPE_MAP.get(key, None)

    @classmethod
    def from_ddl_block(cls, ddl_text: str, positional_rules: list = None):
        schema = {}
        for line in ddl_text.strip().splitlines():
            line = line.strip()
            if not line:
                continue
            parts = re.split(r"[\s,|]+", line, maxsplit=1)
            if len(parts) == 2:
                schema[parts[0]] = parts[1]
        return cls(schema=schema, positional_rules=positional_rules)

    @classmethod
    def from_information_schema(cls, table_name: str, engine, positional_rules: list = None):
        with engine.connect() as conn:
            rows = conn.execute(text(
                "SELECT column_name, data_type FROM information_schema.columns "
                "WHERE table_name = :t ORDER BY ordinal_position"
            ), {"t": table_name}).fetchall()
        schema = {r[0]: r[1] for r in rows}
        return cls(schema=schema, positional_rules=positional_rules)

    def _kind_for_positional(self, col_idx: int):              #to handle cols in the ipiv_pivot_table
        for start, end, kind in self.positional_rules:
            if start <= col_idx and (end is None or col_idx < end):
                return kind
        return None

    def _coerce_column(self, series: pd.Series, kind: str) -> pd.Series:
        if kind == "date":
            if isinstance(series.dtype, pd.PeriodDtype):
                series = series.dt.to_timestamp()
            elif series.dtype == object:
                series = series.map(
                    lambda v: v.to_timestamp() if isinstance(v, pd.Period) else v)
            return pd.to_datetime(series, errors="coerce")
        elif kind == "int":
            return pd.to_numeric(series, errors="coerce").round(0).astype("Int64")
        elif kind == "float":
            return pd.to_numeric(series, errors="coerce")
        elif kind == "bool":
            return series.astype("boolean")
        elif kind == "text":
            out = series.astype(str)
            return out.replace(["nan", "NaN", "None", "<NA>"], None)
        else:
            if not pd.api.types.is_numeric_dtype(series):
                return series.where(series.notna(), None)
            return series

    def _pk_clause(self, pk_col):
        if isinstance(pk_col, (list, tuple)):
            return ", ".join(f'"{c}"' for c in pk_col)
        return f'"{pk_col}"'

    def _copy_into(self, typed: pd.DataFrame, table_name: str, conn):
        """Bulk-load `typed` into an existing table with Postgres COPY (one round trip).

        DataFrame.to_sql splits wide frames into many INSERT batches (SQLAlchemy caps
        bind parameters per statement), and each batch is a separate network round
        trip -- ~30 of them for fullday.  COPY streams everything in a single one.

        Runs on the same DBAPI connection as `conn`, so it is part of the caller's
        transaction (TRUNCATE + COPY commit or roll back together).
        Notes: empty fields load as NULL (NaN / NA / NaT are written as empty), and
        the table must already have exactly these columns -- _replace_table checks that.
        """
        buf = io.StringIO()
        typed.to_csv(buf, index=False, header=False, na_rep="")
        buf.seek(0)
        cols = ", ".join('"' + str(c).replace('"', '""') + '"' for c in typed.columns)
        cur = conn.connection.cursor()
        try:
            cur.copy_expert(
                f'COPY "{table_name}" ({cols}) FROM STDIN WITH (FORMAT csv)', buf)
        finally:
            cur.close()

    def _replace_table(self, typed: pd.DataFrame, table_name: str, conn) -> bool:
        """Replace table contents without breaking dependent views.

        Returns True if the table was (re)created (so a PK must be added),
        False if existing table was truncated and reloaded (PK preserved).
        """
        existing = [r[0] for r in conn.execute(text(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = :t "
            "ORDER BY ordinal_position"), {"t": table_name})]

        # str(): information_schema returns names as text, but some frames (fullday)
        # use int wy_ids as column labels, which would never compare equal.
        if existing and existing == [str(c) for c in typed.columns]:
            conn.execute(text(f'TRUNCATE TABLE "{table_name}"'))
            self._copy_into(typed, table_name, conn)
            return False

        # Schema changed (or table absent): save dependent views, drop, recreate, restore.
        views = conn.execute(text("""
            WITH RECURSIVE deps AS (
                SELECT c.oid, 1 AS depth
                FROM pg_class t
                JOIN pg_depend d ON d.refobjid = t.oid AND d.deptype = 'n'
                JOIN pg_rewrite r ON r.oid = d.objid
                JOIN pg_class c ON c.oid = r.ev_class AND c.oid <> t.oid
                WHERE t.oid = to_regclass(:t)
                UNION
                SELECT c.oid, deps.depth + 1
                FROM deps
                JOIN pg_depend d ON d.refobjid = deps.oid AND d.deptype = 'n'
                JOIN pg_rewrite r ON r.oid = d.objid
                JOIN pg_class c ON c.oid = r.ev_class AND c.oid <> deps.oid
            )
            SELECT n.nspname, c.relname, pg_get_viewdef(c.oid, true), MAX(deps.depth) AS depth
            FROM deps JOIN pg_class c ON c.oid = deps.oid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE c.relkind = 'v'
            GROUP BY n.nspname, c.relname, c.oid
            ORDER BY depth
        """), {"t": f'"{table_name}"'}).fetchall()

        if existing:
            conn.execute(text(f'DROP TABLE "{table_name}" CASCADE'))
        typed.to_sql(table_name, conn, if_exists='replace', index=False)
        for schema, name, definition, _ in views:
            conn.execute(text(f'CREATE VIEW "{schema}"."{name}" AS {definition}'))
            print(f"[neon] restored view {name}")
        return True

    def write(self, df: pd.DataFrame, table_name: str, engine, pk_col=None,
              indexed_date: bool = False, date_index_name: str = "date"):
        typed = (self.apply_indexed_date(df, date_index_name)
                 if indexed_date else self.apply(df))

        with engine.begin() as conn:
            replaced = self._replace_table(typed, table_name, conn)
            print(f"[neon] {table_name} written: {typed.shape}")

            if pk_col and replaced:
                conn.execute(text(
                    f'ALTER TABLE "{table_name}" ADD PRIMARY KEY ({self._pk_clause(pk_col)})'
                ))

        return typed

    @staticmethod
    def write_many(jobs: list, conn):
        """Write several tables in as few round trips as possible (same transaction).

        jobs: list of dicts with keys
            fmt          FormatForNeon instance for that table
            df           the raw DataFrame
            table_name   destination table
            pk_col       (optional) primary key column(s), only used if the table is recreated
            indexed_date (optional) True if df is indexed by date
            date_index_name (optional) name for that index column, default "date"

        Instead of a column check + TRUNCATE + COPY per table (3+ round trips each),
        this does ONE column check for all tables, ONE multi-table TRUNCATE for every
        table whose columns are unchanged, then one COPY per table.  Any table whose
        columns changed (or that doesn't exist yet) falls back to _replace_table, i.e.
        the old drop / recreate / restore-views path.
        """
        typed = []
        for j in jobs:
            fmt = j["fmt"]
            if j.get("indexed_date"):
                typed.append(fmt.apply_indexed_date(j["df"], j.get("date_index_name", "date")))
            else:
                typed.append(fmt.apply(j["df"]))

        t0 = time.perf_counter()
        names = [j["table_name"] for j in jobs]
        rows = conn.execute(text(
            "SELECT table_name::text, column_name::text FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name::text = ANY(:names) "
            "ORDER BY table_name, ordinal_position"), {"names": names}).fetchall()
        existing = {}
        for tname, col in rows:
            existing.setdefault(tname, []).append(col)

        # str(): information_schema gives text, some frames (fullday) have int column labels.
        unchanged = [existing.get(j["table_name"]) == [str(c) for c in t.columns]
                     for j, t in zip(jobs, typed)]
        to_truncate = [f'"{j["table_name"]}"' for j, ok in zip(jobs, unchanged) if ok]
        if to_truncate:
            conn.execute(text("TRUNCATE TABLE " + ", ".join(to_truncate)))
        print(f"[neon] column check + truncate ({len(to_truncate)} tables): "
              f"[timing] {time.perf_counter() - t0:.1f}s")

        for j, t, ok in zip(jobs, typed, unchanged):
            name = j["table_name"]
            t1 = time.perf_counter()
            if ok:
                j["fmt"]._copy_into(t, name, conn)
                replaced = False
            else:
                replaced = j["fmt"]._replace_table(t, name, conn)
                if j.get("pk_col") and replaced:
                    conn.execute(text(
                        f'ALTER TABLE "{name}" ADD PRIMARY KEY ({j["fmt"]._pk_clause(j["pk_col"])})'))
            elapsed = time.perf_counter() - t1
            FormatForNeon.write_log.append((name, t.shape, elapsed, replaced))
            print(f"[neon] {name} written: {t.shape}  [timing] {elapsed:.1f}s, recreated={replaced}")

    def write_conn(self, df: pd.DataFrame, table_name: str, conn, pk_col=None,
                   indexed_date: bool = False, date_index_name: str = "date"):
        typed = (self.apply_indexed_date(df, date_index_name)
                 if indexed_date else self.apply(df))

        t0 = time.perf_counter()
        replaced = self._replace_table(typed, table_name, conn)

        if pk_col and replaced:
            conn.execute(text(
                f'ALTER TABLE "{table_name}" ADD PRIMARY KEY ({self._pk_clause(pk_col)})'
            ))
        elapsed = time.perf_counter() - t0
        FormatForNeon.write_log.append((table_name, typed.shape, elapsed, replaced))
        print(f"[neon] {table_name} written: {typed.shape}  "
              f"[timing] {elapsed:.1f}s, recreated={replaced}")

        return typed