-- Project Nae Raspberry Pi SQLite schema
-- Mirrors the D1 high-frequency schema so sync logic stays simple.

PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;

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
    r2_key TEXT,
    r2_url TEXT,
    width INTEGER CHECK (width IS NULL OR width > 0),
    height INTEGER CHECK (height IS NULL OR height > 0),
    file_size_bytes INTEGER CHECK (file_size_bytes IS NULL OR file_size_bytes >= 0),
    is_resized INTEGER NOT NULL DEFAULT 0 CHECK (is_resized IN (0, 1)),
    original_image_id TEXT,
    analysis_version TEXT,
    local_path TEXT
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

CREATE TABLE IF NOT EXISTS line_webhook_events (
    event_id TEXT PRIMARY KEY,
    delivery_id TEXT NOT NULL UNIQUE,
    line_event_id TEXT,
    destination TEXT,
    event_type TEXT,
    source_type TEXT,
    received_at TEXT NOT NULL,
    body_json TEXT NOT NULL,
    headers_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'processed', 'failed', 'ignored')),
    processed_at TEXT,
    processed_by TEXT,
    process_note TEXT
);

CREATE TABLE IF NOT EXISTS agent_command_queue (
    command_id TEXT PRIMARY KEY,
    source_event_id TEXT NOT NULL UNIQUE,
    source_channel TEXT NOT NULL
        CHECK (source_channel IN ('line')),
    source_user_id TEXT,
    source_group_id TEXT,
    source_room_id TEXT,
    plant_id TEXT NOT NULL DEFAULT 'default',
    command_type TEXT NOT NULL
        CHECK (
            command_type IN (
                'status_query',
                'decision_rationale_query',
                'task_query',
                'completion_report',
                'memo',
                'action_request',
                'confirmation_response',
                'unknown'
            )
        ),
    command_text TEXT NOT NULL,
    normalized_text TEXT NOT NULL,
    priority INTEGER NOT NULL DEFAULT 50 CHECK (priority BETWEEN 0 AND 100),
    requires_confirmation INTEGER NOT NULL DEFAULT 0 CHECK (requires_confirmation IN (0, 1)),
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'acked', 'completed', 'ignored', 'failed')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    acked_at TEXT,
    completed_at TEXT,
    processed_by TEXT,
    process_note TEXT,
    FOREIGN KEY(source_event_id) REFERENCES line_webhook_events(event_id)
);

CREATE TABLE IF NOT EXISTS line_report_history (
    report_id TEXT PRIMARY KEY,
    report_key TEXT UNIQUE,
    plant_id TEXT NOT NULL,
    recipient_id TEXT NOT NULL,
    report_type TEXT NOT NULL,
    message_text TEXT NOT NULL,
    created_at TEXT NOT NULL,
    sent_at TEXT,
    status TEXT NOT NULL
        CHECK (status IN ('pending', 'sent', 'skipped', 'failed')),
    response_json TEXT
);

CREATE TABLE IF NOT EXISTS ai_decisions (
    decision_id TEXT PRIMARY KEY,
    plant_id TEXT NOT NULL,
    decision_type TEXT NOT NULL
        CHECK (decision_type IN ('water', 'wait', 'check', 'alert')),
    status TEXT NOT NULL DEFAULT 'proposed'
        CHECK (status IN ('proposed', 'approved', 'rejected', 'expired', 'executing', 'executed', 'skipped', 'failed')),
    confidence REAL CHECK (confidence IS NULL OR (confidence >= 0 AND confidence <= 1)),
    rationale_text TEXT,
    rationale_json TEXT,
    input_snapshot_json TEXT NOT NULL,
    recommended_duration_sec INTEGER CHECK (recommended_duration_sec IS NULL OR recommended_duration_sec >= 0),
    recommended_amount_ml REAL CHECK (recommended_amount_ml IS NULL OR recommended_amount_ml >= 0),
    earliest_execute_at TEXT,
    expires_at TEXT,
    model_name TEXT,
    prompt_version TEXT,
    requested_by TEXT NOT NULL DEFAULT 'ai'
        CHECK (requested_by IN ('ai', 'human', 'system')),
    correlation_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS human_confirmations (
    confirmation_id TEXT PRIMARY KEY,
    decision_id TEXT NOT NULL,
    plant_id TEXT NOT NULL,
    channel TEXT NOT NULL
        CHECK (channel IN ('line')),
    recipient_id TEXT NOT NULL,
    message_type TEXT NOT NULL
        CHECK (message_type IN ('confirm_watering', 'daily_report', 'alert')),
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'approved', 'rejected', 'timeout', 'cancelled')),
    request_payload_json TEXT NOT NULL,
    response_payload_json TEXT,
    idempotency_key TEXT NOT NULL UNIQUE,
    sent_at TEXT NOT NULL,
    responded_at TEXT,
    expires_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(decision_id) REFERENCES ai_decisions(decision_id)
);

CREATE TABLE IF NOT EXISTS grow_logs (
    grow_log_id TEXT PRIMARY KEY,
    plant_id TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    log_kind TEXT NOT NULL
        CHECK (log_kind IN ('observation', 'decision', 'confirmation', 'watering', 'report', 'system')),
    actor_type TEXT NOT NULL
        CHECK (actor_type IN ('ai', 'human', 'system')),
    actor_id TEXT,
    decision_id TEXT,
    confirmation_id TEXT,
    watering_event_id TEXT,
    summary TEXT NOT NULL,
    detail_json TEXT,
    correlation_id TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY(decision_id) REFERENCES ai_decisions(decision_id),
    FOREIGN KEY(confirmation_id) REFERENCES human_confirmations(confirmation_id)
);

CREATE TABLE IF NOT EXISTS airtable_sync_state (
    source_table TEXT NOT NULL,
    source_id TEXT NOT NULL,
    airtable_table TEXT NOT NULL,
    airtable_record_id TEXT NOT NULL,
    source_updated_at TEXT,
    synced_at TEXT NOT NULL,
    last_payload_json TEXT,
    PRIMARY KEY (source_table, source_id, airtable_table)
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
CREATE UNIQUE INDEX IF NOT EXISTS idx_line_webhook_line_event_id ON line_webhook_events(line_event_id);
CREATE INDEX IF NOT EXISTS idx_line_webhook_status_time ON line_webhook_events(status, received_at);
CREATE INDEX IF NOT EXISTS idx_agent_command_queue_status_time
ON agent_command_queue(status, created_at);
CREATE INDEX IF NOT EXISTS idx_agent_command_queue_type_time
ON agent_command_queue(command_type, created_at);
CREATE INDEX IF NOT EXISTS idx_line_report_status_time
ON line_report_history(status, created_at);
CREATE INDEX IF NOT EXISTS idx_line_report_plant_time
ON line_report_history(plant_id, created_at);
CREATE INDEX IF NOT EXISTS idx_ai_decisions_plant_time
ON ai_decisions(plant_id, created_at);
CREATE INDEX IF NOT EXISTS idx_ai_decisions_status_time
ON ai_decisions(status, created_at);
CREATE INDEX IF NOT EXISTS idx_human_confirmations_decision
ON human_confirmations(decision_id);
CREATE INDEX IF NOT EXISTS idx_human_confirmations_status_time
ON human_confirmations(status, sent_at);
CREATE INDEX IF NOT EXISTS idx_grow_logs_plant_time
ON grow_logs(plant_id, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_grow_logs_kind_time
ON grow_logs(log_kind, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_airtable_sync_state_table_time
ON airtable_sync_state(airtable_table, synced_at);
