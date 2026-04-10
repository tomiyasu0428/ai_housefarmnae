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

CREATE INDEX IF NOT EXISTS idx_ai_decisions_plant_time
ON ai_decisions(plant_id, created_at);

CREATE INDEX IF NOT EXISTS idx_ai_decisions_status_time
ON ai_decisions(status, created_at);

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

CREATE INDEX IF NOT EXISTS idx_human_confirmations_decision
ON human_confirmations(decision_id);

CREATE INDEX IF NOT EXISTS idx_human_confirmations_status_time
ON human_confirmations(status, sent_at);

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

CREATE INDEX IF NOT EXISTS idx_grow_logs_plant_time
ON grow_logs(plant_id, timestamp DESC);

CREATE INDEX IF NOT EXISTS idx_grow_logs_kind_time
ON grow_logs(log_kind, timestamp DESC);
