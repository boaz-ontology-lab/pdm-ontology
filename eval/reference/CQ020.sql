-- CQ020: 같은 시각에 부품 2개 이상이 함께 고장 난 적이 있는 설비
-- 기준 시각 2016-01-01 06:00, 교체 기록은 core.maintenance
SELECT DISTINCT machine_id FROM (
    SELECT machine_id, datetime FROM raw.failures WHERE datetime <= TIMESTAMP '2016-01-01 06:00:00'
    GROUP BY machine_id, datetime HAVING count(DISTINCT comp) >= 2) t
ORDER BY machine_id;
