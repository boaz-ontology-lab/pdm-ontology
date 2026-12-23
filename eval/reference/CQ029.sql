-- CQ029: 평균 고장 간격(서로 다른 고장 시각 기준)이 가장 짧은 설비 (시각 2개 이상)
-- 기준 시각 2016-01-01 06:00, 교체 기록은 core.maintenance
WITH t AS (SELECT DISTINCT machine_id, datetime FROM raw.failures WHERE datetime <= TIMESTAMP '2016-01-01 06:00:00'),
g AS (SELECT machine_id, (max(datetime) - min(datetime)) / (count(*) - 1) AS mtbf
      FROM t GROUP BY machine_id HAVING count(*) >= 2)
SELECT machine_id FROM g WHERE mtbf = (SELECT min(mtbf) FROM g) ORDER BY machine_id;
