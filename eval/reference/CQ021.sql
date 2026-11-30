WITH machines_with_recent_errors AS (
    SELECT machine_id
    FROM raw.errors
    WHERE datetime > TIMESTAMP '2016-01-01 06:00:00' - INTERVAL '7 days'
      AND datetime <= TIMESTAMP '2016-01-01 06:00:00'
    GROUP BY machine_id
    HAVING COUNT(*) >= 3
), machines_with_overdue_components AS (
    SELECT machine_id, comp
    FROM core.maintenance
    WHERE datetime <= TIMESTAMP '2016-01-01 06:00:00'
    GROUP BY machine_id, comp
    HAVING MAX(datetime) < TIMESTAMP '2016-01-01 06:00:00' - INTERVAL '90 days'
)
SELECT machine_id FROM machines_with_recent_errors
INTERSECT
SELECT machine_id FROM machines_with_overdue_components
ORDER BY machine_id;
