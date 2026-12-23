-- CQ006: error5 마지막 시각
-- 기준 시각 2016-01-01 06:00, 교체 기록은 core.maintenance
SELECT max(datetime) FROM raw.errors WHERE error_type = 'error5' AND datetime <= TIMESTAMP '2016-01-01 06:00:00';
