-- CQ030: 최근 7일 평균 진동이 가장 높은 설비
-- 기준 시각 2016-01-01 06:00, 교체 기록은 core.maintenance
WITH a AS (SELECT machine_id, avg(vibration) AS v FROM raw.telemetry
           WHERE datetime > TIMESTAMP '2016-01-01 06:00:00' - INTERVAL '7 days' AND datetime <= TIMESTAMP '2016-01-01 06:00:00' GROUP BY machine_id)
SELECT machine_id FROM a WHERE v = (SELECT max(v) FROM a) ORDER BY machine_id;
