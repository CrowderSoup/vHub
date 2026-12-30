-- S0 core schema for vHub on D1. Dates are ISO-8601 UTC text; booleans 0/1; JSON text.
CREATE TABLE users_user (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  password TEXT NOT NULL DEFAULT '',
  last_login TEXT,
  is_superuser INTEGER NOT NULL DEFAULT 0 CHECK (is_superuser IN (0,1)),
  username TEXT NOT NULL UNIQUE,
  first_name TEXT NOT NULL DEFAULT '',
  last_name TEXT NOT NULL DEFAULT '',
  email TEXT NOT NULL DEFAULT '',
  is_staff INTEGER NOT NULL DEFAULT 0 CHECK (is_staff IN (0,1)),
  is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0,1)),
  date_joined TEXT NOT NULL
);
CREATE INDEX users_user_username_idx ON users_user(username);

CREATE TABLE socialaccount_socialaccount (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  provider TEXT NOT NULL,
  uid TEXT NOT NULL,
  last_login TEXT NOT NULL,
  date_joined TEXT NOT NULL,
  extra_data TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(extra_data)),
  user_id INTEGER NOT NULL REFERENCES users_user(id) ON DELETE CASCADE,
  UNIQUE (provider, uid)
);
CREATE INDEX socialaccount_socialaccount_user_idx ON socialaccount_socialaccount(user_id);

CREATE TABLE account_emailaddress (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  email TEXT NOT NULL,
  verified INTEGER NOT NULL DEFAULT 0 CHECK (verified IN (0,1)),
  "primary" INTEGER NOT NULL DEFAULT 0 CHECK ("primary" IN (0,1)),
  user_id INTEGER NOT NULL REFERENCES users_user(id) ON DELETE CASCADE,
  UNIQUE (user_id, email)
);
CREATE UNIQUE INDEX unique_primary_email ON account_emailaddress(user_id, "primary") WHERE "primary" = 1;
CREATE INDEX account_emailaddress_email_idx ON account_emailaddress(email);

CREATE TABLE django_session (
  session_key TEXT PRIMARY KEY,
  session_data TEXT NOT NULL,
  expire_date TEXT NOT NULL
);
CREATE INDEX django_session_expire_date_idx ON django_session(expire_date);

CREATE TABLE households_household (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  slug TEXT NOT NULL UNIQUE,
  timezone TEXT NOT NULL DEFAULT 'America/Denver',
  vtodo_workspace_id INTEGER CHECK (vtodo_workspace_id IS NULL OR vtodo_workspace_id >= 0),
  vtodo_chore_project_ids TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(vtodo_chore_project_ids)),
  created_at TEXT NOT NULL,
  fahrenheit INTEGER NOT NULL DEFAULT 1 CHECK (fahrenheit IN (0,1)),
  latitude REAL,
  longitude REAL,
  place_name TEXT NOT NULL DEFAULT ''
);

CREATE TABLE households_householdmember (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  household_id INTEGER NOT NULL REFERENCES households_household(id) ON DELETE CASCADE,
  user_id INTEGER REFERENCES users_user(id) ON DELETE SET NULL,
  display_name TEXT NOT NULL,
  color TEXT NOT NULL DEFAULT '#0F766E',
  role TEXT NOT NULL DEFAULT 'member' CHECK (role IN ('admin','member','kid')),
  vtodo_assignee_id INTEGER CHECK (vtodo_assignee_id IS NULL OR vtodo_assignee_id >= 0),
  sort_order INTEGER NOT NULL DEFAULT 0 CHECK (sort_order >= 0)
);
CREATE UNIQUE INDEX one_membership_per_user ON households_householdmember(household_id, user_id) WHERE user_id IS NOT NULL;
CREATE INDEX households_householdmember_household_idx ON households_householdmember(household_id);
CREATE INDEX households_householdmember_user_idx ON households_householdmember(user_id);

CREATE TABLE households_householdlist (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  household_id INTEGER NOT NULL REFERENCES households_household(id) ON DELETE CASCADE,
  vjournal_list_id TEXT NOT NULL,
  title_override TEXT NOT NULL DEFAULT '',
  sort_order INTEGER NOT NULL DEFAULT 0 CHECK (sort_order >= 0),
  is_hidden INTEGER NOT NULL DEFAULT 0 CHECK (is_hidden IN (0,1)),
  UNIQUE (household_id, vjournal_list_id)
);
CREATE INDEX households_householdlist_household_idx ON households_householdlist(household_id);

CREATE TABLE households_householdinvite (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  household_id INTEGER NOT NULL REFERENCES households_household(id) ON DELETE CASCADE,
  member_id INTEGER REFERENCES households_householdmember(id) ON DELETE CASCADE,
  display_name TEXT NOT NULL,
  email TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'member' CHECK (role IN ('admin','member','kid')),
  token TEXT NOT NULL UNIQUE,
  invited_by_id INTEGER REFERENCES users_user(id) ON DELETE SET NULL,
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  emailed_at TEXT,
  accepted_at TEXT,
  accepted_by_id INTEGER REFERENCES users_user(id) ON DELETE SET NULL
);
CREATE INDEX households_householdinvite_household_idx ON households_householdinvite(household_id);
CREATE INDEX households_householdinvite_member_idx ON households_householdinvite(member_id);
CREATE INDEX households_householdinvite_email_idx ON households_householdinvite(email COLLATE NOCASE);
