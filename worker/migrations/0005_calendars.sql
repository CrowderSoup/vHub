-- S3 calendar sources (URL is a secret; masked in pages/logs).
CREATE TABLE calendars_calendarsource (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  household_id INTEGER NOT NULL REFERENCES households_household(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  url TEXT NOT NULL,
  member_id INTEGER REFERENCES households_householdmember(id) ON DELETE SET NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX calendars_calendarsource_household_idx ON calendars_calendarsource(household_id);
CREATE INDEX calendars_calendarsource_member_idx ON calendars_calendarsource(member_id);
