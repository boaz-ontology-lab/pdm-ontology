-- CQ042: [m17_replaced] comp2 마지막 교체 후 90일 초과 설비 (CQ034의 짝)
-- 기준 시각 2016-01-01 06:00, 교체 기록은 core.maintenance
SELECT machine_id FROM core.maintenance
WHERE comp = 'comp2' AND datetime <= TIMESTAMP '2016-01-01 06:00:00'
GROUP BY machine_id HAVING TIMESTAMP '2016-01-01 06:00:00' - max(datetime) > INTERVAL '90 days'
ORDER BY machine_id;
