-- AtTenDance schema, version 1 (tracked in PRAGMA user_version).
-- Apply with `flask --app app init-db`. The app also applies it on startup.

CREATE TABLE IF NOT EXISTS people (
    id INTEGER PRIMARY KEY,
    first_name TEXT NOT NULL,
    last_name TEXT NOT NULL,
    -- Stored as text so leading zeros (e.g. 078...) are preserved.
    contact TEXT,
    -- 128 little-endian float64 values (1024 bytes), never pickle.
    face_encoding BLOB NOT NULL
);

CREATE TABLE IF NOT EXISTS attendance (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    -- ISO date, YYYY-MM-DD.
    date TEXT NOT NULL,
    -- 24-hour ISO time, HH:MM:SS, so ORDER BY sorts chronologically.
    time TEXT NOT NULL,
    UNIQUE (person_id, date)
);
