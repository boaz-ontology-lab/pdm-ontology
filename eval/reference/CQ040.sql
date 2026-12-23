-- CQ040: [m88_all_done] 설비 88 riskLevel과 근거. 열: riskLevel, rule, comp, days (근거 없으면 riskLevel만 한 행)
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
), reasons AS (
    SELECT 'RECENT_ERROR_NOT_REPLACED' AS rule, comp, NULL::int AS days FROM high WHERE machine_id = 88
    UNION ALL
    SELECT 'REPLACED_OVER_90_DAYS', comp, days FROM over90 WHERE machine_id = 88)
SELECT l.risk_level AS "riskLevel", r.rule AS "rule", r.comp AS "comp", r.days AS "days"
FROM level l LEFT JOIN reasons r ON true
WHERE l.machine_id = 88
ORDER BY r.rule, r.comp;
