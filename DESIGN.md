# Design notes

## Face encodings and SQLite

The app stores a face encoding rather than retaining a registration photo. `face_recognition.face_encodings()` produces 128 numeric measurements for a detected face. `database.encode_face()` stores them in the `people.face_encoding` BLOB as 1024 bytes of raw little-endian float64 values, and `database.decode_face()` reads them back with `numpy.frombuffer`. Unlike the pickle format used by earlier versions, loading this data cannot execute code.

Face encodings are biometric data and still need careful handling. Keep the database file private and back it up only where access is controlled.

## Schema and migrations

`schema.sql` defines the tables, and `PRAGMA user_version` records the schema version. `database.init_db()` creates a new database or upgrades an older one; it runs automatically the first time the app uses the database, and `flask --app app init-db` runs it on demand. An upgrade copies the file to `attendance.db.bak-<timestamp>`, then rebuilds the tables in one transaction, so a record that cannot be converted leaves the database unchanged.

The version 1 upgrade converts pickled encodings to raw floats (through an unpickler that only accepts numpy array reconstruction), stores phone numbers as text, converts check-in times from `04:13 PM` to `16:13:00`, keeps the earliest check-in per person and day, and adds `ON DELETE CASCADE` from `attendance` to `people`. Times are stored in 24-hour form so `ORDER BY time` is chronological; the `clock_time` template filter and the CSV export show them as `04:13 PM`.

## Camera flow

`/video_feed/attendance` and `/video_feed/register` each create a `VideoCamera` with a frame-processing callback. `VideoCamera.frames()` reads camera frames, passes each frame to that callback, encodes it as JPEG, and releases the camera when the stream ends. Attendance matching and registration matching are separate callbacks rather than process-wide camera mode flags.

Registration accepts exactly one detected face per frame and rejects a face already in the database. Attendance compares a detected face against every registered encoding and picks the closest one, accepting it when the distance is at most `MATCH_TOLERANCE` (0.45). It writes one check-in per person per date, enforced by a `UNIQUE (person_id, date)` constraint.

## Routes and access

`/` is the public landing page. Registered people can use `/attendance` and its camera stream without signing in; unknown faces are not recorded, and the page directs unregistered people to contact the administrator. `/admin` and the people, attendance-history, edit, delete, and export routes require an admin session. The admin password comes from the `ADMIN_PASSWORD` environment variable; the session signing key comes from `FLASK_SECRET_KEY`. Registration requires an explicit consent checkbox, and removal deletes the person's attendance history along with their profile.

## Local configuration

The local `.env` file holds `ADMIN_PASSWORD` and `FLASK_SECRET_KEY`. With `python-dotenv` installed, the Flask CLI loads these values before importing `app.py`. Activating `.venv` and running `python -m flask --app app run` therefore reuses the saved configuration across terminal sessions. Existing environment variables take precedence over `.env` values. The file is ignored by Git and must be configured separately for each checkout; do not commit credentials or copy them into documentation.

Admin login uses a single password without a username. After 5 failed attempts from one address within 15 minutes, further attempts are refused with HTTP 429 until the window passes; the count is kept in memory and resets when the app restarts. Every POST form includes a per-session CSRF token that `csrf_protect()` checks before the request is handled. The session cookie is `HttpOnly` and `SameSite=Lax`, and is marked `Secure` when `SESSION_COOKIE_SECURE` is set. If no admin password is configured, the login page returns a setup message with HTTP 503. If no session secret is supplied, the app generates a random one at startup; setting a stable secret avoids changing it on every restart. Sessions are stored on the filesystem through Flask-Session.

## Attendance records and contacts

The `/admin` page filters attendance by date, defaulting to today. Its query joins `attendance.person_id` to `people.id` and selects each attendee's first name, last name, current contact number, and check-in time. `templates/index.html` renders the phone number alongside the names and time, using a dash when no contact is available.

The protected `/attendance.csv` route uses the same date filter and includes the columns `First name`, `Last name`, `Phone number`, `Date`, and `Time`. Both views read `people.contact` directly; attendance rows do not store a historical copy of the phone number. Editing a person's contact therefore changes the number displayed for their previous check-ins and in subsequent exports. Adding phone numbers to these views requires no database schema change.
