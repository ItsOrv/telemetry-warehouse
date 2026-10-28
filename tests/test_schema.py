"""Assertions about the schema, run against a real MySQL.

These are not timing tests. They check the things the benchmark's numbers rest
on: that the rollup agrees with the base table, that it can be re-run safely,
and that the queries actually reach the indexes they were designed for.
"""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

CONTAINER = os.environ.get("MYSQL_CONTAINER", "mysql-lab")
PASSWORD = os.environ.get("MYSQL_PASSWORD", "labpass")
DATABASE = os.environ.get("MYSQL_DATABASE", "telemetry")
HOST = os.environ.get("MYSQL_HOST")


def mysql(sql: str) -> str:
    if HOST:
        command = ["mysql", f"-h{HOST}", "-uroot", f"-p{PASSWORD}", DATABASE, "-N", "-B", "-e", sql]
    else:
        command = ["docker", "exec", "-i", CONTAINER,
                   "mysql", "-uroot", f"-p{PASSWORD}", DATABASE, "-N", "-B", "-e", sql]

    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        stderr = "\n".join(
            line for line in result.stderr.splitlines()
            if "password on the command line" not in line
        )
        raise RuntimeError(stderr)
    return result.stdout.strip()


@pytest.fixture(scope="session", autouse=True)
def seeded():
    """A small dataset, built in SQL so the tests need nothing but MySQL."""
    for script in ("01_naive.sql", "02_tuned.sql", "03_rollup.sql"):
        with open(os.path.join("schema", script), encoding="utf-8") as handle:
            mysql(handle.read())

    mysql(
        """
        INSERT INTO health_tuned (account_id, recorded_at, score, flood_count, spam_reports, trust_level)
        VALUES
          (1, '2026-06-20 00:00:00', 85, 0, 0, 'trusted'),
          (1, '2026-06-20 06:00:00', 70, 2, 0, 'cautious'),
          (1, '2026-06-20 12:00:00', 47, 5, 0, 'restricted'),
          (1, '2026-06-20 18:00:00', 70, 5, 0, 'cautious'),
          (2, '2026-06-20 00:00:00', 84, 0, 0, 'trusted'),
          (2, '2026-06-20 12:00:00', 86, 0, 0, 'trusted'),
          (1, '2026-06-21 00:00:00', 70, 5, 0, 'cautious');
        """
    )
    yield


def test_rollup_matches_the_base_table():
    mysql("CALL refresh_health_daily('2026-06-20')")
    rolled = mysql("SELECT samples, min_score, flood_delta FROM health_daily "
                   "WHERE day='2026-06-20' AND account_id=1")
    direct = mysql(
        "SELECT COUNT(*), MIN(score), MAX(flood_count)-MIN(flood_count) FROM health_tuned "
        "WHERE account_id=1 AND recorded_at >= '2026-06-20' AND recorded_at < '2026-06-21'"
    )
    assert rolled == direct


def test_rollup_is_idempotent():
    mysql("CALL refresh_health_daily('2026-06-20')")
    first = mysql("SELECT COUNT(*) FROM health_daily WHERE day='2026-06-20'")
    mysql("CALL refresh_health_daily('2026-06-20')")
    second = mysql("SELECT COUNT(*) FROM health_daily WHERE day='2026-06-20'")

    assert first == second == "2"


def test_rollup_excludes_the_next_day():
    """The window is half-open; a sample at midnight belongs to the next day."""
    mysql("CALL refresh_health_daily('2026-06-20')")
    samples = mysql("SELECT samples FROM health_daily WHERE day='2026-06-20' AND account_id=1")
    assert samples == "4"


def test_worst_trust_uses_enum_order():
    """MAX over the ENUM must give the worst level, not the alphabetical last."""
    mysql("CALL refresh_health_daily('2026-06-20')")
    worst = mysql("SELECT worst_trust FROM health_daily WHERE day='2026-06-20' AND account_id=1")
    assert worst == "restricted"


def test_latest_per_account_uses_the_clustered_key():
    plan = mysql("EXPLAIN SELECT account_id, MAX(recorded_at) FROM health_tuned GROUP BY account_id")
    assert "PRIMARY" in plan
    # The whole point of the clustered key: MySQL jumps between accounts
    # instead of reading every row.
    assert "index for group-by" in plan


def test_naive_latest_per_account_scans_everything():
    plan = mysql("SELECT COUNT(*) FROM health_naive")
    if plan == "0":
        pytest.skip("naive table is empty; run the benchmark to populate it")
    explain = mysql("EXPLAIN SELECT account_id, MAX(recorded_at) FROM health_naive GROUP BY account_id")
    assert "index for group-by" not in explain


def test_time_range_query_is_covered():
    plan = mysql(
        "EXPLAIN SELECT DATE(recorded_at), SUM(flood_count) FROM health_tuned "
        "WHERE recorded_at >= '2026-06-16' GROUP BY 1"
    )
    assert "idx_time_flood" in plan
    # Covered, but still a temporary table: DATE() on the indexed column means
    # the grouping cannot ride the index order. This is why the rollup exists.
    assert "Using index" in plan


def test_trust_level_is_an_enum_not_a_string():
    column_type = mysql(
        "SELECT column_type FROM information_schema.columns "
        f"WHERE table_schema='{DATABASE}' AND table_name='health_tuned' AND column_name='trust_level'"
    )
    assert column_type.startswith("enum(")


def test_primary_key_is_account_then_time():
    columns = mysql(
        "SELECT column_name FROM information_schema.key_column_usage "
        f"WHERE table_schema='{DATABASE}' AND table_name='health_tuned' "
        "AND constraint_name='PRIMARY' ORDER BY ordinal_position"
    ).split()
    assert columns == ["account_id", "recorded_at"]


def test_duplicate_sample_is_rejected():
    """One reading per account per instant; the primary key enforces it."""
    with pytest.raises(RuntimeError, match="Duplicate"):
        mysql(
            "INSERT INTO health_tuned (account_id, recorded_at, score, flood_count, spam_reports, trust_level) "
            "VALUES (1, '2026-06-20 00:00:00', 50, 0, 0, 'cautious')"
        )
