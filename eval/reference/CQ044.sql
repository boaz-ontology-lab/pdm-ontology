-- CQ044: [m17_replaced] 설비 17 부품별 마지막 교체 시각. 열: comp, lastReplacedAt (CQ016의 짝)
-- 기준 시각 2016-01-01 06:00, 교체 기록은 core.maintenance
SELECT comp AS "comp", max(datetime) AS "lastReplacedAt"
FROM core.maintenance
WHERE machine_id = 17 AND datetime <= TIMESTAMP '2016-01-01 06:00:00'
GROUP BY comp ORDER BY comp;
