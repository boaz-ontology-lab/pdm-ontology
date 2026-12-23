-- CQ013: 고장이 한 번도 없는 설비
-- 기준 시각 2016-01-01 06:00, 교체 기록은 core.maintenance
SELECT m.machine_id FROM raw.machines m
WHERE NOT EXISTS (SELECT 1 FROM raw.failures f WHERE f.machine_id = m.machine_id AND f.datetime <= TIMESTAMP '2016-01-01 06:00:00')
ORDER BY m.machine_id;
