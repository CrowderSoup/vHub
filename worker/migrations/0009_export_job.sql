-- At most one row (none until the first export: a restore wants every table empty), for the nightly export: whether the operator asked for one now, whether one is running (so that two never run
-- together, also not the timer's and an asked one), and how the last one ended.
CREATE TABLE vhub_export_job (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  asked INTEGER NOT NULL DEFAULT 0,
  started_ms INTEGER NOT NULL DEFAULT 0,
  state TEXT NOT NULL DEFAULT 'none' CHECK (state IN ('none', 'running', 'done', 'failed')),
  error TEXT NOT NULL DEFAULT ''
);
