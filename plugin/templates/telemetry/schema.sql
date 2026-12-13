-- One row per envelope, keyed by project. id is the export cursor; AUTOINCREMENT never
-- reuses one, even after old rows are deleted. No IP, no identifier.
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project TEXT NOT NULL,
  envelope TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_by_project ON events (project, id);
