from pathlib import Path

import pytest

from placement_agent.__main__ import main

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def test_tailor_prints_bullets_and_report_from_verified_points_only(capsys):
    main(["tailor", "--jd", str(FIXTURES / "sample_jd.txt"), "--points", str(FIXTURES / "sample_points.json"),
          "--no-llm", "--count", "3"])
    out = capsys.readouterr().out
    assert "Tailored bullets (3):" in out and "Report:" in out
    assert "4 point(s) not verified yet, so not used." in out
    for unverified in ("91% accuracy", "3,000 monthly orders", "10-week"):  # draft, sent, refuted
        assert unverified not in out


def test_tailor_needs_a_jd():
    with pytest.raises(SystemExit):
        main(["tailor", "--points", str(FIXTURES / "sample_points.json")])


def test_verify_preview_prints_the_request_and_records_nothing(capsys, tmp_path):
    db = tmp_path / "agent.db"
    main(["verify", "--points", str(FIXTURES / "sample_points.json"), "--db", str(db)])
    out = capsys.readouterr().out
    assert "Subject: Request to verify CV points" in out and "[P5] Projects" in out
    assert "Held back, no proof reference: P3" in out and "Already waiting on a coordinator: P4" in out

    from placement_agent.store import Store
    store = Store(db)
    assert store.get_point("P5").status == "draft"
    assert [e["type"] for e in store.events() if e["type"].startswith("verify:")] == []
