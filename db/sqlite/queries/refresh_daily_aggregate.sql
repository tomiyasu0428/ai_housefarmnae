-- Project Nae SQLite daily aggregate refresh
-- Replace the date literal before running.

INSERT INTO daily_aggregates (
    aggregate_id,
    plant_id,
    date,
    avg_soil_moisture,
    min_soil_moisture,
    max_soil_moisture,
    avg_temperature,
    min_temperature,
    max_temperature,
    avg_humidity,
    avg_light,
    total_watering_count,
    total_watering_sec,
    image_count,
    sensor_reading_count,
    synced_to_airtable,
    synced_at
)
WITH target_date AS (
    SELECT '2026-04-09' AS value
),
sensor_rollup AS (
    SELECT
        plant_id,
        DATE(timestamp) AS date,
        AVG(soil_moisture) AS avg_soil_moisture,
        MIN(soil_moisture) AS min_soil_moisture,
        MAX(soil_moisture) AS max_soil_moisture,
        AVG(temperature) AS avg_temperature,
        MIN(temperature) AS min_temperature,
        MAX(temperature) AS max_temperature,
        AVG(humidity) AS avg_humidity,
        AVG(light) AS avg_light,
        COUNT(*) AS sensor_reading_count
    FROM sensor_logs
    WHERE DATE(timestamp) = (SELECT value FROM target_date)
    GROUP BY plant_id, DATE(timestamp)
),
watering_rollup AS (
    SELECT
        plant_id,
        DATE(timestamp) AS date,
        COUNT(*) AS total_watering_count,
        COALESCE(SUM(duration_sec), 0) AS total_watering_sec
    FROM watering_events
    WHERE DATE(timestamp) = (SELECT value FROM target_date)
    GROUP BY plant_id, DATE(timestamp)
),
image_rollup AS (
    SELECT
        plant_id,
        DATE(timestamp) AS date,
        COUNT(*) AS image_count
    FROM image_metadata
    WHERE DATE(timestamp) = (SELECT value FROM target_date)
    GROUP BY plant_id, DATE(timestamp)
),
plant_dates AS (
    SELECT plant_id, date FROM sensor_rollup
    UNION
    SELECT plant_id, date FROM watering_rollup
    UNION
    SELECT plant_id, date FROM image_rollup
)
SELECT
    printf('%s-%s', pd.plant_id, pd.date) AS aggregate_id,
    pd.plant_id,
    pd.date,
    sr.avg_soil_moisture,
    sr.min_soil_moisture,
    sr.max_soil_moisture,
    sr.avg_temperature,
    sr.min_temperature,
    sr.max_temperature,
    sr.avg_humidity,
    sr.avg_light,
    COALESCE(wr.total_watering_count, 0),
    COALESCE(wr.total_watering_sec, 0),
    COALESCE(ir.image_count, 0),
    COALESCE(sr.sensor_reading_count, 0),
    0,
    NULL
FROM plant_dates pd
LEFT JOIN sensor_rollup sr
    ON sr.plant_id = pd.plant_id AND sr.date = pd.date
LEFT JOIN watering_rollup wr
    ON wr.plant_id = pd.plant_id AND wr.date = pd.date
LEFT JOIN image_rollup ir
    ON ir.plant_id = pd.plant_id AND ir.date = pd.date
ON CONFLICT(plant_id, date) DO UPDATE SET
    avg_soil_moisture = excluded.avg_soil_moisture,
    min_soil_moisture = excluded.min_soil_moisture,
    max_soil_moisture = excluded.max_soil_moisture,
    avg_temperature = excluded.avg_temperature,
    min_temperature = excluded.min_temperature,
    max_temperature = excluded.max_temperature,
    avg_humidity = excluded.avg_humidity,
    avg_light = excluded.avg_light,
    total_watering_count = excluded.total_watering_count,
    total_watering_sec = excluded.total_watering_sec,
    image_count = excluded.image_count,
    sensor_reading_count = excluded.sensor_reading_count,
    synced_to_airtable = 0,
    synced_at = NULL;
