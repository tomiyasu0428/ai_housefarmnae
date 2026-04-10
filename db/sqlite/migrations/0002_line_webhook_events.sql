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

CREATE UNIQUE INDEX IF NOT EXISTS idx_line_webhook_line_event_id
ON line_webhook_events(line_event_id);

CREATE INDEX IF NOT EXISTS idx_line_webhook_status_time
ON line_webhook_events(status, received_at);
