-- CQ028: 2015년 고장 중 같은 부품 교체 후 0초 초과 30일 미만에 다시 고장 난 설비
-- 기준 시각 2016-01-01 06:00, 교체 기록은 core.maintenance (2015년 이전 교체도 본다)
-- v3: 기간을 최근 90일에서 2015년으로 바꿨다 (최근 90일이면 정답이 빈 목록)
SELECT DISTINCT f.machine_id FROM raw.failures f
JOIN core.maintenance m ON m.machine_id = f.machine_id AND m.comp = f.comp
WHERE f.datetime >= TIMESTAMP '2015-01-01 00:00:00' AND f.datetime < TIMESTAMP '2016-01-01 00:00:00'
  AND f.datetime > m.datetime AND f.datetime - m.datetime < INTERVAL '30 days'
ORDER BY f.machine_id;
