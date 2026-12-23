-- CQ007: 2015년 comp1 고장 건수
-- 기준 시각 2016-01-01 06:00, 교체 기록은 core.maintenance
SELECT count(*) FROM raw.failures WHERE comp = 'comp1' AND datetime >= TIMESTAMP '2015-01-01 00:00:00' AND datetime < TIMESTAMP '2016-01-01 00:00:00';
