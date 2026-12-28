-- Al-Muriyat Equestrian Stable — Cloudflare D1 Schema (Reference Blueprint)
-- Zero-billing preparation only; NOT activated in production.
-- Mirrors the existing SQLite schema for safe future migration.

CREATE TABLE IF NOT EXISTS accounts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  full_name TEXT NOT NULL,
  phone TEXT NOT NULL UNIQUE,
  username TEXT UNIQUE,
  pin_hash TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('OWNER_ADMIN', 'MEMBER')),
  status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'suspended')),
  credits INTEGER NOT NULL DEFAULT 0,
  notes TEXT NOT NULL DEFAULT '',
  failed_login_attempts INTEGER NOT NULL DEFAULT 0,
  locked_until TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS session_rules (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  code TEXT NOT NULL UNIQUE,
  label_ar TEXT NOT NULL,
  start_time TEXT NOT NULL,
  end_time TEXT NOT NULL,
  duration_minutes INTEGER NOT NULL DEFAULT 60,
  capacity INTEGER NOT NULL DEFAULT 3,
  is_active INTEGER NOT NULL DEFAULT 1,
  sort_order INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS schedule_config (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  working_weekdays TEXT NOT NULL DEFAULT '5,6,0,1,2,3',
  booking_horizon_days INTEGER NOT NULL DEFAULT 60,
  timezone TEXT NOT NULL DEFAULT 'Asia/Muscat'
);

CREATE TABLE IF NOT EXISTS bookings (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  member_id INTEGER NOT NULL REFERENCES accounts(id),
  session_rule_id INTEGER NOT NULL REFERENCES session_rules(id),
  session_date TEXT NOT NULL,
  start_at_utc TEXT NOT NULL,
  end_at_utc TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'active',
  credit_refunded INTEGER NOT NULL DEFAULT 0,
  cancellation_reason TEXT NOT NULL DEFAULT '',
  cancelled_by_id INTEGER REFERENCES accounts(id),
  cancelled_at TEXT,
  created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_bookings_date_rule_status ON bookings(session_date, session_rule_id, status);
CREATE INDEX IF NOT EXISTS idx_bookings_member_date_status ON bookings(member_id, session_date, status);

CREATE TABLE IF NOT EXISTS credit_transactions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  member_id INTEGER NOT NULL REFERENCES accounts(id),
  tx_type TEXT NOT NULL,
  amount INTEGER NOT NULL,
  balance_after INTEGER NOT NULL,
  booking_id INTEGER REFERENCES bookings(id),
  actor_id INTEGER REFERENCES accounts(id),
  note TEXT NOT NULL DEFAULT '',
  audit_ref TEXT NOT NULL UNIQUE,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS closed_dates (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  date_str TEXT NOT NULL UNIQUE,
  reason TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS open_date_overrides (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  date_str TEXT NOT NULL UNIQUE,
  reason TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS closed_sessions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  date_str TEXT NOT NULL,
  session_rule_id INTEGER NOT NULL REFERENCES session_rules(id),
  reason TEXT NOT NULL DEFAULT '',
  UNIQUE(date_str, session_rule_id)
);

CREATE TABLE IF NOT EXISTS site_settings (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL DEFAULT '',
  label_ar TEXT NOT NULL DEFAULT '',
  group_name TEXT NOT NULL DEFAULT 'general'
);

CREATE TABLE IF NOT EXISTS audit_logs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  actor_id INTEGER REFERENCES accounts(id),
  actor_label TEXT NOT NULL DEFAULT '',
  action TEXT NOT NULL,
  target_type TEXT NOT NULL DEFAULT '',
  target_id TEXT NOT NULL DEFAULT '',
  context_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notification_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  event_type TEXT NOT NULL,
  recipient_phone TEXT NOT NULL DEFAULT '',
  template_name TEXT NOT NULL DEFAULT '',
  payload_json TEXT NOT NULL DEFAULT '{}',
  status TEXT NOT NULL DEFAULT 'disabled',
  created_at TEXT NOT NULL
);
