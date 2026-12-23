-- CQ026: Vendor A, age >= 10, 2015년 하반기 고장 8건 이상
-- 기준 시각 2016-01-01 06:00, 교체 기록은 core.maintenance
SELECT m.machine_id FROM raw.machines m
JOIN raw.vendor_models v ON v.model = m.model
JOIN raw.failures f ON f.machine_id = m.machine_id
WHERE v.vendor_id = 1 AND m.age >= 10
  AND f.datetime >= TIMESTAMP '2015-07-01 00:00:00' AND f.datetime < TIMESTAMP '2016-01-01 00:00:00'
GROUP BY m.machine_id HAVING count(*) >= 8
ORDER BY m.machine_id;
