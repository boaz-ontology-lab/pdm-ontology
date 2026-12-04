-- CQ032: riskLevel HIGH 설비와 근거. 열: machineId, comp, errorType, errorAt
-- 기준 시각 2016-01-01 06:00, 교체 기록은 core.maintenance
WITH high AS (
    SELECT e.machine_id, x.comp, e.error_type, e.datetime AS error_at
    FROM raw.errors e
    JOIN ref.error_component_map x ON x.error_type = e.error_type
    WHERE e.datetime > TIMESTAMP '2016-01-01 06:00:00' - INTERVAL '24 hours' AND e.datetime <= TIMESTAMP '2016-01-01 06:00:00'
      AND NOT EXISTS (SELECT 1 FROM core.maintenance m
                      WHERE m.machine_id = e.machine_id AND m.comp = x.comp
                        AND m.datetime > e.datetime AND m.datetime <= TIMESTAMP '2016-01-01 06:00:00')
), last_rep AS (
    SELECT machine_id, comp, max(datetime) AS last_at
    FROM core.maintenance WHERE datetime <= TIMESTAMP '2016-01-01 06:00:00'
    GROUP BY machine_id, comp
), over90 AS (
    SELECT machine_id, comp, extract(day FROM TIMESTAMP '2016-01-01 06:00:00' - last_at)::int AS days
    FROM last_rep WHERE TIMESTAMP '2016-01-01 06:00:00' - last_at > INTERVAL '90 days'
), level AS (
    SELECT m.machine_id,
           CASE WHEN EXISTS (SELECT 1 FROM high h WHERE h.machine_id = m.machine_id) THEN 'HIGH'
                WHEN EXISTS (SELECT 1 FROM over90 o WHERE o.machine_id = m.machine_id) THEN 'MEDIUM'
                ELSE 'LOW' END AS risk_level
    FROM raw.machines m
)
SELECT machine_id AS "machineId", comp AS "comp", error_type AS "errorType", error_at AS "errorAt"
FROM high ORDER BY machine_id, comp, error_at;
