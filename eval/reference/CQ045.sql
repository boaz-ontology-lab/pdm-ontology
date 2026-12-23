-- CQ045 (held-out): 2015년 comp2 교체가 가장 많은 설비
-- 기준 시각 2016-01-01 06:00, 교체 기록은 core.maintenance
WITH c AS (SELECT machine_id, count(*) AS n FROM core.maintenance
           WHERE comp = 'comp2' AND datetime >= TIMESTAMP '2015-01-01 00:00:00' AND datetime < TIMESTAMP '2016-01-01 00:00:00'
           GROUP BY machine_id)
SELECT machine_id FROM c WHERE n = (SELECT max(n) FROM c) ORDER BY machine_id;
