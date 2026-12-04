-- CQ014: 모델별 2015년 고장 건수. 열: model, count
-- 기준 시각 2016-01-01 06:00, 교체 기록은 core.maintenance
SELECT m.model AS "model", count(*) AS "count"
FROM raw.failures f JOIN raw.machines m ON m.machine_id = f.machine_id
WHERE f.datetime >= TIMESTAMP '2015-01-01 00:00:00' AND f.datetime < TIMESTAMP '2016-01-01 00:00:00'
GROUP BY m.model ORDER BY m.model;
