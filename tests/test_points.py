import json
from datetime import datetime
from pathlib import Path

import pytest

from placement_agent import points
from placement_agent.models import IST, Point
from placement_agent.store import Store

NOW = datetime(2026, 10, 2, 10, 0, tzinfo=IST)
FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "sample_points.json"


def bank(*pts):
    store = Store()
    points.import_points(store, list(pts), NOW)
    return store


def statuses(store, point_id):
    return [(e["type"], json.loads(e["detail"]).get("from")) for e in store.point_events(point_id)]


def test_fixture_loads_with_its_statuses():
    store = Store()
    counts = points.import_points(store, points.load_points_file(FIXTURE), NOW)
    assert counts == {"added": 8, "revised": 0, "unchanged": 0}
    assert {p.id for p in points.verified_points(store)} == {"W1", "W2", "P1", "P2", "R1"}
    assert store.get_point("W3").note == "Certificate says 8 weeks, not 10."


def test_full_cycle_draft_sent_refuted_corrected_verified_and_every_change_logged():
    store = bank(Point("P1", "Projects", "Ran 3 A/B tests."))
    points.mark_sent(store, "P1", NOW)
    points.mark_refuted(store, "P1", NOW, "Only 2 tests in the report.")
    assert store.get_point("P1").status == "refuted"

    points.revise(store, "P1", NOW, "Ran 2 A/B tests.")
    corrected = store.get_point("P1")
    assert (corrected.status, corrected.text) == ("draft", "Ran 2 A/B tests.")
    assert corrected.note == "Only 2 tests in the report."  # kept until the next verdict

    points.mark_sent(store, "P1", NOW)
    points.mark_verified(store, "P1", NOW, "Matches the report.")
    assert store.get_point("P1").status == "verified"
    assert statuses(store, "P1") == [
        ("point:draft", None), ("point:sent", "draft"), ("point:refuted", "sent"),
        ("point:draft", "refuted"), ("point:sent", "draft"), ("point:verified", "sent")]


MOVES = {"sent": lambda s, i: points.mark_sent(s, i, NOW),
         "verified": lambda s, i: points.mark_verified(s, i, NOW),
         "refuted": lambda s, i: points.mark_refuted(s, i, NOW, "wrong")}


@pytest.mark.parametrize("start, target", [
    ("draft", "verified"), ("draft", "refuted"), ("verified", "sent"), ("refuted", "verified"),
    ("refuted", "sent"), ("sent", "sent")])
def test_status_cannot_skip_a_step(start, target):
    store = bank(Point("X", "Projects", "Did a thing.", status=start))
    with pytest.raises(points.TransitionError):
        MOVES[target](store, "X")
    assert store.get_point("X").status == start


def test_refuting_needs_a_note():
    store = bank(Point("X", "Projects", "Did a thing.", status="sent"))
    with pytest.raises(ValueError):
        points.mark_refuted(store, "X", NOW, "  ")


def test_rewording_a_verified_point_sends_it_back_to_draft():
    store = bank(Point("X", "Projects", "Cut load time by 40%.", status="verified"))
    points.revise(store, "X", NOW, "Cut load time by 45%.")
    assert store.get_point("X").status == "draft"
    assert points.verified_points(store) == []


def test_reimport_keeps_bank_status_and_revises_changed_text():
    store = bank(Point("A", "Projects", "Same text.", status="draft"),
                 Point("B", "Projects", "Old text.", status="draft"))
    points.mark_sent(store, "A", NOW)
    points.mark_sent(store, "B", NOW)
    counts = points.import_points(store, [Point("A", "Projects", "Same text.", status="verified"),
                                          Point("B", "Projects", "New text.", status="verified")], NOW)
    assert counts == {"added": 0, "revised": 1, "unchanged": 1}
    assert store.get_point("A").status == "sent"  # the file cannot promote a point already in the bank
    assert (store.get_point("B").status, store.get_point("B").text) == ("draft", "New text.")


def test_unknown_status_in_file_is_rejected(tmp_path):
    path = tmp_path / "points.json"
    path.write_text(json.dumps([{"id": "X", "section": "Projects", "text": "t", "status": "approved"}]))
    with pytest.raises(ValueError):
        points.load_points_file(path)
