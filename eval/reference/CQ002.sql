-- CQ002: 가장 오래 쓴 설비 (동률이면 모두)
-- 기준 시각 2016-01-01 06:00, 교체 기록은 core.maintenance
SELECT machine_id FROM raw.machines
WHERE age = (SELECT max(age) FROM raw.machines)
ORDER BY machine_id;
