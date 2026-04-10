-- Project Nae SQLite retention maintenance

DELETE FROM sensor_logs
WHERE timestamp < datetime('now', '-180 days');

DELETE FROM system_events
WHERE timestamp < datetime('now', '-90 days')
  AND level IN ('info', 'warn');

DELETE FROM watering_events
WHERE timestamp < datetime('now', '-365 days');

VACUUM;
