# telemetry-warehouse

A MySQL schema for account health telemetry, and the benchmark that says why it
is shaped the way it is.

The pool I run samples every account every five minutes. At 155 accounts that
is 1.27M rows in 40 days; at 1,000 accounts it is roughly 75M rows a year. The
first version of the table was whatever came out of writing down the fields.
This is what it should have been, measured rather than asserted.

## The four queries

Schema decisions only mean something against a read pattern. These are the ones
the table actually serves:

1. **latest reading per account** — the dashboard, on every page load
2. **one account's history over a window** — drill-down
3. **accounts whose score fell recently** — alerting, every minute
4. **daily flood totals across the pool** — reporting

## Results

2.3M rows, 200 accounts × 40 days at 12 samples an hour, MySQL 8.0.46, median of
5 runs against a warm buffer pool:

| query | naive | tuned | |
|---|---|---|---|
| latest per account | 9,793 ms | 111 ms | **88×** |
| one account, one week | 150 ms | 93 ms | 1.6× |
| recent score drop | 10,576 ms | 326 ms | **32×** |
| daily flood totals | 1,158 ms | 1,049 ms | 1.1× |

| | naive | tuned |
|---|---|---|
| table + indexes | 171 MB | 108 MB |

```bash
python bench/run.py --accounts 200 --days 40 --out results.json
```

## What made the difference

**The primary key.** InnoDB clusters rows on the primary key, so making it
`(account_id, recorded_at)` stores each account's history physically together
instead of scattering it across the table in insertion order. That is the 88×:

```
naive:  type: index  key: idx_account  rows: 2295846  Extra: NULL
tuned:  type: range  key: PRIMARY      rows: 202      Extra: Using index for group-by
```

202 rows instead of 2.3M. MySQL can skip from one account's last entry to the
next without reading what is in between.

**ENUM instead of VARCHAR.** Four possible trust levels, one byte instead of a
string per row. That is most of the 171 MB → 108 MB, and smaller rows mean more
of the table fits in the buffer pool.

## What did not work

Query 4 barely moved — 1.1× — despite a covering index on
`(recorded_at, flood_count)`. The plan says why:

```
key: idx_time_flood  rows: 1149120  Extra: Using where; Using index; Using temporary
```

The index is used and covers the query, but `DATE(recorded_at)` is a function
on the indexed column, so the grouping cannot ride the index order and MySQL
builds a temporary table over 1.1M entries anyway. No index fixes that; the
query asks for a day's aggregate and the table stores five-minute samples.

The fix is to stop asking. `refresh_health_daily` rolls a day into one row per
account:

| | |
|---|---|
| read the day from the base table | 984 ms |
| read it from the rollup | 97 ms |
| cost to refresh one day | 0.31 s |

The procedure deletes and reinserts the target day, so re-running it is safe and
backfilling is a loop over dates rather than a separate code path.

## A gotcha worth knowing

`MAX()` on an ENUM column compares the **strings**, not the declaration order.
Rolling up an account that went `trusted → cautious → restricted` with
`MAX(trust_level)` returns `trusted`, because it sorts last alphabetically. The
declaration index is what you want:

```sql
ELT(MAX(trust_level + 0), 'trusted', 'cautious', 'restricted', 'cooldown')
```

A test caught this, which is the only reason it is not still in the schema.

## Layout

```
schema/01_naive.sql   the starting point
schema/02_tuned.sql   clustered key, covering index, ENUM
schema/03_rollup.sql  daily summary table and its refresh procedure
bench/run.py          load both, time the four queries
tests/test_schema.py  correctness, not timing
```

## Running it

```bash
docker run -d --name mysql-lab \
  -e MYSQL_ROOT_PASSWORD=labpass -e MYSQL_DATABASE=telemetry \
  -p 127.0.0.1:33061:3306 mysql:8.0

python bench/run.py --accounts 200 --days 40
pytest
```

Tests check that the rollup agrees with the base table, that re-running it
changes nothing, that the queries reach the indexes they were designed for, and
that a duplicate sample for one account at one instant is rejected.

## Licence

MIT.
