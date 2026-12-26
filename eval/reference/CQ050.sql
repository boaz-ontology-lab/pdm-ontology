-- CQ050 (held-out): 벤더별 2015년 고장 건수
-- 기준 시각 2016-01-01 06:00, 교체 기록은 core.maintenance
SELECT v.vendor_id AS "vendorId", count(*) AS "count" FROM raw.failures f
JOIN raw.machines m ON m.machine_id = f.machine_id
JOIN raw.vendor_models v ON v.model = m.model
WHERE f.datetime >= TIMESTAMP '2015-01-01 00:00:00' AND f.datetime < TIMESTAMP '2016-01-01 00:00:00'
GROUP BY v.vendor_id ORDER BY v.vendor_id;
