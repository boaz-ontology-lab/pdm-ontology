-- CQ023: Vendor B 설비 중 최근 30일 고장이 난 설비
-- 기준 시각 2016-01-01 06:00, 교체 기록은 core.maintenance
SELECT DISTINCT f.machine_id FROM raw.failures f
JOIN raw.machines m ON m.machine_id = f.machine_id
JOIN raw.vendor_models v ON v.model = m.model
WHERE v.vendor_id = 2 AND f.datetime > TIMESTAMP '2016-01-01 06:00:00' - INTERVAL '30 days' AND f.datetime <= TIMESTAMP '2016-01-01 06:00:00'
ORDER BY f.machine_id;
