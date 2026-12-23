-- CQ005: 2015년 12월 에러 건수
-- 기준 시각 2016-01-01 06:00, 교체 기록은 core.maintenance
SELECT count(*) FROM raw.errors WHERE datetime >= TIMESTAMP '2015-12-01 00:00:00' AND datetime < TIMESTAMP '2016-01-01 00:00:00';
