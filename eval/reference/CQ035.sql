-- CQ035: 2015년 예방 교체(어떤 고장의 resolvedBy도 아닌 교체) 건수
-- 기준 시각 2016-01-01 06:00, 교체 기록은 core.maintenance
WITH resolved_by AS (
    SELECT DISTINCT ON (f.failure_id) m.maint_id
    FROM raw.failures f
    JOIN core.maintenance m ON m.machine_id = f.machine_id AND m.comp = f.comp
                           AND m.datetime >= f.datetime
    ORDER BY f.failure_id, m.datetime, m.maint_id)
SELECT count(*) FROM core.maintenance m
WHERE m.datetime >= TIMESTAMP '2015-01-01 00:00:00' AND datetime < TIMESTAMP '2016-01-01 00:00:00'
  AND m.maint_id NOT IN (SELECT maint_id FROM resolved_by);
