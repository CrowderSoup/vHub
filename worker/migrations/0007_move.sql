-- S11 data move and nightly backup state. The app refuses to serve normal requests
-- while a move is loading or failed, and the load routes refuse once the app is open.
CREATE TABLE vhub_move_state (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  status TEXT NOT NULL DEFAULT 'loading',
  run TEXT NOT NULL DEFAULT '',
  manifest_hash TEXT NOT NULL DEFAULT '',
  tables_json TEXT NOT NULL DEFAULT '[]',
  detail TEXT NOT NULL DEFAULT '',
  updated_at TEXT NOT NULL
);

CREATE TABLE vhub_load_steps (
  run TEXT NOT NULL,
  table_name TEXT NOT NULL,
  cursor INTEGER NOT NULL,
  digest TEXT NOT NULL,
  rows_count INTEGER NOT NULL,
  applied_at TEXT NOT NULL,
  PRIMARY KEY (run, table_name, cursor)
);

CREATE TABLE vhub_move_expected (
  table_name TEXT NOT NULL,
  pk_text TEXT NOT NULL,
  hash TEXT NOT NULL,
  PRIMARY KEY (table_name, pk_text)
);

CREATE TABLE vhub_move_account_map (
  account_id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL CHECK (kind IN ('linked', 'unlinked')),
  issuer TEXT NOT NULL DEFAULT '',
  sub TEXT NOT NULL DEFAULT '',
  updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX vhub_move_account_map_sub
  ON vhub_move_account_map(issuer, sub) WHERE kind = 'linked';
CREATE UNIQUE INDEX vhub_move_account_map_account_issuer
  ON vhub_move_account_map(issuer, account_id) WHERE kind = 'linked';

CREATE TABLE vhub_move_tables (
  run TEXT NOT NULL,
  name TEXT NOT NULL,
  PRIMARY KEY (run, name)
);

CREATE TABLE vhub_move_verified (
  run TEXT NOT NULL,
  table_name TEXT NOT NULL,
  rows_count INTEGER NOT NULL,
  verified_at TEXT NOT NULL,
  PRIMARY KEY (run, table_name)
);
