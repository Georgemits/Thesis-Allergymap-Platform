// MongoDB initialization script — runs once, when the mongo_data volume is
// first created.
//
// The backend creates the same indexes itself on every start
// (backend/app/db_indexes.py), which is what keeps an existing volume and
// MongoDB Atlas up to date. This file only gives a brand-new volume its
// collections and indexes before the backend first connects. Keep the two in
// step.

db = db.getSiblingDB("allergymap");

// ── Collection: reports ───────────────────────────────────────────────────
db.createCollection("reports");

db.reports.createIndex({ location: "2dsphere" });
db.reports.createIndex({ timestamp: -1 });
db.reports.createIndex({ city: 1 });
db.reports.createIndex({ user_id: 1 });

// ── Collection: env_snapshots ─────────────────────────────────────────────
db.createCollection("env_snapshots");

db.env_snapshots.createIndex({ location: "2dsphere" });
db.env_snapshots.createIndex({ city: 1, timestamp: -1 });
db.env_snapshots.createIndex({ timestamp: -1 });

// ── Collection: users ─────────────────────────────────────────────────────
// One document per account (email + password hash). Partial rather than plain
// unique, so documents without an email (from the earlier anonymous-device
// model) can never block the index.
db.createCollection("users");

db.users.createIndex(
  { email: 1 },
  { unique: true, partialFilterExpression: { email: { $exists: true } } }
);

// ── Collection: allergy_profiles ──────────────────────────────────────────
// One allergy profile per account, kept out of the users document so it can
// be replaced or erased on its own.
db.createCollection("allergy_profiles");

db.allergy_profiles.createIndex(
  { user_id: 1 },
  { unique: true, partialFilterExpression: { user_id: { $exists: true } } }
);

// ── Collection: sessions ──────────────────────────────────────────────────
// Signed-in sessions; only a hash of each token is stored. The TTL index
// deletes a session once expires_at has passed.
db.createCollection("sessions");

db.sessions.createIndex({ token_hash: 1 }, { unique: true });
db.sessions.createIndex({ user_id: 1 });
db.sessions.createIndex({ expires_at: 1 }, { expireAfterSeconds: 0 });

// ── Collection: email_codes ───────────────────────────────────────────────
// Pending 6-digit codes (sign-up, password reset): one per address and
// purpose, removed when they expire.
db.createCollection("email_codes");

db.email_codes.createIndex({ email: 1, purpose: 1 }, { unique: true });
db.email_codes.createIndex({ expires_at: 1 }, { expireAfterSeconds: 0 });

// ── Collection: rate_limits ───────────────────────────────────────────────
// Attempt counters for sign-in and code sending (hashed keys).
db.createCollection("rate_limits");

db.rate_limits.createIndex({ expires_at: 1 }, { expireAfterSeconds: 0 });

// ── Collection: env_grids / env_grid_hourly / env_grid_daily ──────────────
// The Greece-wide grid behind the heatmap, written by the collector
// (data_collection/grid_store.py). env_grids holds the grid definition, keyed
// by its grid_id as _id. A frame is one document per (grid, variable, hour)
// or (grid, variable, Europe/Athens day) holding every cell's value as a
// compressed float32 array. Same keys and directions as the collector's own
// INDEXES, so the names MongoDB generates match on both sides.
db.createCollection("env_grids");
db.createCollection("env_grid_hourly");
db.createCollection("env_grid_daily");

db.env_grid_hourly.createIndex(
  { grid_id: 1, variable: 1, timestamp: -1 },
  { unique: true }
);
db.env_grid_hourly.createIndex({ timestamp: -1 });

db.env_grid_daily.createIndex(
  { grid_id: 1, variable: 1, date: -1 },
  { unique: true }
);
db.env_grid_daily.createIndex({ day_start: -1 });

// ── Collection: env_stations / env_station_obs ────────────────────────────
// The measuring stations drawn on the heatmap, written by the collector
// (data_collection/station_store.py). env_stations holds one document per
// station, keyed "<provider>:<provider_id>" as _id, with its GeoJSON point,
// the variables it measures and the grid cell containing it. env_station_obs
// holds one document per station and UTC hour with the hourly mean of each
// variable; the unique index is what makes a re-fetched hour overwrite the
// stored one instead of duplicating it. Same keys and directions as the
// backend's db_indexes.py and the collector's own INDEXES.
db.createCollection("env_stations");
db.createCollection("env_station_obs");

db.env_stations.createIndex({ location: "2dsphere" });
db.env_stations.createIndex({ provider: 1 });
db.env_stations.createIndex({ variables: 1 });

db.env_station_obs.createIndex(
  { station_id: 1, timestamp: -1 },
  { unique: true }
);
db.env_station_obs.createIndex({ timestamp: -1 });

print("AllergyMap DB initialized with indexes.");
