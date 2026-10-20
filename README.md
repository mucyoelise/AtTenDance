# AtTenDance

AtTenDance is a Flask attendance app that uses a local webcam and face recognition to record check-ins. It stores face encodings in SQLite rather than camera images.

## Run locally

Use Python 3 with Flask, Flask-Session, CS50, OpenCV, `face_recognition`, and its `dlib` dependency installed. The computer running Flask must have an available camera.

Set an administrator password and a stable, random Flask session secret before starting the app. For example, in a Bash shell:

```bash
export ADMIN_PASSWORD='choose-a-long-unique-password'
export FLASK_SECRET_KEY="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
flask --app app run
```

Open <http://127.0.0.1:5000/>. The public landing page lets registered people open the attendance camera without logging in. Use **Administrator login** to manage people or view and export attendance records. If `ADMIN_PASSWORD` is not set, admin login explains the missing setup.

## Features

- Public visitors can mark attendance for already registered people. Administrator login protects attendance history, contact details, registration, editing, deletion, and CSV export.
- Attendance can be filtered by day and exported as CSV.
- A person can be edited, or removed together with their attendance history.
- Registration requires explicit consent and a single face in view.
- A unique database index prevents multiple attendance records for one person on one day. On its first creation, duplicate records already in the database are reduced to the earliest record for each person/day.

Face encodings are sensitive biometric data. Register people only with their informed consent, restrict access to the machine and database file, and remove a person's profile when they withdraw consent. This local app does not encrypt its SQLite database or provide a multi-user camera service.
