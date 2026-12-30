-- S1 device pairing: paired screens, pairing requests, and per-user wrong-code limiter.
CREATE TABLE devices_hubdevice (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  household_id INTEGER NOT NULL REFERENCES households_household(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  token_hash TEXT NOT NULL UNIQUE,
  approved_by_id INTEGER REFERENCES users_user(id) ON DELETE SET NULL,
  approved_at TEXT NOT NULL,
  last_seen_at TEXT,
  revoked_at TEXT
);
CREATE INDEX devices_hubdevice_household_idx ON devices_hubdevice(household_id);
CREATE INDEX devices_hubdevice_approved_by_idx ON devices_hubdevice(approved_by_id);

CREATE TABLE devices_pairingrequest (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  device_code_hash TEXT NOT NULL UNIQUE,
  user_code TEXT NOT NULL UNIQUE,
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','denied','claimed')),
  -- Encrypted (AES-256-GCM with SIGNING_KEY) raw device token between approve and claim;
  -- never the raw token itself at rest.
  pending_token TEXT NOT NULL DEFAULT '',
  device_id INTEGER REFERENCES devices_hubdevice(id) ON DELETE CASCADE,
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL
);
CREATE INDEX devices_pairingrequest_device_idx ON devices_pairingrequest(device_id);
CREATE INDEX devices_pairingrequest_expires_idx ON devices_pairingrequest(expires_at);

CREATE TABLE pair_failures (
  user_id INTEGER PRIMARY KEY REFERENCES users_user(id) ON DELETE CASCADE,
  failures INTEGER NOT NULL DEFAULT 0 CHECK (failures >= 0),
  expires_at TEXT NOT NULL
);
