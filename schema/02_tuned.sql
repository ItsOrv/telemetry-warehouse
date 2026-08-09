-- Same data, arranged for the four queries this table actually serves.
--
-- 1. latest reading per account          (dashboard, every page load)
-- 2. one account's history over a window (drill-down)
-- 3. accounts whose score fell recently  (alerting, every minute)
-- 4. daily flood totals across the pool  (reporting)

DROP TABLE IF EXISTS health_tuned;

CREATE TABLE health_tuned (
    account_id   INT UNSIGNED     NOT NULL,
    recorded_at  DATETIME(3)      NOT NULL,
    score        TINYINT UNSIGNED NOT NULL,
    flood_count  INT UNSIGNED     NOT NULL DEFAULT 0,
    spam_reports INT UNSIGNED     NOT NULL DEFAULT 0,
    -- The four trust levels are a closed set. ENUM stores one byte instead of
    -- a VARCHAR per row, which at 75M rows a year is not a rounding error.
    trust_level  ENUM('trusted','cautious','restricted','cooldown') NOT NULL,

    -- InnoDB clusters on the primary key, so making it (account_id,
    -- recorded_at) stores each account's history physically together. Query 2
    -- becomes one range scan instead of a scattered secondary-index lookup
    -- followed by a row fetch per hit.
    PRIMARY KEY (account_id, recorded_at),

    -- Query 4 sweeps by time across all accounts, which the clustered key
    -- cannot serve. This one covers it without touching the base rows.
    KEY idx_time_flood (recorded_at, flood_count)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
