-- CQ027: 설비 17의 2015-11-27 comp2 고장 직전 24시간 평균 진동 [t-24h, t)
-- 기준 시각 2016-01-01 06:00, 교체 기록은 core.maintenance
WITH t AS (SELECT datetime FROM raw.failures
           WHERE machine_id = 17 AND comp = 'comp2' AND datetime::date = DATE '2015-11-27')
SELECT round(avg(s.vibration)::numeric, 2) FROM raw.telemetry s, t
WHERE s.machine_id = 17 AND s.datetime >= t.datetime - INTERVAL '24 hours' AND s.datetime < t.datetime;
