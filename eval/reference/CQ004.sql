-- CQ004: Vendor B(vendor_id 2) 설비 수
-- 기준 시각 2016-01-01 06:00, 교체 기록은 core.maintenance
SELECT count(*) FROM raw.machines m
JOIN raw.vendor_models v ON v.model = m.model
WHERE v.vendor_id = 2;
