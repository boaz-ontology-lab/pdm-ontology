-- CQ024: 같은 부품 고장 두 건 사이 간격이 0초 초과 30일 이하인 설비
-- 기준 시각 2016-01-01 06:00, 교체 기록은 core.maintenance
SELECT DISTINCT a.machine_id FROM raw.failures a
JOIN raw.failures b ON b.machine_id = a.machine_id AND b.comp = a.comp
WHERE a.datetime <= TIMESTAMP '2016-01-01 06:00:00' AND b.datetime <= TIMESTAMP '2016-01-01 06:00:00'
  AND b.datetime > a.datetime AND b.datetime - a.datetime <= INTERVAL '30 days'
ORDER BY a.machine_id;
