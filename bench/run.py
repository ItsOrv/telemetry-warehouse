"""Load the same rows into both schemas and time the queries they serve.

Every query is run against a warm buffer pool, repeated, and reported as a
median. The point is the ratio between the two schemas, not the absolute
milliseconds, which depend on the machine.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import statistics
import subprocess
import sys
import time
from datetime import datetime, timedelta

TRUST_LEVELS = ("trusted", "cautious", "restricted", "cooldown")
# Proportions measured on a real pool of 155 accounts over 40 days.
TRUST_WEIGHTS = (0.208, 0.787, 0.004, 0.001)
SCORE_BY_LEVEL = {"trusted": 85, "cautious": 70, "restricted": 47, "cooldown": 39}

QUERIES = {
    "latest_per_account": """
        SELECT account_id, MAX(recorded_at) FROM {table} GROUP BY account_id
    """,
    "one_account_window": """
        SELECT recorded_at, score FROM {table}
        WHERE account_id = 42
          AND recorded_at >= '{start}' AND recorded_at < '{end}'
        ORDER BY recorded_at
    """,
    "recent_score_drop": """
        SELECT account_id, MIN(score) AS worst FROM {table}
        WHERE recorded_at >= '{recent}'
        GROUP BY account_id HAVING worst < 60
    """,
    "daily_flood_totals": """
        SELECT DATE(recorded_at) AS day, SUM(flood_count) AS total
        FROM {table} WHERE recorded_at >= '{start}'
        GROUP BY day ORDER BY day
    """,
}


def mysql(sql: str, database: str = "telemetry", container: str = "mysql-lab",
          password: str = "labpass", timing: bool = False):
    command = [
        "docker", "exec", "-i", container,
        "mysql", f"-uroot", f"-p{password}", database, "-N", "-B", "-e", sql,
    ]
    started = time.perf_counter()
    result = subprocess.run(command, capture_output=True, text=True)
    elapsed = time.perf_counter() - started

    if result.returncode != 0:
        stderr = "\n".join(
            line for line in result.stderr.splitlines() if "password on the command line" not in line
        )
        raise RuntimeError(f"mysql failed: {stderr}")
    return (result.stdout, elapsed) if timing else result.stdout


def generate_rows(path: str, accounts: int, days: int, per_hour: int, seed: int = 0):
    """Write a TSV for LOAD DATA. Row-at-a-time INSERT would dominate the run."""
    rng = random.Random(seed)
    start = datetime(2026, 6, 16)
    step = timedelta(minutes=60 // per_hour)
    total = 0

    with open(path, "w", encoding="utf-8") as handle:
        for account in range(1, accounts + 1):
            flood = 0
            stamp = start
            for _ in range(days * 24 * per_hour):
                level = rng.choices(TRUST_LEVELS, weights=TRUST_WEIGHTS)[0]
                score = max(0, min(100, int(rng.gauss(SCORE_BY_LEVEL[level], 4))))
                if level in ("restricted", "cooldown") and rng.random() < 0.05:
                    flood += 1
                handle.write(
                    f"{account}\t{stamp.strftime('%Y-%m-%d %H:%M:%S.000')}\t"
                    f"{score}\t{flood}\t0\t{level}\n"
                )
                stamp += step
                total += 1
    return total


def load(table: str, columns: str, path: str, container: str):
    # secure_file_priv confines LOAD DATA INFILE to one directory.
    target = "/var/lib/mysql-files/rows.tsv"
    subprocess.run(["docker", "cp", path, f"{container}:{target}"], check=True,
                   capture_output=True)
    mysql(f"LOAD DATA INFILE '{target}' INTO TABLE {table} {columns};", container=container)


def time_query(sql: str, repeats: int, container: str) -> float:
    # One warm-up so the comparison is not about who paid for the page cache.
    mysql(sql, container=container)
    timings = [mysql(sql, container=container, timing=True)[1] for _ in range(repeats)]
    return statistics.median(timings) * 1000


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--accounts", type=int, default=200)
    parser.add_argument("--days", type=int, default=40)
    parser.add_argument("--per-hour", type=int, default=12)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--container", default="mysql-lab")
    parser.add_argument("--out")
    args = parser.parse_args()

    path = "/tmp/telemetry_rows.tsv"
    print("generating rows...", flush=True)
    rows = generate_rows(path, args.accounts, args.days, args.per_hour)
    size_mb = os.path.getsize(path) / 1024 / 1024
    print(f"{rows:,} rows ({size_mb:.0f} MB)", flush=True)

    for script in ("01_naive.sql", "02_tuned.sql", "03_rollup.sql"):
        with open(os.path.join("schema", script), encoding="utf-8") as handle:
            mysql(handle.read(), container=args.container)
    print("schemas created", flush=True)

    columns = "(account_id, recorded_at, score, flood_count, spam_reports, trust_level)"
    for table in ("health_naive", "health_tuned"):
        started = time.perf_counter()
        load(table, columns, path, args.container)
        print(f"loaded {table} in {time.perf_counter() - started:.1f}s", flush=True)

    sizes = {}
    for table in ("health_naive", "health_tuned"):
        output = mysql(
            "SELECT ROUND((data_length + index_length)/1024/1024) FROM information_schema.tables "
            f"WHERE table_schema='telemetry' AND table_name='{table}'",
            container=args.container,
        )
        sizes[table] = int(output.strip() or 0)

    window = {
        "start": "2026-06-16 00:00:00",
        "end": "2026-06-23 00:00:00",
        "recent": "2026-07-24 00:00:00",
    }

    results = {}
    for name, template in QUERIES.items():
        row = {}
        for table in ("health_naive", "health_tuned"):
            sql = template.format(table=table, **window)
            row[table] = round(time_query(sql, args.repeats, args.container), 1)
        row["speedup"] = round(row["health_naive"] / row["health_tuned"], 2)
        results[name] = row
        print(f"{name:22} naive {row['health_naive']:8.1f}ms   tuned {row['health_tuned']:8.1f}ms"
              f"   {row['speedup']:5.2f}x", flush=True)

    print("\nrefreshing the daily rollup...", flush=True)
    _, elapsed = mysql("CALL refresh_health_daily('2026-06-20')", container=args.container, timing=True)
    rollup_sql = "SELECT day, SUM(flood_delta) FROM health_daily WHERE day='2026-06-20' GROUP BY day"
    rollup_ms = time_query(rollup_sql, args.repeats, args.container)
    direct_sql = QUERIES["daily_flood_totals"].format(table="health_tuned", **window)
    direct_ms = time_query(direct_sql, args.repeats, args.container)

    payload = {
        "rows": rows,
        "accounts": args.accounts,
        "days": args.days,
        "table_size_mb": sizes,
        "queries": results,
        "rollup": {
            "refresh_seconds": round(elapsed, 2),
            "read_from_rollup_ms": round(rollup_ms, 1),
            "read_from_base_ms": round(direct_ms, 1),
        },
    }
    print(json.dumps(payload["rollup"], indent=2))
    print(f"\ntable size: naive {sizes['health_naive']} MB, tuned {sizes['health_tuned']} MB")

    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)
    return 0


if __name__ == "__main__":
    sys.exit(main())
