"""Database location, schema setup, legacy migration and face-encoding storage."""
import io
import os
import pickle
import shutil
import sqlite3
import threading
from datetime import datetime

import numpy as np

SCHEMA_VERSION = 1
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SCHEMA_PATH = os.path.join(BASE_DIR, "schema.sql")
ENCODING_DTYPE = np.dtype("<f8")
ENCODING_LENGTH = 128


_db = None
_db_lock = threading.Lock()


def database_path():
    return os.environ.get("ATTENDANCE_DB") or os.path.join(BASE_DIR, "attendance.db")


def get_db():
    """Return the shared CS50 SQL handle, creating or upgrading the database first."""
    global _db
    with _db_lock:
        if _db is None:
            from cs50 import SQL

            init_db()
            _db = SQL(f"sqlite:///{database_path()}")
        return _db


# ---------------------------------------------------------------- encodings

def encode_face(encoding):
    """Serialize a 128-value face encoding as raw float64 bytes."""
    array = np.asarray(encoding, dtype=ENCODING_DTYPE)
    if array.shape != (ENCODING_LENGTH,):
        raise ValueError(f"Expected a {ENCODING_LENGTH}-value face encoding, got shape {array.shape}")
    return array.tobytes()


def decode_face(blob):
    """Load raw float64 bytes produced by encode_face."""
    if blob is None or len(blob) != ENCODING_LENGTH * ENCODING_DTYPE.itemsize:
        raise ValueError("Stored face encoding has an unexpected size")
    return np.frombuffer(blob, dtype=ENCODING_DTYPE)


# The legacy format was pickle. Only these numpy reconstructors are allowed,
# so a tampered database cannot run code during the one-time migration.
_ALLOWED_PICKLE_GLOBALS = {
    ("numpy.core.multiarray", "_reconstruct"),
    ("numpy._core.multiarray", "_reconstruct"),
    ("numpy.core.numeric", "_frombuffer"),
    ("numpy._core.numeric", "_frombuffer"),
    ("numpy", "ndarray"),
    ("numpy", "dtype"),
}


class _NumpyOnlyUnpickler(pickle.Unpickler):
    def find_class(self, module, name):
        if (module, name) not in _ALLOWED_PICKLE_GLOBALS:
            raise pickle.UnpicklingError(f"Refusing to load {module}.{name} from a face encoding")
        return super().find_class(module, name)


def decode_legacy_face(blob):
    """Read a pickled [ndarray] encoding from the pre-migration schema."""
    value = _NumpyOnlyUnpickler(io.BytesIO(blob)).load()
    if isinstance(value, (list, tuple)):
        if len(value) != 1:
            raise ValueError("Legacy face encoding should contain exactly one face")
        value = value[0]
    return encode_face(value)


# ---------------------------------------------------------------- schema

def _legacy_time_to_iso(value):
    """Convert a stored check-in time ("04:13 PM" or already ISO) to HH:MM:SS."""
    text = str(value).strip()
    for fmt in ("%I:%M %p", "%I:%M:%S %p", "%H:%M:%S", "%H:%M"):
        try:
            return datetime.strptime(text, fmt).strftime("%H:%M:%S")
        except ValueError:
            continue
    raise ValueError(f"Unrecognized attendance time: {value!r}")


def _legacy_date_to_iso(value):
    text = str(value).strip()
    try:
        return datetime.fromisoformat(text).date().isoformat()
    except ValueError:
        raise ValueError(f"Unrecognized attendance date: {value!r}") from None


def _legacy_contact(value):
    if value is None or value == "":
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value)


def _create_schema(conn):
    """Run schema.sql statement by statement inside the caller's transaction.

    (executescript would COMMIT the open transaction first.)
    """
    pending = ""
    with open(SCHEMA_PATH, encoding="utf-8") as schema:
        for line in schema:
            pending += line
            if sqlite3.complete_statement(pending):
                conn.execute(pending)
                pending = ""
    leftover = [line for line in pending.splitlines() if line.strip() and not line.strip().startswith("--")]
    if leftover:
        raise ValueError("schema.sql ends with an incomplete statement")


def _tables(conn):
    return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def _migrate_legacy(conn):
    """Rebuild the original Codex-era tables into schema version 1."""
    people = conn.execute("SELECT id, first_name, last_name, contact, face_id FROM people").fetchall()
    # Keep the earliest record per person/day, as the old runtime index did.
    attendance = conn.execute(
        "SELECT id, person_id, date, time FROM attendance "
        "WHERE id IN (SELECT MIN(id) FROM attendance GROUP BY person_id, date) ORDER BY id"
    ).fetchall()
    known_ids = {row[0] for row in people}

    conn.execute("ALTER TABLE people RENAME TO legacy_people")
    conn.execute("ALTER TABLE attendance RENAME TO legacy_attendance")
    conn.execute("DROP INDEX IF EXISTS one_attendance_per_day")
    _create_schema(conn)

    conn.executemany(
        "INSERT INTO people (id, first_name, last_name, contact, face_encoding) VALUES (?, ?, ?, ?, ?)",
        [(pid, first, last, _legacy_contact(contact), decode_legacy_face(face))
         for pid, first, last, contact, face in people],
    )
    conn.executemany(
        "INSERT INTO attendance (id, person_id, date, time) VALUES (?, ?, ?, ?)",
        [(aid, pid, _legacy_date_to_iso(day), _legacy_time_to_iso(when))
         for aid, pid, day, when in attendance if pid in known_ids],
    )
    conn.execute("DROP TABLE legacy_attendance")
    conn.execute("DROP TABLE legacy_people")


def init_db(path=None):
    """Create or upgrade the database. Returns the backup path if a migration ran."""
    path = path or database_path()
    backup = None
    conn = sqlite3.connect(path, isolation_level=None)
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version == SCHEMA_VERSION:
            return None
        if version > SCHEMA_VERSION:
            raise RuntimeError(f"{path} uses schema version {version}; this app supports {SCHEMA_VERSION}")

        legacy = "people" in _tables(conn)
        if legacy:
            conn.close()
            backup = f"{path}.bak-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
            shutil.copy2(path, backup)
            conn = sqlite3.connect(path, isolation_level=None)

        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("BEGIN IMMEDIATE")
        try:
            if legacy:
                _migrate_legacy(conn)
            else:
                _create_schema(conn)
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        return backup
    finally:
        conn.close()
