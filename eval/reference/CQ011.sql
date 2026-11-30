SELECT machine_id
FROM core.maintenance
WHERE comp = 'comp2'
  AND datetime > TIMESTAMP '2016-01-01 06:00:00' - INTERVAL '30 days'
  AND datetime <= TIMESTAMP '2016-01-01 06:00:00'
GROUP BY machine_id
HAVING COUNT(*) >= 2
ORDER BY machine_id;
