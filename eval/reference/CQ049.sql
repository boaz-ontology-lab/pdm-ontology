-- CQ049 (held-out): 최근 7일 comp1 에러 뒤로 comp1 교체가 없는 설비
-- 기준 시각 2016-01-01 06:00, 교체 기록은 core.maintenance
WITH e AS (SELECT e.machine_id, max(e.datetime) AS last_error FROM raw.errors e
           JOIN ref.error_component_map x ON x.error_type = e.error_type
           WHERE x.comp = 'comp1' AND e.datetime > TIMESTAMP '2016-01-01 06:00:00' - INTERVAL '7 days' AND e.datetime <= TIMESTAMP '2016-01-01 06:00:00'
           GROUP BY e.machine_id)
SELECT e.machine_id FROM e
WHERE NOT EXISTS (SELECT 1 FROM core.maintenance m WHERE m.machine_id = e.machine_id AND m.comp = 'comp1'
                  AND m.datetime > e.last_error AND m.datetime <= TIMESTAMP '2016-01-01 06:00:00')
ORDER BY e.machine_id;
