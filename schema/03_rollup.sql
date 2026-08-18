-- Query 4 reads a day of samples to produce one number per day. At 12 samples
-- an hour per account that is 288 rows per account per day to compute a total
-- that never changes once the day is over. Keep the answer instead.

DROP TABLE IF EXISTS health_daily;

CREATE TABLE health_daily (
    day           DATE             NOT NULL,
    account_id    INT UNSIGNED     NOT NULL,
    samples       INT UNSIGNED     NOT NULL,
    min_score     TINYINT UNSIGNED NOT NULL,
    avg_score     DECIMAL(5,2)     NOT NULL,
    flood_delta   INT UNSIGNED     NOT NULL,
    worst_trust   ENUM('trusted','cautious','restricted','cooldown') NOT NULL,
    PRIMARY KEY (day, account_id),
    KEY idx_account_day (account_id, day)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

DROP PROCEDURE IF EXISTS refresh_health_daily;

DELIMITER //
-- Rebuilds one day. Idempotent, so a failed run can simply be repeated, and
-- backfilling is a loop over dates rather than a special code path.
CREATE PROCEDURE refresh_health_daily(IN target DATE)
BEGIN
    DELETE FROM health_daily WHERE day = target;

    INSERT INTO health_daily (day, account_id, samples, min_score, avg_score, flood_delta, worst_trust)
    SELECT
        target,
        account_id,
        COUNT(*),
        MIN(score),
        ROUND(AVG(score), 2),
        MAX(flood_count) - MIN(flood_count),
        -- MAX() on an ENUM compares the strings, not the declaration order,
        -- so it would answer 'trusted' for an account that hit 'restricted'.
        -- trust_level+0 is the declaration index; ELT maps it back.
        ELT(MAX(trust_level + 0), 'trusted', 'cautious', 'restricted', 'cooldown')
    FROM health_tuned
    WHERE recorded_at >= target
      AND recorded_at < target + INTERVAL 1 DAY
    GROUP BY account_id;
END //
DELIMITER ;
