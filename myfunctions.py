import logging
from datetime import datetime

import cv2
import face_recognition
import numpy as np
from flask import render_template

from database import ENCODING_LENGTH, decode_face, get_db

log = logging.getLogger(__name__)

# Maximum face distance accepted as a match (face_recognition's default is 0.6;
# lower is stricter).
MATCH_TOLERANCE = 0.45


class VideoCamera(object):
    def __init__(self, processor=None):
        self.video = cv2.VideoCapture(0)
        self.processor = processor
        self.closed = False

    def close(self):
        if not self.closed:
            self.video.release()
            self.closed = True

    def frames(self):
        try:
            while True:
                frame = self.get_frame()
                if frame is None:
                    break
                yield (b'--frame\r\nContent-Type: image/jpeg\r\n\r\n' + frame + b'\r\n')
        finally:
            self.close()

    def get_frame(self):
        success, frame = self.video.read()
        if not success:
            return None
        if self.processor:
            self.processor(frame)

        ret, jpeg = cv2.imencode('.jpg', frame)
        return jpeg.tobytes() if ret else None


def recognize(frame):
    """Mark attendance for recognized faces in a frame and label them. Returns True if anyone was recognized."""
    ids, names, encoded_faces = known_people()
    attendance_received = False

    # Encode faces from a quarter-size copy of the webcam frame.
    small = cv2.resize(frame, (0, 0), None, 0.25, 0.25)
    small = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)
    locations = face_recognition.face_locations(small)
    encodings = face_recognition.face_encodings(small, locations)

    for encoding, (top, right, bottom, left) in zip(encodings, locations):
        top, right, bottom, left = top * 4, right * 4, bottom * 4, left * 4
        known, person_id, name = who_is_this(ids, names, encoded_faces, encoding)

        if known:
            attendance_received = True
            now = datetime.now()
            # The UNIQUE(person_id, date) constraint makes repeated frames idempotent.
            get_db().execute(
                "INSERT OR IGNORE INTO attendance (person_id, date, time) VALUES (?, ?, ?)",
                person_id, now.date().isoformat(), now.strftime("%H:%M:%S"),
            )

        # Label the face; unrecognized faces are shown as "Unknown".
        cv2.rectangle(frame, (left, top), (right, bottom), (0, 255, 0), 2)
        cv2.rectangle(frame, (left, bottom - 35), (right, bottom), (0, 255, 0), cv2.FILLED)
        cv2.putText(frame, name.upper(), (left + 6, bottom - 6), cv2.FONT_HERSHEY_COMPLEX, 1, (255, 255, 255), 2)

    return attendance_received


def known_people():
    """Return (ids, display names, encodings matrix) for every registered person."""
    ids, names, encodings = [], [], []
    for row in get_db().execute("SELECT id, first_name, last_name, face_encoding FROM people"):
        try:
            encodings.append(decode_face(row["face_encoding"]))
        except ValueError:
            log.warning("Skipping person %s: stored face encoding is invalid", row["id"])
            continue
        ids.append(row["id"])
        names.append(f"{row['last_name']} {row['first_name']}")
    matrix = np.array(encodings) if encodings else np.empty((0, ENCODING_LENGTH))
    return ids, names, matrix


def who_is_this(ids, names, known_faces, target_face, tolerance=MATCH_TOLERANCE):
    """Return (known, person_id, name) for the closest registered face within tolerance."""
    if len(ids) == 0:
        return (False, None, "Unknown")
    distances = face_recognition.face_distance(known_faces, target_face)
    best = int(np.argmin(distances))
    if distances[best] <= tolerance:
        return (True, ids[best], names[best])
    return (False, None, "Unknown")


def apology(message, code=400):
    """Render message as an apology to user."""
    return render_template("apology.html", top=code, bottom=message), code
