-- CQ010: 2015년 12월 에러 종류별 건수. 열: errorType, count
-- 기준 시각 2016-01-01 06:00, 교체 기록은 core.maintenance
SELECT error_type AS "errorType", count(*) AS "count" FROM raw.errors
WHERE datetime >= TIMESTAMP '2015-12-01 00:00:00' AND datetime < TIMESTAMP '2016-01-01 00:00:00'
GROUP BY error_type ORDER BY error_type;
