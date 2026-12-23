SELECT datetime
FROM core.maintenance
WHERE machine_id = 17
  AND comp = 'comp2'
  AND datetime <= TIMESTAMP '2016-01-01 06:00:00'
ORDER BY datetime DESC
LIMIT 1;
