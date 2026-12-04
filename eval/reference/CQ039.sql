-- CQ039: [m88_comp2_done] 설비 88 미해결 고장. 열: machineId, comp, datetime
-- 기준 시각 2016-01-01 06:00, 교체 기록은 core.maintenance
WITH u AS (SELECT f.failure_id, f.machine_id, f.comp, f.datetime
    FROM raw.failures f
    WHERE f.datetime <= TIMESTAMP '2016-01-01 06:00:00'
      AND NOT EXISTS (SELECT 1 FROM core.maintenance m
                      WHERE m.machine_id = f.machine_id AND m.comp = f.comp
                        AND m.datetime >= f.datetime AND m.datetime <= TIMESTAMP '2016-01-01 06:00:00'))
SELECT machine_id AS "machineId", comp AS "comp", datetime AS "datetime"
FROM u WHERE machine_id = 88 ORDER BY comp, datetime;
