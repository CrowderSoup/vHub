-- S2 source read cache, stale refreshes and dev fixture write state.
CREATE TABLE src_cache_entries (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL DEFAULT '',
  present INTEGER NOT NULL DEFAULT 0 CHECK (present IN (0,1)),
  fresh_until INTEGER NOT NULL DEFAULT 0,
  keep_until INTEGER NOT NULL DEFAULT 0,
  failed_until INTEGER NOT NULL DEFAULT 0,
  refresh_until INTEGER NOT NULL DEFAULT 0,
  refresh_token TEXT NOT NULL DEFAULT '',
  expires_at INTEGER NOT NULL DEFAULT 0,
  updated_at INTEGER NOT NULL
);
CREATE INDEX src_cache_entries_expires_idx ON src_cache_entries(expires_at);

CREATE TABLE src_cache_generations (
  household_id INTEGER PRIMARY KEY,
  generation INTEGER NOT NULL DEFAULT 0 CHECK (generation >= 0)
);

CREATE TABLE src_fixture_task_overrides (
  household_id INTEGER NOT NULL,
  task_id INTEGER NOT NULL,
  status TEXT NOT NULL,
  completed_today INTEGER NOT NULL DEFAULT 0 CHECK (completed_today IN (0,1)),
  PRIMARY KEY (household_id, task_id)
);

CREATE TABLE src_fixture_item_checked (
  household_id INTEGER NOT NULL,
  list_id TEXT NOT NULL,
  item_id TEXT NOT NULL,
  checked INTEGER NOT NULL CHECK (checked IN (0,1)),
  PRIMARY KEY (household_id, list_id, item_id)
);

CREATE TABLE src_fixture_added_items (
  household_id INTEGER NOT NULL,
  list_id TEXT NOT NULL,
  item_id TEXT NOT NULL,
  text TEXT NOT NULL,
  sort_order INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (household_id, list_id, item_id)
);
