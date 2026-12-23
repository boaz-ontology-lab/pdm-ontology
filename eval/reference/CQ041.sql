-- CQ041: [m17_replaced] 설비 23 마지막 comp2 교체 시각 (CQ037의 짝, 액션과 무관한 설비)
-- 기준 시각 2016-01-01 06:00, 교체 기록은 core.maintenance
SELECT max(datetime) FROM core.maintenance
WHERE machine_id = 23 AND comp = 'comp2' AND datetime <= TIMESTAMP '2016-01-01 06:00:00';
