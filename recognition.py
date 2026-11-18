"""Face detection, matching, enrolment and kiosk check-in logic.

The camera thread calls the processors built here; the web routes read the
resulting state (``KioskState.status()``, ``Enrollment.status()``) as JSON.
Everything except ``detect_faces``/``encode_faces`` is plain Python and numpy,
so it can be tested with synthetic encodings.
"""
import logging
import threading
import time
from dataclasses import dataclass

import cv2
import face_recognition
import numpy as np

from database import ENCODING_LENGTH, decode_face, get_db
from myfunctions import Annotation

log = logging.getLogger(__name__)

# ---------------------------------------------------------------- tunables

# Detection runs on a downscaled copy; encodings use the full-resolution frame.
DETECT_SCALE = 0.5
# Face distance accepted as a match (face_recognition's default is 0.6; lower is stricter).
MATCH_TOLERANCE = 0.45
# Between MATCH_TOLERANCE and this, the face looks familiar but is not accepted.
UNCERTAIN_TOLERANCE = 0.55
# The best person must beat the next-best different person by this much.
AMBIGUITY_MARGIN = 0.04
# Consecutive analysed frames that must agree before a check-in is recorded.
CONFIRM_FRAMES = 3
# How long the kiosk shows "Welcome, ..." after a check-in.
CONFIRMATION_SHOW_SECONDS = 6
# Faces seen longer ago than this no longer count as "in view".
FACES_STALE_SECONDS = 2.0
# Reload encodings from the database at least this often (covers edits made
# by another process); routes also invalidate the cache after changes.
GALLERY_REFRESH_SECONDS = 60

ENROLL_TARGET_SAMPLES = 5
ENROLL_MIN_SAMPLES = 3
ENROLL_MIN_INTERVAL = 0.5        # seconds between accepted samples
ENROLL_MIN_VARIATION = 0.05      # a new sample must differ this much from all others
ENROLL_MAX_SPREAD = 0.5          # ...but stay this close to the first sample (same person)
ENROLL_JITTERS = 3               # re-sampling passes per enrolment encoding
MIN_FACE_PIXELS = 90
MIN_SHARPNESS = 40.0             # variance of the Laplacian of the face crop
BRIGHTNESS_RANGE = (40, 220)

ENROLL_PROMPTS = [
    "Look straight at the camera",
    "Turn your head slightly to the left",
    "Turn your head slightly to the right",
    "Tilt your chin up a little",
    "Tilt your chin down a little",
]

GREEN = (75, 148, 46)
AMBER = (0, 170, 255)
RED = (59, 67, 234)


def display_name(first, last):
    """Short public name for the kiosk, e.g. "Elise M."."""
    first = (first or "").strip()
    last = (last or "").strip()
    return f"{first} {last[:1]}.".strip() if last else first


# ---------------------------------------------------------------- vision

def detect_faces(frame_bgr):
    """Return (full-size RGB frame, face locations in full-size coordinates)."""
    rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
    small = cv2.resize(rgb, (0, 0), fx=DETECT_SCALE, fy=DETECT_SCALE)
    scale = 1 / DETECT_SCALE
    locations = [tuple(int(round(v * scale)) for v in loc) for loc in face_recognition.face_locations(small)]
    return rgb, locations


def encode_faces(rgb, locations, jitters=1):
    return face_recognition.face_encodings(rgb, locations, num_jitters=jitters)


def quality_issue(frame_bgr, location):
    """Return a short instruction if the face crop is unsuitable for enrolment, else None."""
    top, right, bottom, left = location
    height, width = frame_bgr.shape[:2]
    top, bottom = max(0, top), min(height, bottom)
    left, right = max(0, left), min(width, right)
    if bottom - top < MIN_FACE_PIXELS:
        return "Move closer to the camera"
    crop = frame_bgr[top:bottom, left:right]
    if crop.size == 0:
        return "Center your face in the picture"
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    brightness = float(gray.mean())
    if brightness < BRIGHTNESS_RANGE[0]:
        return "Too dark: add light in front of the face"
    if brightness > BRIGHTNESS_RANGE[1]:
        return "Too bright: avoid strong light behind or on the face"
    if cv2.Laplacian(gray, cv2.CV_64F).var() < MIN_SHARPNESS:
        return "Hold still: the picture is blurry"
    return None


# ---------------------------------------------------------------- matching

@dataclass(frozen=True)
class Match:
    status: str                  # "known", "uncertain" or "unknown"
    person_id: int | None = None
    name: str = "Unknown"
    distance: float | None = None


def _load_gallery_from_db():
    db = get_db()
    names = {row["id"]: display_name(row["first_name"], row["last_name"])
             for row in db.execute("SELECT id, first_name, last_name FROM people")}
    ids, encodings = [], []
    for row in db.execute("SELECT id, person_id, encoding FROM face_encodings ORDER BY id"):
        if row["person_id"] not in names:
            continue
        try:
            encodings.append(decode_face(row["encoding"]))
        except ValueError:
            log.warning("Skipping face encoding %s: stored value is invalid", row["id"])
            continue
        ids.append(row["person_id"])
    matrix = np.array(encodings) if encodings else np.empty((0, ENCODING_LENGTH))
    return np.array(ids, dtype=np.int64), matrix, names


class FaceGallery:
    """In-memory copy of every registered encoding, reloaded when invalidated."""

    def __init__(self, loader=_load_gallery_from_db):
        self._loader = loader
        self._lock = threading.Lock()
        self._loaded_at = None
        self._ids = np.empty(0, dtype=np.int64)
        self._matrix = np.empty((0, ENCODING_LENGTH))
        self._names = {}

    def invalidate(self):
        with self._lock:
            self._loaded_at = None

    def snapshot(self):
        with self._lock:
            now = time.monotonic()
            if self._loaded_at is None or now - self._loaded_at > GALLERY_REFRESH_SECONDS:
                self._ids, self._matrix, self._names = self._loader()
                self._loaded_at = now
            return self._ids, self._matrix, self._names

    def match(self, encoding):
        ids, matrix, names = self.snapshot()
        if len(ids) == 0:
            return Match("unknown")
        distances = np.linalg.norm(matrix - np.asarray(encoding), axis=1)
        order = np.argsort(distances)
        best_index = order[0]
        person_id = int(ids[best_index])
        best = float(distances[best_index])
        runner_up = next((float(distances[i]) for i in order[1:] if ids[i] != person_id), None)
        name = names.get(person_id, "Unknown")
        if best <= MATCH_TOLERANCE and (runner_up is None or runner_up - best >= AMBIGUITY_MARGIN):
            return Match("known", person_id, name, best)
        if best <= UNCERTAIN_TOLERANCE:
            return Match("uncertain", person_id, name, best)
        return Match("unknown", distance=best)


# ---------------------------------------------------------------- kiosk

@dataclass(frozen=True)
class Confirmation:
    id: int
    person_id: int
    name: str
    time: str          # HH:MM:SS of the stored check-in
    already: bool      # True if they had already checked in today
    at: float          # monotonic time of confirmation


class KioskState:
    """Per-browser attendance state: frame agreement and the latest check-in."""

    def __init__(self, record):
        # record(person_id) -> (stored HH:MM:SS, already_checked_in)
        self._record = record
        self._lock = threading.Lock()
        self._streaks = {}
        self._sequence = 0
        self._faces = []
        self._faces_at = 0.0
        self.confirmation = None

    def observe(self, matches, now=None):
        """Update state from one analysed frame. Returns a label state per match:
        "confirmed", "checking", "uncertain" or "unknown"."""
        now = time.monotonic() if now is None else now
        states, seen, to_record = [], set(), []
        with self._lock:
            for match in matches:
                if match.status != "known":
                    states.append(match.status)
                    continue
                seen.add(match.person_id)
                streak = self._streaks.get(match.person_id, 0) + 1
                self._streaks[match.person_id] = streak
                if streak == CONFIRM_FRAMES:
                    to_record.append(match)
                states.append("confirmed" if streak >= CONFIRM_FRAMES else "checking")
            for person_id in list(self._streaks):
                if person_id not in seen:
                    del self._streaks[person_id]
            self._faces = states
            self._faces_at = now
        for match in to_record:
            stored_time, already = self._record(match.person_id)
            with self._lock:
                self._sequence += 1
                self.confirmation = Confirmation(self._sequence, match.person_id, match.name,
                                                 stored_time, already, now)
        return states

    def status(self, now=None):
        now = time.monotonic() if now is None else now
        with self._lock:
            c = self.confirmation
            if c and now - c.at <= CONFIRMATION_SHOW_SECONDS:
                return {"state": "confirmed", "id": c.id, "name": c.name, "time": c.time, "already": c.already}
            faces = self._faces if now - self._faces_at <= FACES_STALE_SECONDS else []
        if not faces:
            return {"state": "idle"}
        for state in ("confirmed", "checking", "uncertain"):
            if state in faces:
                return {"state": "checking" if state == "confirmed" else state}
        return {"state": "unknown"}

    def recent_confirmation(self, within_seconds, now=None):
        now = time.monotonic() if now is None else now
        with self._lock:
            c = self.confirmation
            return c if c and now - c.at <= within_seconds else None

    def clear_confirmation(self):
        with self._lock:
            self.confirmation = None


def make_attendance_processor(gallery, kiosk):
    labels = {"checking": ("{name} ...", AMBER), "confirmed": ("{name} - checked in", GREEN),
              "uncertain": ("Hold still", AMBER), "unknown": ("Unknown", RED)}

    def process(frame):
        rgb, locations = detect_faces(frame)
        matches = [gallery.match(e) for e in encode_faces(rgb, locations)]
        states = kiosk.observe(matches)
        annotations = []
        for location, match, state in zip(locations, matches, states):
            text, color = labels[state]
            annotations.append(Annotation(location, text.format(name=match.name), color))
        return annotations

    return process


# ---------------------------------------------------------------- enrolment

class Enrollment:
    """Collects several good-quality encodings of one face for registration."""

    def __init__(self):
        self._lock = threading.Lock()
        self.reset()

    def reset(self):
        with self._lock:
            self._samples = []
            self._last_sample_at = float("-inf")
            self._duplicate = None
            self._message = "Look at the camera"

    def offer(self, face_count, issue=None, encoding=None, existing=None, now=None):
        """Consider one analysed frame. Returns "accepted", "issue" or "duplicate"."""
        now = time.monotonic() if now is None else now
        with self._lock:
            if face_count == 0:
                self._message = "Look at the camera"
                return "issue"
            if face_count > 1:
                self._message = "Only one person should be in view"
                return "issue"
            if issue:
                self._message = issue
                return "issue"
            encoding = np.asarray(encoding, dtype=np.float64)
            if self._samples and np.linalg.norm(self._samples[0] - encoding) > ENROLL_MAX_SPREAD:
                self._samples = []
                self._duplicate = None
                self._last_sample_at = float("-inf")
            if existing is not None and existing.status == "known":
                self._duplicate = existing.name
            if self._duplicate:
                self._message = f"This face is already registered as {self._duplicate}"
                return "duplicate"
            if len(self._samples) >= ENROLL_TARGET_SAMPLES:
                self._message = "All samples captured. You can register now."
                return "accepted"
            if now - self._last_sample_at < ENROLL_MIN_INTERVAL:
                return "accepted"
            if self._samples and min(np.linalg.norm(s - encoding) for s in self._samples) < ENROLL_MIN_VARIATION:
                self._message = ENROLL_PROMPTS[len(self._samples)]
                return "accepted"
            self._samples.append(encoding)
            self._last_sample_at = now
            count = len(self._samples)
            self._message = ("All samples captured. You can register now." if count >= ENROLL_TARGET_SAMPLES
                             else ENROLL_PROMPTS[count])
            return "accepted"

    def samples(self):
        with self._lock:
            return [s.copy() for s in self._samples]

    def status(self):
        with self._lock:
            count = len(self._samples)
            return {
                "samples": count,
                "target": ENROLL_TARGET_SAMPLES,
                "minimum": ENROLL_MIN_SAMPLES,
                "ready": count >= ENROLL_MIN_SAMPLES and not self._duplicate,
                "duplicate": self._duplicate,
                "message": self._message,
            }


def make_registration_processor(gallery, enrollment):
    def process(frame):
        rgb, locations = detect_faces(frame)
        if len(locations) != 1:
            enrollment.offer(len(locations))
            return [Annotation(loc, "One person only", AMBER) for loc in locations]
        location = locations[0]
        issue = quality_issue(frame, location)
        if issue:
            enrollment.offer(1, issue=issue)
            return [Annotation(location, "Adjusting...", AMBER)]
        encoding = encode_faces(rgb, [location], jitters=ENROLL_JITTERS)[0]
        result = enrollment.offer(1, encoding=encoding, existing=gallery.match(encoding))
        if result == "duplicate":
            return [Annotation(location, "Already registered", RED)]
        captured = enrollment.status()["samples"]
        return [Annotation(location, f"Captured {captured}/{ENROLL_TARGET_SAMPLES}", GREEN)]

    return process


# ---------------------------------------------------------------- sessions

class SessionRegistry:
    """Maps a browser session token to its KioskState/Enrollment, expiring idle ones."""

    def __init__(self, factory, ttl_seconds=3600):
        self._factory = factory
        self._ttl = ttl_seconds
        self._lock = threading.Lock()
        self._items = {}

    def get(self, token, create=True):
        now = time.monotonic()
        with self._lock:
            for key, (_, used) in list(self._items.items()):
                if now - used > self._ttl:
                    del self._items[key]
            if token in self._items:
                item = self._items[token][0]
            elif create:
                item = self._factory()
            else:
                return None
            self._items[token] = (item, now)
            return item

    def discard(self, token):
        with self._lock:
            self._items.pop(token, None)

    def clear(self):
        with self._lock:
            self._items.clear()
