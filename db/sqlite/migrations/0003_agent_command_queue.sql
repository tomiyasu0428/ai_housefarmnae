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

CREATE INDEX IF NOT EXISTS idx_agent_command_queue_status_time
ON agent_command_queue(status, created_at);

CREATE INDEX IF NOT EXISTS idx_agent_command_queue_type_time
ON agent_command_queue(command_type, created_at);
