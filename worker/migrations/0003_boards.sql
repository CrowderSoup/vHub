-- S7 board: one board per household (fixes the creation race), strokes with a revision, and
-- triggers that make each single-statement mutation bump the board revision atomically in
-- place of Django's select_for_update lock.
CREATE TABLE boards_board (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  household_id INTEGER NOT NULL REFERENCES households_household(id) ON DELETE CASCADE,
  title TEXT NOT NULL DEFAULT 'Board',
  revision INTEGER NOT NULL DEFAULT 0 CHECK (revision >= 0),
  updated_at TEXT NOT NULL,
  sort_order INTEGER NOT NULL DEFAULT 0 CHECK (sort_order >= 0)
);
CREATE UNIQUE INDEX boards_board_household_unique ON boards_board(household_id);

CREATE TABLE boards_stroke (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  board_id INTEGER NOT NULL REFERENCES boards_board(id) ON DELETE CASCADE,
  client_id TEXT NOT NULL,
  points TEXT NOT NULL CHECK (json_valid(points)),
  color TEXT NOT NULL DEFAULT 'ink' CHECK (color IN ('ink','teal','success','marigold','copper','danger')),
  width TEXT NOT NULL DEFAULT 'pen' CHECK (width IN ('pen','marker')),
  rev INTEGER NOT NULL CHECK (rev >= 0),
  deleted_rev INTEGER CHECK (deleted_rev IS NULL OR deleted_rev >= 0),
  deleted_at TEXT,
  clear_batch TEXT,
  created_at TEXT NOT NULL,
  member_id INTEGER REFERENCES households_householdmember(id) ON DELETE SET NULL,
  device_id INTEGER REFERENCES devices_hubdevice(id) ON DELETE SET NULL,
  UNIQUE (board_id, client_id)
);
CREATE INDEX stroke_board_rev ON boards_stroke(board_id, rev);
CREATE INDEX stroke_board_deleted_rev ON boards_stroke(board_id, deleted_rev);
CREATE INDEX boards_stroke_member_idx ON boards_stroke(member_id);
CREATE INDEX boards_stroke_device_idx ON boards_stroke(device_id);

CREATE TRIGGER boards_stroke_after_insert AFTER INSERT ON boards_stroke
BEGIN
  UPDATE boards_board
     SET revision = NEW.rev, updated_at = NEW.created_at
   WHERE id = NEW.board_id AND revision < NEW.rev;
END;

CREATE TRIGGER boards_stroke_after_soft_delete AFTER UPDATE OF deleted_rev ON boards_stroke
WHEN NEW.deleted_rev IS NOT NULL AND (OLD.deleted_rev IS NULL OR NEW.deleted_rev != OLD.deleted_rev)
BEGIN
  UPDATE boards_board
     SET revision = NEW.deleted_rev, updated_at = COALESCE(NEW.deleted_at, NEW.created_at)
   WHERE id = NEW.board_id AND revision < NEW.deleted_rev;
END;

CREATE TRIGGER boards_stroke_after_restore AFTER UPDATE OF deleted_rev ON boards_stroke
WHEN NEW.deleted_rev IS NULL AND OLD.deleted_rev IS NOT NULL
BEGIN
  UPDATE boards_board
     SET revision = NEW.rev, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')
   WHERE id = NEW.board_id AND revision < NEW.rev;
END;
