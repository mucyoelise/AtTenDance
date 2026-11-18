import numpy as np

from conftest import add_person, fake_encoding
from myfunctions import known_people, who_is_this


def test_closest_match_wins_over_first_match():
    target = np.zeros(128)
    near = np.full(128, 0.02)   # distance ~0.23
    nearer = np.full(128, 0.01)  # distance ~0.11
    # Both are within tolerance; the old code returned whichever came first.
    known, person_id, name = who_is_this([1, 2], ["Far", "Near"], np.array([near, nearer]), target)
    assert (known, person_id, name) == (True, 2, "Near")


def test_no_match_beyond_tolerance():
    far = np.full(128, 0.1)  # distance ~1.13
    assert who_is_this([1], ["X"], np.array([far]), np.zeros(128)) == (False, None, "Unknown")


def test_no_registered_people():
    assert who_is_this([], [], np.empty((0, 128)), np.zeros(128)) == (False, None, "Unknown")


def test_known_people_loads_names_and_encodings(db):
    enc = fake_encoding(10)
    add_person(db, "Elise", "Mucyo", "0781234567", enc)
    ids, names, faces = known_people()
    assert names == ["Mucyo Elise"]
    np.testing.assert_array_equal(faces[0], enc)
    assert who_is_this(ids, names, faces, enc) == (True, ids[0], "Mucyo Elise")


def test_known_people_skips_corrupt_rows(db):
    add_person(db, "Good", "Row", None, fake_encoding(11))
    db.execute("INSERT INTO people (first_name, last_name, face_encoding) VALUES ('Bad', 'Row', ?)", b"\x00" * 7)
    ids, names, faces = known_people()
    assert names == ["Row Good"]
    assert faces.shape == (1, 128)
