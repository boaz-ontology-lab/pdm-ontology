-- CQ018: Vendor A(vendor_id 1) 설비의 고장 건수
-- 기준 시각 2016-01-01 06:00, 교체 기록은 core.maintenance
SELECT count(*) FROM raw.failures f
JOIN raw.machines m ON m.machine_id = f.machine_id
JOIN raw.vendor_models v ON v.model = m.model
WHERE v.vendor_id = 1 AND f.datetime <= TIMESTAMP '2016-01-01 06:00:00';
