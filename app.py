import csv
import hmac
import io
import os
import secrets
from datetime import date, datetime
from functools import wraps

from cs50 import SQL
from flask import (Flask, Response, flash, redirect, render_template, request,
                   session, url_for)
from flask_session import Session

import cv2
import face_recognition
import pickle
from myfunctions import VideoCamera, known_people, who_is_this, apology, recognize


app = Flask(__name__)
app.config["TEMPLATES_AUTO_RELOAD"] = True
app.config["SECRET_KEY"] = os.environ.get("FLASK_SECRET_KEY") or secrets.token_hex(32)
app.config["SESSION_PERMANENT"] = False
app.config["SESSION_TYPE"] = "filesystem"
Session(app)
db = SQL("sqlite:///attendance.db")

# The single local camera has one active purpose at a time. These are consumed
# by the registration camera callback; attendance processing receives a callback.
new_face_id = None
is_known = False
_attendance_index_ready = False
attendance_confirmations = {}


def login_required(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if not session.get("admin"):
            return redirect(url_for("login", next=request.path))
        return fn(*args, **kwargs)
    return wrapped


@app.route("/login", methods=["GET", "POST"])
def login():
    configured_password = os.environ.get("ADMIN_PASSWORD")
    if not configured_password:
        return render_template("login.html", setup_required=True), 503
    if request.method == "POST":
        supplied = request.form.get("password", "")
        if hmac.compare_digest(supplied, configured_password):
            session.clear()
            session["admin"] = True
            destination = request.args.get("next", "")
            if not destination.startswith("/") or destination.startswith("//"):
                destination = url_for("admin_home")
            return redirect(destination)
        flash("That password was not correct.", "danger")
    return render_template("login.html", setup_required=False)


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


def ensure_attendance_index():
    """Keep the earliest existing check-in and enforce one row per day/person."""
    global _attendance_index_ready
    if _attendance_index_ready:
        return
    # The table has no declared unique key yet. Keep one existing record per
    # person/date before adding the constraint, without discarding all history.
    db.execute("DELETE FROM attendance WHERE id NOT IN (SELECT MIN(id) FROM attendance GROUP BY person_id, date)")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS one_attendance_per_day ON attendance(person_id, date)")
    _attendance_index_ready = True


def valid_date(value):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


@app.route("/")
def index():
    return render_template("landing.html")


@app.route("/admin")
@login_required
def admin_home():
    ensure_attendance_index()
    selected = valid_date(request.args.get("date")) or date.today()
    rows = db.execute("SELECT people.first_name, people.last_name, people.contact, attendance.time FROM people JOIN attendance ON people.id = attendance.person_id WHERE attendance.date = ? ORDER BY attendance.time", selected.isoformat())
    return render_template("index.html", attendees=rows, date=selected.isoformat())


@app.route("/known")
@login_required
def known():
    return render_template("list.html", people=db.execute("SELECT * FROM people ORDER BY last_name, first_name"), date=date.today())


@app.route("/attendance.csv")
@login_required
def export_attendance():
    selected = valid_date(request.args.get("date")) or date.today()
    rows = db.execute("SELECT people.first_name, people.last_name, people.contact, attendance.date, attendance.time FROM people JOIN attendance ON people.id = attendance.person_id WHERE attendance.date = ? ORDER BY attendance.time", selected.isoformat())
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["First name", "Last name", "Phone number", "Date", "Time"])
    for row in rows:
        writer.writerow([row["first_name"], row["last_name"], row["contact"], row["date"], row["time"]])
    return Response(output.getvalue(), mimetype="text/csv", headers={"Content-Disposition": f"attachment; filename=attendance-{selected.isoformat()}.csv"})


@app.route("/person/<int:person_id>/edit", methods=["GET", "POST"])
@login_required
def edit_person(person_id):
    person = db.execute("SELECT * FROM people WHERE id = ?", person_id)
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
        db.execute("UPDATE people SET first_name = ?, last_name = ?, contact = ? WHERE id = ?", first, last, contact, person_id)
        flash("Person details updated.")
        return redirect(url_for("known"))
    return render_template("edit.html", person=person[0])


@app.route("/remove", methods=["GET", "POST"])
@login_required
def remove():
    if request.method == "POST":
        person_id = request.form.get("person_id", type=int)
        if not person_id:
            return apology("Choose a person to remove.")
        if not db.execute("SELECT id FROM people WHERE id = ?", person_id):
            return apology("We couldn't find that person.", 404)
        db.execute("DELETE FROM attendance WHERE person_id = ?", person_id)
        db.execute("DELETE FROM people WHERE id = ?", person_id)
        flash("Person and attendance history removed.")
        return redirect(url_for("known"))
    return render_template("remove.html", people=db.execute("SELECT * FROM people ORDER BY last_name, first_name"))


@app.route("/register", methods=["GET", "POST"])
@login_required
def register():
    global new_face_id, is_known
    if request.method == "POST":
        first = request.form.get("f_name", "").strip()
        last = request.form.get("l_name", "").strip()
        contact = request.form.get("contact", "").strip()
        if not first or not last:
            flash("First and last name are required.", "danger")
            return render_template("register.html")
        if not contact or not contact.isdigit():
            flash("Enter a phone number using digits only.", "danger")
            return render_template("register.html")
        consent = request.form.get("consent")
        if consent != "yes":
            flash("Consent is required before registering face data.", "danger")
            return render_template("register.html")
        if not new_face_id:
            flash("No face detected yet. Look at the camera and try again.", "danger")
            return render_template("register.html")
        if is_known:
            is_known = False
            flash("This face is already registered.", "danger")
            return render_template("register.html")
        db.execute("INSERT INTO people (first_name, last_name, contact, face_id) VALUES (?, ?, ?, ?)", first, last, contact, new_face_id)
        new_face_id = None
        flash("Registration completed.")
        return redirect(url_for("known"))
    new_face_id = None
    is_known = False
    return render_template("register.html")


def registration_frame(frame):
    global new_face_id, is_known
    scaled = cv2.resize(frame, (0, 0), fx=0.25, fy=0.25)
    rgb = cv2.cvtColor(scaled, cv2.COLOR_BGR2RGB)
    locations = face_recognition.face_locations(rgb)
    encodings = face_recognition.face_encodings(rgb, locations)
    # Register only a single unambiguous face.
    new_face_id = pickle.dumps([encodings[0]]) if len(encodings) == 1 else None
    is_known = False
    if len(encodings) == 1:
        success, ids, faces = known_people()
        if success:
            is_known, _, _ = who_is_this(ids, faces, encodings[0])


@app.route("/attendance")
def attendance():
    ensure_attendance_index()
    return render_template("attendance.html")


@app.route("/attendance/done")
def attendance_done():
    token = session.pop("attendance_token", None)
    recognized_at = attendance_confirmations.pop(token, None) if token else None
    if recognized_at and recognized_at.date() == date.today():
        flash("Your attendance has been received. Thank you!", "success")
    else:
        flash("We couldn't confirm your attendance. Please try again and wait until your name appears.", "warning")
    return redirect(url_for("index"))


@app.route("/video_feed/<mode>")
def video_feed(mode):
    if mode not in {"attendance", "register"}:
        return apology("Unknown camera mode.", 404)
    if mode == "attendance":
        ensure_attendance_index()
    elif not session.get("admin"):
        return redirect(url_for("login", next=request.path))
    try:
        if mode == "attendance":
            token = session.get("attendance_token")
            if not token:
                token = secrets.token_urlsafe(24)
                session["attendance_token"] = token

            def process_attendance(frame):
                if recognize(frame):
                    attendance_confirmations[token] = datetime.now()

            # Expire abandoned confirmations so the in-memory map stays small.
            cutoff = datetime.now().timestamp() - 3600
            for key, value in list(attendance_confirmations.items()):
                if value.timestamp() < cutoff:
                    attendance_confirmations.pop(key, None)
            processor = process_attendance
        else:
            processor = registration_frame
        camera = VideoCamera(processor)
        if not camera.video.isOpened():
            camera.close()
            return Response("Camera could not be opened. Check that it is connected and available.", status=503, mimetype="text/plain")
    except (cv2.error, OSError):
        return Response("Camera could not be opened. Check that it is connected and available.", status=503, mimetype="text/plain")
    return Response(camera.frames(), mimetype="multipart/x-mixed-replace; boundary=frame", headers={"Cache-Control": "no-store"})
