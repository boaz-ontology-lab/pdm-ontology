-- CQ015: 최근 30일 에러가 가장 많은 설비 (동률이면 모두)
-- 기준 시각 2016-01-01 06:00, 교체 기록은 core.maintenance
WITH c AS (SELECT machine_id, count(*) AS n FROM raw.errors WHERE datetime > TIMESTAMP '2016-01-01 06:00:00' - INTERVAL '30 days' AND datetime <= TIMESTAMP '2016-01-01 06:00:00' GROUP BY machine_id)
SELECT machine_id FROM c WHERE n = (SELECT max(n) FROM c) ORDER BY machine_id;
