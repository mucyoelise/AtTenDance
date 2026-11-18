import csv
import hmac
import io
import os
import secrets
import threading
import time as clock
from datetime import date, datetime
from functools import wraps

import click
from flask import (Flask, Response, flash, jsonify, redirect, render_template,
                   request, session, url_for)
from flask_session import Session

import cv2
import privacy
from database import (decode_face, encode_face, encryption_enabled, get_db,
                      init_db, is_encrypted)
from liveness import challenge_factory
from myfunctions import VideoCamera, apology
from privacy import audit
from recognition import (ENROLL_MIN_SAMPLES, Enrollment, FaceGallery, KioskState,
                         SessionRegistry, display_name, make_attendance_processor,
                         make_registration_processor)


app = Flask(__name__)
app.config["TEMPLATES_AUTO_RELOAD"] = True
app.config["SECRET_KEY"] = os.environ.get("FLASK_SECRET_KEY") or secrets.token_hex(32)
app.config["SESSION_PERMANENT"] = False
app.config["SESSION_TYPE"] = "filesystem"
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
# Enable when serving over HTTPS; browsers drop Secure cookies on plain http.
app.config["SESSION_COOKIE_SECURE"] = os.environ.get("SESSION_COOKIE_SECURE", "").lower() in {"1", "true", "yes"}
Session(app)

# Registered encodings, cached in memory and reloaded after people change.
gallery = FaceGallery()
# How long after a check-in the kiosk's Done button still confirms it.
DONE_CONFIRMATION_SECONDS = 120


def record_attendance(person_id):
    """Store today's check-in once. Returns (stored HH:MM:SS, already_checked_in)."""
    db = get_db()
    now = datetime.now()
    today = now.date().isoformat()
    existing = db.execute("SELECT time FROM attendance WHERE person_id = ? AND date = ?", person_id, today)
    if existing:
        return existing[0]["time"], True
    # The UNIQUE(person_id, date) constraint keeps concurrent kiosks idempotent.
    db.execute("INSERT OR IGNORE INTO attendance (person_id, date, time) VALUES (?, ?, ?)",
               person_id, today, now.strftime("%H:%M:%S"))
    stored = db.execute("SELECT time FROM attendance WHERE person_id = ? AND date = ?", person_id, today)
    return stored[0]["time"], False


# Liveness: "off", "blink" (default) or "challenge" (blink plus a random head turn).
LIVENESS_MODE = os.environ.get("LIVENESS_MODE", "blink").strip().lower() or "blink"
LIVENESS_CHALLENGES = challenge_factory(LIVENESS_MODE)
# Set if the camera already mirrors its image, so "turn left" is checked the right way round.
LIVENESS_CAMERA_MIRRORED = os.environ.get("LIVENESS_CAMERA_MIRRORED", "").lower() in {"1", "true", "yes"}
privacy.retention_policy()  # fail at startup on an invalid retention setting


def liveness_failed(person_id):
    audit("liveness_failed", "kiosk", person_id=person_id, details={"mode": LIVENESS_MODE})


def new_kiosk():
    return KioskState(record_attendance, challenges=LIVENESS_CHALLENGES,
                      on_liveness_failed=liveness_failed, mirrored=LIVENESS_CAMERA_MIRRORED)


# Per-browser state, keyed by a random token kept in the Flask session.
kiosks = SessionRegistry(new_kiosk)
enrollments = SessionRegistry(Enrollment)


def session_token(key):
    token = session.get(key)
    if not token:
        token = secrets.token_urlsafe(24)
        session[key] = token
    return token

# Failed admin logins per client address, to slow down password guessing.
LOGIN_MAX_FAILURES = 5
LOGIN_WINDOW_SECONDS = 15 * 60
_login_failures = {}
_login_lock = threading.Lock()


def log_event(action, person_id=None, **details):
    """Audit an action taken in the current request."""
    audit(action, "admin" if session.get("admin") else "public", person_id=person_id,
          details=details or None, ip=request.remote_addr)


# ---------------------------------------------------------------- command line

@app.cli.command("init-db")
def init_db_command():
    """Create the database, or upgrade an older one (a backup is made first)."""
    backup = init_db()
    if backup:
        click.echo(f"Database upgraded. The previous file was backed up to {backup}")
    else:
        click.echo("Database is ready.")


@app.cli.command("purge-expired")
def purge_expired_command():
    """Delete attendance and audit records older than the retention policy."""
    counts = privacy.purge_expired()
    click.echo(f"Deleted {counts['attendance']} attendance and {counts['audit']} audit records.")


faces_cli = click.Group("faces", help="Manage encryption of stored face encodings.")
app.cli.add_command(faces_cli)


@faces_cli.command("generate-key")
def faces_generate_key():
    """Print a new FACE_ENCRYPTION_KEY value."""
    from cryptography.fernet import Fernet

    click.echo(Fernet.generate_key().decode())


def _rewrite_faces(encrypt):
    db = get_db()
    changed = 0
    for row in db.execute("SELECT id, encoding FROM face_encodings"):
        if is_encrypted(row["encoding"]) == encrypt:
            continue
        db.execute("UPDATE face_encodings SET encoding = ? WHERE id = ?",
                   encode_face(decode_face(row["encoding"]), encrypt=encrypt), row["id"])
        changed += 1
    gallery.invalidate()
    return changed


@faces_cli.command("encrypt")
def faces_encrypt():
    """Encrypt every stored face encoding with FACE_ENCRYPTION_KEY."""
    if not encryption_enabled():
        raise click.ClickException("Set FACE_ENCRYPTION_KEY first (see `faces generate-key`).")
    changed = _rewrite_faces(encrypt=True)
    audit("faces_encrypted", "cli", details={"rows": changed})
    click.echo(f"Encrypted {changed} face encodings.")


@faces_cli.command("decrypt")
def faces_decrypt():
    """Store every face encoding unencrypted (needs the current key)."""
    changed = _rewrite_faces(encrypt=False)
    audit("faces_decrypted", "cli", details={"rows": changed})
    click.echo(f"Decrypted {changed} face encodings. You can now remove FACE_ENCRYPTION_KEY.")


@faces_cli.command("status")
def faces_status():
    """Show how many face encodings are encrypted."""
    rows = get_db().execute("SELECT encoding FROM face_encodings")
    encrypted = sum(is_encrypted(r["encoding"]) for r in rows)
    click.echo(f"{encrypted} of {len(rows)} face encodings are encrypted. "
               f"FACE_ENCRYPTION_KEY is {'set' if encryption_enabled() else 'not set'}.")


# ---------------------------------------------------------------- retention

_last_purge = None
_purge_lock = threading.Lock()


@app.before_request
def purge_daily():
    """Apply the retention policy once per day per process."""
    global _last_purge
    today = date.today()
    if _last_purge == today:
        return
    with _purge_lock:
        if _last_purge == today:
            return
        _last_purge = today
    try:
        privacy.purge_expired(today)
    except Exception:
        app.logger.exception("Retention purge failed")


# ---------------------------------------------------------------- CSRF

def csrf_token():
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    return token


app.jinja_env.globals["csrf_token"] = csrf_token


@app.before_request
def csrf_protect():
    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        expected = session.get("_csrf_token")
        supplied = request.form.get("csrf_token", "")
        if not expected or not hmac.compare_digest(supplied, expected):
            return apology("This form has expired. Go back, reload the page, and try again.", 400)


@app.template_filter("clock_time")
def clock_time(value):
    """Show a stored HH:MM:SS time as e.g. 04:13 PM."""
    try:
        return datetime.strptime(value, "%H:%M:%S").strftime("%I:%M %p")
    except (TypeError, ValueError):
        return value


# ---------------------------------------------------------------- auth

def login_required(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if not session.get("admin"):
            return redirect(url_for("login", next=request.path))
        return fn(*args, **kwargs)
    return wrapped


def _recent_failures(client):
    cutoff = clock.monotonic() - LOGIN_WINDOW_SECONDS
    attempts = [t for t in _login_failures.get(client, []) if t > cutoff]
    if attempts:
        _login_failures[client] = attempts
    else:
        _login_failures.pop(client, None)
    return attempts


@app.route("/login", methods=["GET", "POST"])
def login():
    configured_password = os.environ.get("ADMIN_PASSWORD")
    if not configured_password:
        return render_template("login.html", setup_required=True), 503
    if request.method == "POST":
        client = request.remote_addr or "unknown"
        with _login_lock:
            if len(_recent_failures(client)) >= LOGIN_MAX_FAILURES:
                flash("Too many failed attempts. Wait 15 minutes and try again.", "danger")
                return render_template("login.html", setup_required=False), 429
        supplied = request.form.get("password", "")
        if hmac.compare_digest(supplied.encode(), configured_password.encode()):
            with _login_lock:
                _login_failures.pop(client, None)
            session.clear()
            session["admin"] = True
            log_event("login")
            destination = request.args.get("next", "")
            if not destination.startswith("/") or destination.startswith("//"):
                destination = url_for("admin_home")
            return redirect(destination)
        with _login_lock:
            failures = _login_failures.setdefault(client, [])
            failures.append(clock.monotonic())
            locked = len(failures) == LOGIN_MAX_FAILURES
        log_event("login_failed")
        if locked:
            log_event("login_locked", minutes=LOGIN_WINDOW_SECONDS // 60)
        flash("That password was not correct.", "danger")
    return render_template("login.html", setup_required=False)


@app.route("/logout", methods=["POST"])
def logout():
    log_event("logout")
    session.clear()
    return redirect(url_for("login"))


def valid_date(value):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- pages

@app.route("/")
def index():
    return render_template("landing.html")


@app.route("/admin")
@login_required
def admin_home():
    selected = valid_date(request.args.get("date")) or date.today()
    rows = get_db().execute("SELECT people.first_name, people.last_name, people.contact, attendance.time FROM people JOIN attendance ON people.id = attendance.person_id WHERE attendance.date = ? ORDER BY attendance.time", selected.isoformat())
    return render_template("index.html", attendees=rows, date=selected.isoformat())


@app.route("/known")
@login_required
def known():
    people = get_db().execute(
        "SELECT people.id, first_name, last_name, contact, "
        "(SELECT given_at FROM consents WHERE consents.person_id = people.id ORDER BY id DESC LIMIT 1) AS consent_at, "
        "(SELECT COUNT(*) FROM face_encodings WHERE face_encodings.person_id = people.id) AS samples "
        "FROM people ORDER BY last_name, first_name")
    return render_template("list.html", people=people, date=date.today())


@app.route("/attendance.csv")
@login_required
def export_attendance():
    selected = valid_date(request.args.get("date")) or date.today()
    rows = get_db().execute("SELECT people.first_name, people.last_name, people.contact, attendance.date, attendance.time FROM people JOIN attendance ON people.id = attendance.person_id WHERE attendance.date = ? ORDER BY attendance.time", selected.isoformat())
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["First name", "Last name", "Phone number", "Date", "Time"])
    for row in rows:
        writer.writerow([row["first_name"], row["last_name"], row["contact"], row["date"], clock_time(row["time"])])
    log_event("attendance_exported", date=selected.isoformat(), rows=len(rows))
    return Response(output.getvalue(), mimetype="text/csv", headers={"Content-Disposition": f"attachment; filename=attendance-{selected.isoformat()}.csv"})


@app.route("/person/<int:person_id>/edit", methods=["GET", "POST"])
@login_required
def edit_person(person_id):
    person = get_db().execute("SELECT id, first_name, last_name, contact FROM people WHERE id = ?", person_id)
    if not person:
        return apology("We couldn't find that person.", 404)
    if request.method == "POST":
        first = request.form.get("first_name", "").strip()
        last = request.form.get("last_name", "").strip()
        contact = request.form.get("contact", "").strip()
        if not first or not last:
            flash("First and last name are required.", "danger")
            return render_template("edit.html", person=person[0])
        if contact and not contact.isdigit():
            flash("Enter the phone number using digits only.", "danger")
            return render_template("edit.html", person=person[0])
        get_db().execute("UPDATE people SET first_name = ?, last_name = ?, contact = ? WHERE id = ?", first, last, contact or None, person_id)
        gallery.invalidate()
        old = person[0]
        changed = [field for field, value in (("first_name", first), ("last_name", last), ("contact", contact or None))
                   if old[field] != value]
        if changed:
            log_event("person_updated", person_id, fields=changed)
        flash("Person details updated.")
        return redirect(url_for("known"))
    return render_template("edit.html", person=person[0])


@app.route("/remove", methods=["GET", "POST"])
@login_required
def remove():
    db = get_db()
    if request.method == "POST":
        person_id = request.form.get("person_id", type=int)
        if not person_id:
            return apology("Choose a person to remove.")
        found = db.execute("SELECT first_name, last_name FROM people WHERE id = ?", person_id)
        if not found:
            return apology("We couldn't find that person.", 404)
        # ON DELETE CASCADE also covers these; deleting explicitly keeps intent obvious.
        db.execute("DELETE FROM attendance WHERE person_id = ?", person_id)
        db.execute("DELETE FROM face_encodings WHERE person_id = ?", person_id)
        db.execute("DELETE FROM people WHERE id = ?", person_id)
        gallery.invalidate()
        log_event("person_removed", person_id, name=display_name(found[0]["first_name"], found[0]["last_name"]))
        flash("Person and attendance history removed.")
        return redirect(url_for("known"))
    return render_template("remove.html", people=db.execute("SELECT id, first_name, last_name FROM people ORDER BY last_name, first_name"))


@app.route("/privacy")
@login_required
def privacy_page():
    action = request.args.get("action") or None
    if action not in privacy.AUDIT_ACTIONS:
        action = None
    db = get_db()
    encodings = db.execute("SELECT encoding FROM face_encodings")
    summary = {
        "people": db.execute("SELECT COUNT(*) AS n FROM people")[0]["n"],
        "without_consent": db.execute(
            "SELECT COUNT(*) AS n FROM people WHERE id NOT IN (SELECT person_id FROM consents)")[0]["n"],
        "encodings": len(encodings),
        "encrypted": sum(is_encrypted(r["encoding"]) for r in encodings),
        "key_set": encryption_enabled(),
        "liveness": LIVENESS_MODE,
        "retention": privacy.retention_policy(),
        "consent_version": privacy.CONSENT_VERSION,
    }
    return render_template("privacy.html", entries=privacy.audit_entries(action), actions=privacy.AUDIT_ACTIONS,
                           selected_action=action, summary=summary)


@app.route("/register", methods=["GET", "POST"])
@login_required
def register():
    if request.method == "GET":
        # A fresh visit starts a fresh capture; re-rendering after a form error keeps the samples.
        enrollments.get(session_token("enroll_token")).reset()
        return render_template("register.html", form={}, consent=privacy)

    form = {key: request.form.get(key, "").strip() for key in ("f_name", "l_name", "contact")}

    def retry(message):
        flash(message, "danger")
        return render_template("register.html", form=form, consent=privacy)

    if not form["f_name"] or not form["l_name"]:
        return retry("First and last name are required.")
    if not form["contact"] or not form["contact"].isdigit():
        return retry("Enter a phone number using digits only.")
    if request.form.get("consent") != "yes" or request.form.get("consent_version") != privacy.CONSENT_VERSION:
        return retry("Consent is required before registering face data.")
    token = session.get("enroll_token")
    enrollment = enrollments.get(token, create=False) if token else None
    status = enrollment.status() if enrollment else None
    if status and status["duplicate"]:
        return retry(f"This face is already registered as {status['duplicate']}.")
    if not status or status["samples"] < ENROLL_MIN_SAMPLES:
        return retry(f"Not enough face samples yet. Follow the prompts under the camera until at least {ENROLL_MIN_SAMPLES} are captured.")

    db = get_db()
    captured_at = datetime.now().isoformat(timespec="seconds")
    db.execute("BEGIN")
    try:
        person_id = db.execute("INSERT INTO people (first_name, last_name, contact) VALUES (?, ?, ?)",
                               form["f_name"], form["l_name"], form["contact"])
        samples = enrollment.samples()
        for sample in samples:
            db.execute("INSERT INTO face_encodings (person_id, encoding, created_at) VALUES (?, ?, ?)",
                       person_id, encode_face(sample), captured_at)
        privacy.record_consent(db, person_id)
        db.execute("COMMIT")
    except Exception:
        db.execute("ROLLBACK")
        raise
    gallery.invalidate()
    log_event("person_registered", person_id, name=display_name(form["f_name"], form["l_name"]),
              samples=len(samples), consent_version=privacy.CONSENT_VERSION,
              encrypted=encryption_enabled())
    enrollments.discard(token)
    session.pop("enroll_token", None)
    flash("Registration completed.")
    return redirect(url_for("known"))


@app.route("/register/status")
@login_required
def register_status():
    enrollment = enrollments.get(session_token("enroll_token"))
    return jsonify(enrollment.status())


@app.route("/attendance")
def attendance():
    session_token("attendance_token")
    return render_template("attendance.html")


@app.route("/attendance/status")
def attendance_status():
    status = kiosks.get(session_token("attendance_token")).status()
    if "time" in status:
        status["time"] = clock_time(status["time"])
    return jsonify(status)


@app.route("/attendance/done")
def attendance_done():
    token = session.pop("attendance_token", None)
    kiosk = kiosks.get(token, create=False) if token else None
    confirmation = kiosk.recent_confirmation(DONE_CONFIRMATION_SECONDS) if kiosk else None
    if kiosk:
        kiosks.discard(token)
    if confirmation:
        flash(f"Your attendance has been received, {confirmation.name}. Thank you!", "success")
    else:
        flash("We couldn't confirm your attendance. Please try again and wait until your name appears.", "warning")
    return redirect(url_for("index"))


@app.route("/video_feed/<mode>")
def video_feed(mode):
    if mode not in {"attendance", "register"}:
        return apology("Unknown camera mode.", 404)
    if mode == "register" and not session.get("admin"):
        return redirect(url_for("login", next=request.path))
    if mode == "attendance":
        processor = make_attendance_processor(gallery, kiosks.get(session_token("attendance_token")))
    else:
        processor = make_registration_processor(gallery, enrollments.get(session_token("enroll_token")))
    try:
        camera = VideoCamera(processor)
        if not camera.video.isOpened():
            camera.close()
            return Response("Camera could not be opened. Check that it is connected and available.", status=503, mimetype="text/plain")
    except (cv2.error, OSError):
        return Response("Camera could not be opened. Check that it is connected and available.", status=503, mimetype="text/plain")
    return Response(camera.frames(), mimetype="multipart/x-mixed-replace; boundary=frame", headers={"Cache-Control": "no-store"})
