-- CQ008: 가장 최근 고장의 설비 (같은 시각이면 모두)
-- 기준 시각 2016-01-01 06:00, 교체 기록은 core.maintenance
SELECT DISTINCT machine_id FROM raw.failures
WHERE datetime = (SELECT max(datetime) FROM raw.failures WHERE datetime <= TIMESTAMP '2016-01-01 06:00:00')
ORDER BY machine_id;
