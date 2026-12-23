-- CQ047 (held-out): 최근 14일 평균 rotate가 가장 낮은 설비
-- 기준 시각 2016-01-01 06:00, 교체 기록은 core.maintenance
WITH a AS (SELECT machine_id, avg(rotate) AS v FROM raw.telemetry
           WHERE datetime > TIMESTAMP '2016-01-01 06:00:00' - INTERVAL '14 days' AND datetime <= TIMESTAMP '2016-01-01 06:00:00'
           GROUP BY machine_id)
SELECT machine_id FROM a WHERE v = (SELECT min(v) FROM a) ORDER BY machine_id;
