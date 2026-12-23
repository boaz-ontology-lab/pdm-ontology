-- CQ025: 최근 7일 comp4를 가리키는 에러가 있고 최근 60일 comp4 교체가 없는 설비
-- 기준 시각 2016-01-01 06:00, 교체 기록은 core.maintenance
SELECT DISTINCT e.machine_id FROM raw.errors e
JOIN ref.error_component_map x ON x.error_type = e.error_type
WHERE x.comp = 'comp4' AND e.datetime > TIMESTAMP '2016-01-01 06:00:00' - INTERVAL '7 days' AND e.datetime <= TIMESTAMP '2016-01-01 06:00:00'
  AND NOT EXISTS (SELECT 1 FROM core.maintenance m
                  WHERE m.machine_id = e.machine_id AND m.comp = 'comp4'
                    AND m.datetime > TIMESTAMP '2016-01-01 06:00:00' - INTERVAL '60 days' AND m.datetime <= TIMESTAMP '2016-01-01 06:00:00')
ORDER BY e.machine_id;
