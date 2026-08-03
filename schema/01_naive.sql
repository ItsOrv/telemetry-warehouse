-- The schema you get by writing down what you store, with no thought about
-- how it will be read. This is the starting point the benchmark measures
-- against, and it is close to what the production table actually looked like.

DROP TABLE IF EXISTS health_naive;

CREATE TABLE health_naive (
    id           BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    account_id   INT UNSIGNED    NOT NULL,
    recorded_at  DATETIME(3)     NOT NULL,
    score        TINYINT UNSIGNED NOT NULL,
    flood_count  INT UNSIGNED    NOT NULL DEFAULT 0,
    spam_reports INT UNSIGNED    NOT NULL DEFAULT 0,
    trust_level  VARCHAR(16)     NOT NULL,
    PRIMARY KEY (id),
    KEY idx_account (account_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
