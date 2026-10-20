# Design notes

## Face encodings and SQLite

The app stores a face encoding rather than retaining a registration photo. `face_recognition.face_encodings()` produces numeric measurements for a detected face. The project uses Python `pickle` to serialize that value into bytes for SQLite's BLOB column, and loads the bytes again when comparing a camera frame with registered people.

Face encodings are biometric data and still need careful handling. Keep the database file private and back it up only where access is controlled. Do not load a database file from an untrusted source: pickle data is executable during deserialization.

## Camera flow

`/video_feed/attendance` and `/video_feed/register` each create a `VideoCamera` with a frame-processing callback. `VideoCamera.frames()` reads camera frames, passes each frame to that callback, encodes it as JPEG, and releases the camera when the stream ends. Attendance matching and registration matching are separate callbacks rather than process-wide camera mode flags.

Registration accepts exactly one detected face per frame and rejects a face already in the database. Attendance compares a detected face against registered encodings and writes one check-in per person per date. The app creates a unique index for that pair on first attendance use, retaining the earliest record if old duplicate rows exist.

## Routes and access

`/` is the public landing page. Registered people can use `/attendance` and its camera stream without signing in; unknown faces are not recorded, and the page directs unregistered people to contact the administrator. `/admin` and the people, attendance-history, edit, delete, and export routes require an admin session. The admin password comes from the `ADMIN_PASSWORD` environment variable; the session signing key comes from `FLASK_SECRET_KEY`. Registration requires an explicit consent checkbox, and removal deletes the person's attendance history along with their profile.
