-- Migration 002: Add Godot scene/resource file locks table (SQLite)

CREATE TABLE IF NOT EXISTS file_locks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL,
    file_path TEXT NOT NULL,
    item_id INTEGER DEFAULT NULL,
    role_id TEXT NOT NULL,
    locked_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    expires_at_ts REAL NOT NULL,
    UNIQUE (project_id, file_path),
    FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE,
    FOREIGN KEY (item_id) REFERENCES items(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_file_locks_project ON file_locks(project_id);
CREATE INDEX IF NOT EXISTS idx_file_locks_item ON file_locks(item_id);
CREATE INDEX IF NOT EXISTS idx_file_locks_expires ON file_locks(expires_at_ts);
