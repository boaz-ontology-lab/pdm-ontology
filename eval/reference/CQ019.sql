-- CQ019: model3 설비에서 가장 많이 고장 난 부품. 열: comp, count (동률이면 모두)
-- 기준 시각 2016-01-01 06:00, 교체 기록은 core.maintenance
WITH c AS (
    SELECT f.comp, count(*) AS n FROM raw.failures f
    JOIN raw.machines m ON m.machine_id = f.machine_id
    WHERE m.model = 'model3' AND f.datetime <= TIMESTAMP '2016-01-01 06:00:00'
    GROUP BY f.comp)
SELECT comp AS "comp", n AS "count" FROM c WHERE n = (SELECT max(n) FROM c) ORDER BY comp;
