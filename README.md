# AtTenDance

AtTenDance is a Flask attendance app that uses a local webcam and face recognition to record check-ins. It stores face encodings in SQLite rather than camera images.

## Run locally

Use Python 3 with Flask, Flask-Session, CS50, OpenCV, `face_recognition`, its `dlib` dependency, and `python-dotenv` installed. The computer running Flask must have an available camera for registration and attendance recognition. The app opens that computer's webcam directly, not the browser's camera.

### One-time configuration

From the project folder, activate the existing virtual environment and install the `.env` loader if needed:

```bash
source .venv/bin/activate
python -m pip install python-dotenv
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

Keep `.env` private. It is excluded from Git by `.gitignore`, so a new checkout needs its own configuration. Flask loads it automatically when started through the Flask CLI with `python-dotenv` installed. Restart Flask after changing these values.

### Start the app

Each time you open a new terminal, run these commands from the project folder:

```bash
source .venv/bin/activate
python -m flask --app app run
```

You do not need to export the password or session secret each time. Open <http://127.0.0.1:5000/>. The public landing page lets registered people open the attendance camera without logging in. Use **Administrator login**, or open <http://127.0.0.1:5000/login>, and enter the password saved in `.env`; no username is required. If `ADMIN_PASSWORD` is not set, admin login explains the missing setup. Stop the server with `Ctrl+C`.

If the camera cannot be opened, check that it is connected, accessible to the computer running Flask, and available for use. You can still explore the interface without a working camera.

## Features

- Public visitors can mark attendance for already registered people. Administrator login protects attendance history, contact details, registration, editing, deletion, and CSV export.
- Attendance can be filtered by day. The attendance list shows each attendee's last name, first name, phone number, and check-in time.
- CSV exports include first name, last name, phone number, date, and time for the selected day.
- Phone numbers come from the person's current profile, so editing a contact updates what is shown in attendance records and future exports.
- A person can be edited, or removed together with their attendance history.
- Registration requires explicit consent and a single face in view.
- A unique database index prevents multiple attendance records for one person on one day. On its first creation, duplicate records already in the database are reduced to the earliest record for each person/day.

Face encodings are sensitive biometric data. Register people only with their informed consent, restrict access to the machine and database file, and remove a person's profile when they withdraw consent. This local app does not encrypt its SQLite database or provide a multi-user camera service.
