-- Project Nae D1 initial schema
-- High-frequency operational data only.

CREATE TABLE IF NOT EXISTS sensor_logs (
    log_id TEXT PRIMARY KEY,
    plant_id TEXT NOT NULL,
    device_id TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    soil_moisture REAL,
    temperature REAL,
    humidity REAL,
    light REAL,
    source TEXT NOT NULL DEFAULT 'esp32'
        CHECK (source IN ('esp32', 'switchbot', 'manual')),
    raw_json TEXT
);

CREATE TABLE IF NOT EXISTS watering_events (
    event_id TEXT PRIMARY KEY,
    plant_id TEXT NOT NULL,
    device_id TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    duration_sec INTEGER NOT NULL CHECK (duration_sec >= 0),
    trigger TEXT NOT NULL CHECK (trigger IN ('AI', 'manual')),
    decision_id TEXT,
    result TEXT NOT NULL CHECK (result IN ('success', 'fail', 'timeout')),
    moisture_before REAL,
    moisture_after REAL,
    measured_after_at TEXT
);

CREATE TABLE IF NOT EXISTS image_metadata (
    image_id TEXT PRIMARY KEY,
    plant_id TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    camera TEXT NOT NULL CHECK (camera IN ('pi_cam', 'atom_cam')),
    angle TEXT NOT NULL CHECK (angle IN ('top', 'side')),
    r2_key TEXT NOT NULL,
    r2_url TEXT NOT NULL,
    width INTEGER CHECK (width IS NULL OR width > 0),
    height INTEGER CHECK (height IS NULL OR height > 0),
    file_size_bytes INTEGER CHECK (file_size_bytes IS NULL OR file_size_bytes >= 0),
    is_resized INTEGER NOT NULL DEFAULT 0 CHECK (is_resized IN (0, 1)),
    original_image_id TEXT,
    analysis_version TEXT
);

CREATE TABLE IF NOT EXISTS system_events (
    event_id TEXT PRIMARY KEY,
    timestamp TEXT NOT NULL,
    level TEXT NOT NULL CHECK (level IN ('info', 'warn', 'error', 'critical')),
    source TEXT NOT NULL CHECK (source IN ('esp32', 'pi', 'worker', 'switchbot', 'openai', 'x_api')),
    device_id TEXT,
    plant_id TEXT,
    event_type TEXT NOT NULL,
    message TEXT,
    detail_json TEXT
);

CREATE TABLE IF NOT EXISTS daily_aggregates (
    aggregate_id TEXT PRIMARY KEY,
    plant_id TEXT NOT NULL,
    date TEXT NOT NULL,
    avg_soil_moisture REAL,
    min_soil_moisture REAL,
    max_soil_moisture REAL,
    avg_temperature REAL,
    min_temperature REAL,
    max_temperature REAL,
    avg_humidity REAL,
    avg_light REAL,
    total_watering_count INTEGER DEFAULT 0 CHECK (total_watering_count >= 0),
    total_watering_sec INTEGER DEFAULT 0 CHECK (total_watering_sec >= 0),
    image_count INTEGER DEFAULT 0 CHECK (image_count >= 0),
    sensor_reading_count INTEGER DEFAULT 0 CHECK (sensor_reading_count >= 0),
    synced_to_airtable INTEGER NOT NULL DEFAULT 0 CHECK (synced_to_airtable IN (0, 1)),
    synced_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_sensor_plant_time ON sensor_logs(plant_id, timestamp);
CREATE INDEX IF NOT EXISTS idx_sensor_timestamp ON sensor_logs(timestamp);
CREATE INDEX IF NOT EXISTS idx_sensor_device ON sensor_logs(device_id, timestamp);

CREATE INDEX IF NOT EXISTS idx_watering_plant_time ON watering_events(plant_id, timestamp);
CREATE INDEX IF NOT EXISTS idx_watering_date ON watering_events(timestamp);

CREATE INDEX IF NOT EXISTS idx_image_plant_time ON image_metadata(plant_id, timestamp);
CREATE INDEX IF NOT EXISTS idx_image_camera ON image_metadata(camera, timestamp);

CREATE INDEX IF NOT EXISTS idx_event_time ON system_events(timestamp);
CREATE INDEX IF NOT EXISTS idx_event_level ON system_events(level, timestamp);
CREATE INDEX IF NOT EXISTS idx_event_source ON system_events(source, timestamp);
CREATE INDEX IF NOT EXISTS idx_event_device ON system_events(device_id, timestamp);

CREATE UNIQUE INDEX IF NOT EXISTS idx_aggregate_plant_date ON daily_aggregates(plant_id, date);
CREATE INDEX IF NOT EXISTS idx_aggregate_unsync ON daily_aggregates(synced_to_airtable);
