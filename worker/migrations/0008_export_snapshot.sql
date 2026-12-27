-- S11 nightly export snapshot: one D1 INSERT ... SELECT copies every table and sqlite_sequence
-- into this table so pieces are paged by keyset (no OFFSET) from one consistent snapshot.
CREATE TABLE vhub_export_snapshot_rows (
  run TEXT NOT NULL,
  tbl TEXT NOT NULL,
  ord INTEGER NOT NULL,
  row_json TEXT NOT NULL,
  PRIMARY KEY (run, tbl, ord)
);
