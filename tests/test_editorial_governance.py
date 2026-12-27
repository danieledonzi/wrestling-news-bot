from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from scripts import daily_report_email
from tools.ops import owtv_watchdog, send_special_events_report


def test_collect_only_never_reads_or_sends_mail(tmp_path):
    artifact = tmp_path / "evidence.json"
    artifact.write_text("{}")
    with patch.object(daily_report_email, "load_config", side_effect=AssertionError), patch.object(
            daily_report_email, "send_message", side_effect=AssertionError), patch.object(
            daily_report_email, "build_message", side_effect=AssertionError):
        assert daily_report_email.main(["--collect-only", "--output-dir", str(tmp_path)],
            root=tmp_path, bundle=lambda *_: ("diagnostics", [artifact])) == 0
    assert list(tmp_path.iterdir()) == [artifact]


def test_calendar_collector_keeps_both_diagnostics_but_no_email(tmp_path, monkeypatch):
    artifact = tmp_path / "special_events_wikipedia_schedule_layer_test.md"
    artifact.write_text("test")
    monkeypatch.setattr(send_special_events_report, "REPORT_DIR", tmp_path)
    monkeypatch.setattr(send_special_events_report, "coverage_summary", lambda: [])
    calls = []
    monkeypatch.setattr(send_special_events_report, "run_cmd", lambda c: calls.append(c) or "ok")
    with patch.object(send_special_events_report, "send_mail", side_effect=AssertionError):
        assert send_special_events_report.main(["--collect-only"]) == 0
    assert len(calls) == 2
    assert "tools/special_events_wikipedia_schedule_layer.py" in calls[0]
    assert "tools/special_events_registry_apply.py" in calls[1]


def test_critical_gate_immediate_and_persistent():
    t = datetime(2026, 12, 27, tzinfo=timezone.utc)
    issues = {"wordpress": "down", "bob": "temporary", "report_assurance:missing:test": "missing"}
    critical, seen = owtv_watchdog.critical_issues(issues, {}, t)
    assert set(critical) == {"wordpress", "report_assurance:missing:test"}
    assert set(seen) == set(issues)
    critical, seen = owtv_watchdog.critical_issues(issues, {"first_seen": seen}, t + timedelta(minutes=75))
    assert set(critical) == set(issues)
    critical, seen = owtv_watchdog.critical_issues({}, {"first_seen": seen}, t + timedelta(minutes=80))
    assert critical == seen == {}


def test_transient_condition_does_not_inherit_prior_incident():
    t = datetime(2026, 12, 27, tzinfo=timezone.utc)
    critical, seen = owtv_watchdog.critical_issues({"publisher_handoff": "error"}, {}, t)
    assert not critical
    critical, seen = owtv_watchdog.critical_issues({}, {"first_seen": seen}, t + timedelta(minutes=5))
    assert not seen
    critical, _ = owtv_watchdog.critical_issues({"publisher_handoff": "error"}, {"first_seen": seen}, t + timedelta(hours=2))
    assert not critical
