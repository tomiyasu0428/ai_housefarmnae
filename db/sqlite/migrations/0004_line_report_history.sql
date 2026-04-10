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

CREATE INDEX IF NOT EXISTS idx_line_report_status_time
ON line_report_history(status, created_at);

CREATE INDEX IF NOT EXISTS idx_line_report_plant_time
ON line_report_history(plant_id, created_at);
