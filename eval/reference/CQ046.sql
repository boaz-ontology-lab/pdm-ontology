-- CQ046 (held-out): model4 설비 중 최근 30일 에러가 없는 설비
-- 기준 시각 2016-01-01 06:00, 교체 기록은 core.maintenance
SELECT m.machine_id FROM raw.machines m
WHERE m.model = 'model4'
  AND NOT EXISTS (SELECT 1 FROM raw.errors e WHERE e.machine_id = m.machine_id
                  AND e.datetime > TIMESTAMP '2016-01-01 06:00:00' - INTERVAL '30 days' AND e.datetime <= TIMESTAMP '2016-01-01 06:00:00')
ORDER BY m.machine_id;
