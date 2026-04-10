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

CREATE INDEX IF NOT EXISTS idx_airtable_sync_state_table_time
ON airtable_sync_state(airtable_table, synced_at);
