-- CQ036: [m17_wo_created] status DOWN 설비: 미해결 고장 중 OPEN 작업지시가 걸리지 않은 고장이 있다
-- 기준 시각 2016-01-01 06:00, 교체 기록은 core.maintenance
WITH u AS (SELECT f.failure_id, f.machine_id, f.comp, f.datetime
    FROM raw.failures f
    WHERE f.datetime <= TIMESTAMP '2016-01-01 06:00:00'
      AND NOT EXISTS (SELECT 1 FROM core.maintenance m
                      WHERE m.machine_id = f.machine_id AND m.comp = f.comp
                        AND m.datetime >= f.datetime AND m.datetime <= TIMESTAMP '2016-01-01 06:00:00'))
SELECT DISTINCT u.machine_id FROM u
WHERE NOT EXISTS (SELECT 1 FROM ops.work_orders w
                  WHERE w.failure_id = u.failure_id AND w.status = 'OPEN')
ORDER BY u.machine_id;
