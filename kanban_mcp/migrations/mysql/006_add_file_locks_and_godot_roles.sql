-- Migration 006: Add Godot scene/resource file locks table (MySQL)

CREATE TABLE IF NOT EXISTS file_locks (
    id INT AUTO_INCREMENT PRIMARY KEY,
    project_id VARCHAR(64) NOT NULL,
    file_path VARCHAR(512) NOT NULL,
    item_id INT DEFAULT NULL,
    role_id VARCHAR(128) NOT NULL,
    locked_at VARCHAR(64) NOT NULL,
    expires_at VARCHAR(64) NOT NULL,
    expires_at_ts DOUBLE NOT NULL,
    UNIQUE KEY uq_project_file_lock (project_id, file_path),
    INDEX idx_file_locks_project (project_id),
    INDEX idx_file_locks_item (item_id),
    INDEX idx_file_locks_expires (expires_at_ts),
    CONSTRAINT fk_file_locks_project FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE,
    CONSTRAINT fk_file_locks_item FOREIGN KEY (item_id) REFERENCES items(id) ON DELETE CASCADE
);
