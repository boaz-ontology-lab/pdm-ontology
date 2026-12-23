-- CQ003: age <= 5 인 설비 수
-- 기준 시각 2016-01-01 06:00, 교체 기록은 core.maintenance
SELECT count(*) FROM raw.machines WHERE age <= 5;
