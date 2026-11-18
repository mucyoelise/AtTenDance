import app as app_module
import database
from conftest import PASSWORD, add_person, csrf_from, fake_encoding


def add_check_in(db, person_id, day, time):
    db.execute("INSERT INTO attendance (person_id, date, time) VALUES (?, ?, ?)", person_id, day, time)


# ---------------------------------------------------------------- access

def test_public_pages_load(client):
    assert client.get("/").status_code == 200
    assert client.get("/attendance").status_code == 200


def test_admin_pages_require_login(client):
    for path in ["/admin", "/known", "/register", "/remove", "/attendance.csv", "/person/1/edit", "/video_feed/register"]:
        response = client.get(path)
        assert response.status_code == 302 and "/login" in response.headers["Location"], path


def test_unknown_camera_mode(client):
    assert client.get("/video_feed/selfie").status_code == 404


# ---------------------------------------------------------------- login

def test_login_rejects_wrong_password(client):
    response = client.post("/login", data={"password": "nope", "csrf_token": csrf_from(client)})
    assert response.status_code == 200
    assert "not correct" in response.get_data(as_text=True)


def test_login_redirects_to_safe_next(client):
    token = csrf_from(client)
    response = client.post("/login?next=//evil.example", data={"password": PASSWORD, "csrf_token": token})
    assert response.headers["Location"].endswith("/admin")


def test_login_handles_non_ascii_password(client):
    response = client.post("/login", data={"password": "mot de passe é", "csrf_token": csrf_from(client)})
    assert response.status_code == 200


def test_login_locks_out_after_repeated_failures(client):
    for _ in range(app_module.LOGIN_MAX_FAILURES):
        client.post("/login", data={"password": "nope", "csrf_token": csrf_from(client)})
    response = client.post("/login", data={"password": PASSWORD, "csrf_token": csrf_from(client)})
    assert response.status_code == 429


def test_post_without_csrf_token_is_rejected(client):
    assert client.post("/login", data={"password": PASSWORD}).status_code == 400
    client.get("/login")
    assert client.post("/login", data={"password": PASSWORD, "csrf_token": "forged"}).status_code == 400


def test_admin_post_without_csrf_is_rejected(admin, db):
    add_person(db, "A", "B", "1", fake_encoding(1))
    response = admin.post("/remove", data={"person_id": 1})
    assert response.status_code == 400
    assert len(db.execute("SELECT id FROM people")) == 1


def test_logout(admin):
    token = csrf_from(admin, "/admin")
    admin.post("/logout", data={"csrf_token": token})
    assert admin.get("/admin").status_code == 302


# ---------------------------------------------------------------- records

def test_attendance_sorted_chronologically(admin, db):
    a = add_person(db, "Morning", "Person", "0780000001", fake_encoding(1))
    b = add_person(db, "Afternoon", "Person", "0780000002", fake_encoding(2))
    add_check_in(db, b, "2026-11-18", "13:30:00")
    add_check_in(db, a, "2026-11-18", "09:15:00")

    html = admin.get("/admin?date=2026-11-18").get_data(as_text=True)
    assert html.index("09:15 AM") < html.index("01:30 PM")
    assert "0780000001" in html

    csv_text = admin.get("/attendance.csv?date=2026-11-18").get_data(as_text=True)
    lines = csv_text.strip().splitlines()
    assert lines[0] == "First name,Last name,Phone number,Date,Time"
    assert lines[1] == "Morning,Person,0780000001,2026-11-18,09:15 AM"
    assert lines[2] == "Afternoon,Person,0780000002,2026-11-18,01:30 PM"


def test_edit_preserves_leading_zero(admin, db):
    pid = add_person(db, "A", "B", "1", fake_encoding(1))
    token = csrf_from(admin, f"/person/{pid}/edit")
    response = admin.post(f"/person/{pid}/edit", data={
        "first_name": "Ana", "last_name": "Uwase", "contact": "0781234567", "csrf_token": token})
    assert response.status_code == 302
    assert db.execute("SELECT contact FROM people WHERE id = ?", pid)[0]["contact"] == "0781234567"
    assert "0781234567" in admin.get("/known").get_data(as_text=True)


def test_edit_validates_input(admin, db):
    pid = add_person(db, "A", "B", "1", fake_encoding(1))
    token = csrf_from(admin, f"/person/{pid}/edit")
    html = admin.post(f"/person/{pid}/edit", data={
        "first_name": "A", "last_name": "B", "contact": "07x", "csrf_token": token}).get_data(as_text=True)
    assert "digits only" in html
    assert admin.get("/person/999/edit").status_code == 404


def test_remove_deletes_person_and_history(admin, db):
    pid = add_person(db, "A", "B", "1", fake_encoding(1))
    add_check_in(db, pid, "2026-11-18", "08:00:00")
    token = csrf_from(admin, "/remove")
    response = admin.post("/remove", data={"person_id": pid, "csrf_token": token})
    assert response.status_code == 302
    assert db.execute("SELECT COUNT(*) AS n FROM people")[0]["n"] == 0
    assert db.execute("SELECT COUNT(*) AS n FROM attendance")[0]["n"] == 0


# ---------------------------------------------------------------- registration

def register_form(admin, **overrides):
    data = {"f_name": "Elise", "l_name": "Mucyo", "contact": "0781234567", "consent": "yes"}
    data.update(overrides)
    data["csrf_token"] = csrf_from(admin, "/known")
    return admin.post("/register", data=data)


def test_register_requires_consent_and_face(admin):
    assert "Consent is required" in register_form(admin, consent="").get_data(as_text=True)
    assert "No face detected" in register_form(admin).get_data(as_text=True)


def test_register_stores_raw_encoding(admin, db, monkeypatch):
    enc = fake_encoding(7)
    monkeypatch.setattr(app_module, "new_face_id", database.encode_face(enc))
    assert register_form(admin).status_code == 302
    row = db.execute("SELECT contact, face_encoding FROM people")[0]
    assert row["contact"] == "0781234567"
    assert list(database.decode_face(row["face_encoding"])) == list(enc)


def test_register_rejects_known_face(admin, db, monkeypatch):
    monkeypatch.setattr(app_module, "new_face_id", database.encode_face(fake_encoding(8)))
    monkeypatch.setattr(app_module, "is_known", True)
    assert "already registered" in register_form(admin).get_data(as_text=True)
    assert not db.execute("SELECT id FROM people")


# ---------------------------------------------------------------- template filter

def test_clock_time_filter():
    assert app_module.clock_time("16:13:00") == "04:13 PM"
    assert app_module.clock_time("odd") == "odd"
