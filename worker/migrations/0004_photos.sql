-- S8 photos: slideshow config and photo metadata rows. Bytes live in vUpload/R2, never D1.
CREATE TABLE photos_slideshowconfig (
  household_id INTEGER PRIMARY KEY REFERENCES households_household(id) ON DELETE CASCADE,
  idle_after_seconds INTEGER NOT NULL DEFAULT 300 CHECK (idle_after_seconds >= 0),
  photo_interval_seconds INTEGER NOT NULL DEFAULT 15 CHECK (photo_interval_seconds >= 0),
  night_start TEXT NOT NULL DEFAULT '21:00:00',
  night_end TEXT NOT NULL DEFAULT '06:00:00'
);

CREATE TABLE photos_slideshowphoto (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  household_id INTEGER NOT NULL REFERENCES households_household(id) ON DELETE CASCADE,
  uploaded_by_id INTEGER REFERENCES users_user(id) ON DELETE SET NULL,
  file_id TEXT NOT NULL UNIQUE,
  width INTEGER NOT NULL CHECK (width >= 0),
  height INTEGER NOT NULL CHECK (height >= 0),
  size INTEGER NOT NULL CHECK (size >= 0),
  is_hidden INTEGER NOT NULL DEFAULT 0 CHECK (is_hidden IN (0,1)),
  created_at TEXT NOT NULL
);
CREATE INDEX photos_slideshowphoto_household_idx ON photos_slideshowphoto(household_id);
CREATE INDEX photos_slideshowphoto_uploaded_by_idx ON photos_slideshowphoto(uploaded_by_id);
CREATE INDEX photos_slideshowphoto_created_idx ON photos_slideshowphoto(household_id, created_at DESC, id DESC);
