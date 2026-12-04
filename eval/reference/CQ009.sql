-- CQ009: 설비 1 최근 24시간 평균 진동
-- 기준 시각 2016-01-01 06:00, 교체 기록은 core.maintenance
SELECT round(avg(vibration)::numeric, 2) FROM raw.telemetry
WHERE machine_id = 1 AND datetime > TIMESTAMP '2016-01-01 06:00:00' - INTERVAL '24 hours' AND datetime <= TIMESTAMP '2016-01-01 06:00:00';
