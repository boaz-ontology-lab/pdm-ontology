-- CQ048 (held-out): 2015년 comp3을 가리키는 에러가 가장 많은 설비
-- 기준 시각 2016-01-01 06:00, 교체 기록은 core.maintenance
WITH c AS (SELECT e.machine_id, count(*) AS n FROM raw.errors e
           JOIN ref.error_component_map x ON x.error_type = e.error_type
           WHERE x.comp = 'comp3' AND e.datetime >= TIMESTAMP '2015-01-01 00:00:00' AND e.datetime < TIMESTAMP '2016-01-01 00:00:00'
           GROUP BY e.machine_id)
SELECT machine_id FROM c WHERE n = (SELECT max(n) FROM c) ORDER BY machine_id;
