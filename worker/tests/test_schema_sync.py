"""The Python schema (worker/jobpilot/schema.py) must match the SQL migration column for column."""
import re
from pathlib import Path

from jobpilot.schema import ENUMS, TABLES, UNIQUE

MIGRATIONS = sorted((Path(__file__).resolve().parents[2] / "supabase" / "migrations").glob("*.sql"))
SQL = "\n".join(p.read_text(encoding="utf-8") for p in MIGRATIONS)


def _sql_tables() -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for m in re.finditer(r"create table public\.(\w+) \((.*?)\n\);", SQL, re.S):
        cols = set()
        for line in m.group(2).splitlines():
            line = line.strip()
            if not line or line.startswith(("--", "unique", "primary key", "check (", "'")):
                continue
            cols.add(line.split()[0])
        out[m.group(1)] = cols
    # columns added later with ALTER TABLE … ADD COLUMN
    for m in re.finditer(r"alter table public\.(\w+)\s+(.*?);", SQL, re.S):
        for col in re.findall(r"add column\s+(\w+)", m.group(2)):
            out.setdefault(m.group(1), set()).add(col)
    return out


def test_every_table_and_column_exists_in_sql():
    sql = _sql_tables()
    for table, cols in TABLES.items():
        assert table in sql, f"table {table} missing from SQL"
        missing = [c for c in cols if c not in sql[table]]
        assert not missing, f"{table}: columns missing from SQL: {missing}"


def test_sql_has_no_extra_columns_except_generated():
    sql = _sql_tables()
    allowed_extra = {("chunks", "tsv")}
    for table, cols in sql.items():
        extra = {c for c in cols if c not in TABLES.get(table, {})} - {c for t, c in allowed_extra if t == table}
        assert not extra, f"{table}: SQL columns not in schema.py: {extra}"


def test_enum_values_match_sql_checks():
    for (table, col), values in ENUMS.items():
        found = re.search(rf"create table public\.{table} \((.*?)\n\);", SQL, re.S)
        alters = " ".join(x.group(1) for x in re.finditer(rf"alter table public\.{table}\s+(.*?);", SQL, re.S))
        block = (found.group(1) if found else "") + "\n" + alters
        # the last definition wins: a later migration may replace a check constraint
        ms = list(re.finditer(rf"check \({col} in \(([^)]*)\)\)", block, re.S))
        assert ms, f"no check constraint for {table}.{col}"
        m = ms[-1]
        sql_vals = tuple(v.strip().strip("'") for v in m.group(1).replace("\n", " ").split(","))
        assert sql_vals == values, f"{table}.{col}: {sql_vals} != {values}"


def test_unique_keys_reference_real_columns():
    for table, cols in UNIQUE.items():
        for c in cols:
            assert c in TABLES[table], f"{table}.{c} in UNIQUE but not a column"


def test_rls_enabled_for_every_table():
    rls = set()
    for m in re.finditer(r"foreach t in array array\[(.*?)\] loop", SQL, re.S):
        rls |= {x.strip().strip("'") for x in m.group(1).split(",")}
    assert rls == set(TABLES), f"RLS list differs: missing {set(TABLES) - rls}, extra {rls - set(TABLES)}"
