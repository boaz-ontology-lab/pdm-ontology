-- CQ051 (held-out): 2015년 하반기에 comp1~comp4가 모두 고장 난 설비
-- 기준 시각 2016-01-01 06:00, 교체 기록은 core.maintenance
SELECT machine_id FROM raw.failures
WHERE datetime >= TIMESTAMP '2015-07-01 00:00:00' AND datetime < TIMESTAMP '2016-01-01 00:00:00'
GROUP BY machine_id HAVING count(DISTINCT comp) = 4
ORDER BY machine_id;
