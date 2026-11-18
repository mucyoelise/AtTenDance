# AtTenDance

AtTenDance is a Flask attendance app that uses a local webcam and face recognition to record check-ins. It stores face encodings in SQLite rather than camera images.

## Run locally

Use Python 3.14. Dependencies are pinned in `requirements.txt` (`requirements-dev.txt` adds the test tools). `dlib` builds from source on most systems and needs CMake and a C++ compiler. The computer running Flask must have an available camera for registration and attendance recognition. The app opens that computer's webcam directly, not the browser's camera.

### One-time configuration

From the project folder, activate the virtual environment and install the dependencies:

```bash
source .venv/bin/activate
python -m pip install -r requirements.txt
```

Create a `.env` file in the project folder, or use the existing local file. Set your administrator password and a stable, random session secret:

```dotenv
ADMIN_PASSWORD=replace-with-a-long-unique-password
FLASK_SECRET_KEY=replace-with-a-generated-secret
```

Generate the secret once and paste the output as the `FLASK_SECRET_KEY` value:

```bash
python -c 'import secrets; print(secrets.token_hex(32))'
```

Set `SESSION_COOKIE_SECURE=1` as well if the app is served over HTTPS. Keep `.env` private. It is excluded from Git by `.gitignore`, so a new checkout needs its own configuration. Flask loads it automatically when started through the Flask CLI with `python-dotenv` installed. Restart Flask after changing these values.

### Database

The app creates `attendance.db` automatically on first use. To create it ahead of time, or to upgrade a database from an older version of the app, run:

```bash
python -m flask --app app init-db
```

Upgrading copies the old file to `attendance.db.bak-<timestamp>` first. The upgrade keeps every person and check-in; if any record cannot be converted, nothing is changed. Phone numbers stored by older versions may already have lost a leading zero, so check the Known People list and edit any that look short.

### Start the app

Each time you open a new terminal, run these commands from the project folder:

```bash
source .venv/bin/activate
python -m flask --app app run
```

You do not need to export the password or session secret each time. Open <http://127.0.0.1:5000/>. The public landing page lets registered people open the attendance camera without logging in. Use **Administrator login**, or open <http://127.0.0.1:5000/login>, and enter the password saved in `.env`; no username is required. If `ADMIN_PASSWORD` is not set, admin login explains the missing setup. Stop the server with `Ctrl+C`.

If the camera cannot be opened, check that it is connected, accessible to the computer running Flask, and available for use. You can still explore the interface without a working camera.

## Tests

```bash
python -m pip install -r requirements-dev.txt
python -m pytest
```

The tests use a temporary database and do not need a camera.

## Features

- Public visitors can mark attendance for already registered people. Administrator login protects attendance history, contact details, registration, editing, deletion, and CSV export.
- Attendance can be filtered by day. The attendance list shows each attendee's last name, first name, phone number, and check-in time.
- CSV exports include first name, last name, phone number, date, and time for the selected day.
- Phone numbers come from the person's current profile, so editing a contact updates what is shown in attendance records and future exports.
- A person can be edited, or removed together with their attendance history.
- Registration requires explicit consent and a single face in view. The camera captures 3 to 5 face samples from slightly different angles, guided by prompts under the preview, and rejects samples that are too small, dark, bright or blurry. A face that is already registered cannot be registered again.
- The attendance kiosk confirms a check-in automatically once the same person is recognized in 3 consecutive analyzed frames, then shows "Welcome, Elise M.! You are checked in at 08:15 AM." Faces that are only a near match are asked to hold still instead of being recorded.
- A unique database constraint prevents multiple attendance records for one person on one day.
- Forms are protected against cross-site request forgery, and admin login is locked for 15 minutes after 5 failed attempts from the same address.

Face encodings are sensitive biometric data. Register people only with their informed consent, restrict access to the machine and database file, and remove a person's profile when they withdraw consent. This local app does not encrypt its SQLite database or provide a multi-user camera service.
