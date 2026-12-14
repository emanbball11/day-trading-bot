import json
from datetime import datetime
from zoneinfo import ZoneInfo

from bot import grade

ET = ZoneInfo("America/New_York")


def bars(rows, start="2026-12-11T14:50:00Z"):
    """rows of (open, high, low, close), 5 minutes apart."""
    t0 = datetime.fromisoformat(start.replace("Z", "+00:00"))
    out = []
    for n, (o, h, l, c) in enumerate(rows):
        t = t0.timestamp() + 300 * n
        out.append({"t": datetime.fromtimestamp(t, tz=ZoneInfo("UTC")).isoformat().replace("+00:00", "Z"),
                    "o": o, "h": h, "l": l, "c": c})
    return out


START = datetime(2026, 12, 11, 9, 50, tzinfo=ET)
END = datetime(2026, 12, 11, 15, 45, tzinfo=ET)


def test_limit_fill_then_target():
    b = bars([(101, 101.5, 99.9, 100.5), (100.5, 103, 100.2, 102.8)])
    g = grade.replay(b, START, 100.0, 99.0, 102.0, END)
    assert g["outcome"] == "target" and g["r"] == 2.0 and g["fill"] == 100.0


def test_stop_wins_when_bar_hits_both():
    b = bars([(100, 100, 99.5, 99.8), (99.8, 103, 98.5, 101)])
    g = grade.replay(b, START, None, 99.0, 102.0, END)
    assert g["outcome"] == "stop" and g["r"] == -1.0


def test_no_fill_inside_ttl_but_later():
    b = bars([(101, 102, 100.5, 101.5), (101.5, 102, 100.6, 101), (101, 101, 99.8, 100.5), (100.5, 103, 100.4, 103)])
    g = grade.replay(b, START, 100.0, 99.0, 102.0, END, fill_minutes=10)
    assert g["outcome"] == "no_fill"
    later = grade.replay(b, START, 100.0, 99.0, 102.0, END, fill_minutes=None)
    assert later["outcome"] == "target"
    assert "would not have filled" in grade._idea_verdict(False, g, later)


def test_time_exit_at_closeout_and_after_hours_ignored():
    b = bars([(100, 100.5, 99.6, 100.2)] * 3)
    b += bars([(100, 120, 99, 119)], start="2026-12-11T21:30:00Z")  # after hours: ignored
    g = grade.replay(b, START, None, 99.0, 102.0, END)
    assert g["outcome"] == "time_exit" and g["max_r"] == 0.5


def test_verdicts():
    assert grade._idea_verdict(False, {"outcome": "target", "r": 2.8}, None).startswith("MISSED WIN")
    assert grade._idea_verdict(False, {"outcome": "stop", "r": -1.0}, None).startswith("good rejection")
    assert "early" in grade._trade_verdict(1.0, 1.5)


def test_rollup(tmp_path, monkeypatch):
    monkeypatch.setattr(grade, "REVIEWS", tmp_path)
    g = {"date": "2026-12-11", "trades": [],
         "ideas": [{"approved": False, "reasons": ["conviction 4 below 6"], "conviction": 4,
                    "result": {"outcome": "target", "r": 2.0}},
                   {"approved": False, "reasons": ["conviction 3 below 6"], "conviction": 3,
                    "result": {"outcome": "stop", "r": -1.0}}],
         "candidates": [{"became_idea": True, "result": {"outcome": "target", "r": 2.0, "max_r": 2.0}},
                        {"became_idea": False, "result": {"outcome": "stop", "r": -1.0, "max_r": 0.2}}]}
    (tmp_path / "grades-2026-12-11.json").write_text(json.dumps(g))
    r = grade.rollup()
    assert r["rejections_by_reason"]["conviction N below N"] == {"n": 2, "avg_r": 0.5, "would_have_won": 1}
    assert r["agents_vs_screen"]["became_idea"]["avg_r"] == 2.0
    assert r["totals"]["rejected_that_would_have_won"] == 1


def test_lessons_seed_exists():
    from bot import lessons
    assert lessons.SEED.exists() and "## Lessons" in lessons.SEED.read_text()
