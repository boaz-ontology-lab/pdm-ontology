-- CQ022: 2015년 comp1 고장 중 정확히 24시간 전에 comp1을 가리키는 에러가 있는 건수
-- 기준 시각 2016-01-01 06:00, 교체 기록은 core.maintenance
SELECT count(*) FROM raw.failures f
WHERE f.comp = 'comp1' AND f.datetime >= TIMESTAMP '2015-01-01 00:00:00' AND f.datetime < TIMESTAMP '2016-01-01 00:00:00'
  AND EXISTS (SELECT 1 FROM raw.errors e
              JOIN ref.error_component_map x ON x.error_type = e.error_type
              WHERE e.machine_id = f.machine_id AND x.comp = 'comp1'
                AND e.datetime = f.datetime - INTERVAL '24 hours');
