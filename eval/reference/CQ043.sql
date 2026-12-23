-- CQ043: [m17_replaced] 미해결 고장이 있는 설비 (CQ031의 짝)
-- 기준 시각 2016-01-01 06:00, 교체 기록은 core.maintenance
WITH u AS (SELECT f.failure_id, f.machine_id, f.comp, f.datetime
    FROM raw.failures f
    WHERE f.datetime <= TIMESTAMP '2016-01-01 06:00:00'
      AND NOT EXISTS (SELECT 1 FROM core.maintenance m
                      WHERE m.machine_id = f.machine_id AND m.comp = f.comp
                        AND m.datetime >= f.datetime AND m.datetime <= TIMESTAMP '2016-01-01 06:00:00'))
SELECT DISTINCT machine_id FROM u ORDER BY machine_id;
