from datetime import datetime
import json
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from agents import massy, simone
from modules.report_assurance import PREFIX, coverage, notification_delta
from modules.event_calendar_reconciliation import reconcile_candidates


ROME = ZoneInfo("Europe/Rome")
DAY = "2026-12-19"
KEY = "special_event_aew_worlds_end_2026_main_2026_12_19"
RINGSIDE = {
    "source": "ringsidenews",
    "title": "AEW Worlds End Results, Highlights and Key Moments for December 19, 2026",
    "url": "https://www.ringsidenews.com/aew-worlds-end-results-highlights-key-moments-december-19-2026",
    "published": "Sat, 19 Dec 2026 23:01:00 +0000",
}
EVENT = {
    "key": "aew_worlds_end_2026", "promotion": "AEW", "event_type": "PPV",
    "event_name": "Worlds End", "aliases": ["AEW Worlds End", "World's End"],
    "status": "expected", "coverage_policy": "await_manual_confirmation", "nights": [],
}
NIGHT = {"night_key": "aew_worlds_end_2026_main", "date_local": DAY, "enabled": True}


def clock(hour, minute=0):
    return datetime(2026, 12, 20, hour, minute, tzinfo=ROME)


def fallback(source):
    return {**RINGSIDE, "source": source, "url": f"https://www.{source}.com/aew-worlds-end-results-2026-12-19"}


@pytest.fixture
def newsroom(tmp_path, monkeypatch):
    state = {"now": clock(0, 11), "calendar": {"events": [EVENT]}}
    for field in ("PENDING_REPORTS", "REPORTS_CONFIG", "REPORT_STATUS_FILE", "SIMONE_REPORT_HISTORY_FILE",
                  "REPORT_REGISTRY_FILE", "MANUAL_RUNS_FILE", "SIMONE_EXPECTED_EVENTS_FILE",
                  "ARTIFACT_EXPECTED_EVENTS_FILE", "SIMONE_DECISIONS_FILE", "ARTIFACT_SIMONE_FILE",
                  "CALENDAR_ACTIVATION_FILE"):
        monkeypatch.setattr(simone, field, tmp_path / (field.lower() + ".json"))
    monkeypatch.setattr(simone, "local_now", lambda: state["now"])
    monkeypatch.setattr(simone, "load_effective_registry", lambda: (state["calendar"], {}))
    simone.write_json(simone.CALENDAR_ACTIVATION_FILE, {"first_event_date": DAY})
    return state


def run(*sources):
    return simone.run_simone({"report_candidates": list(sources)})


def pending():
    return json.loads(simone.PENDING_REPORTS.read_text())["reports"]


def test_worlds_end_replays_after_restart_without_feed_or_calendar(newsroom):
    first = run(RINGSIDE)
    assert not first["ready_reports"]
    assert pending()[0]["report_key"] == KEY
    assert pending()[0]["calendar_evidence"]["date_authority"] == "editorial_date"
    assert pending()[0]["canonical_source_locked"]
    newsroom["calendar"] = {"events": []}
    newsroom["now"] = clock(6, 29)
    assert not run()["ready_reports"]
    newsroom["now"] = clock(6, 30)
    second = run()
    assert [row["report_key"] for row in second["ready_reports"]] == [KEY]
    assert second["ready_reports"][0]["source_url"] == RINGSIDE["url"]


def test_later_confirmation_and_published_worlds_end(newsroom):
    run(RINGSIDE)
    newsroom["calendar"] = {"events": [{**EVENT, "status": "confirmed", "nights": [NIGHT]}]}
    newsroom["now"] = clock(7)
    assert [row["report_key"] for row in run()["ready_reports"]] == [KEY]
    simone.write_json(simone.SIMONE_REPORT_HISTORY_FILE, {KEY: {
        "report_key": KEY, "event_key": EVENT["key"], "night_key": NIGHT["night_key"],
        "source_url": RINGSIDE["url"], "source_title": RINGSIDE["title"], "wp_post_id": 17482,
        "report_completion": {"version": "totem-r01-completion-v1", "report_key": KEY, "date": DAY},
    }})
    result = run(fallback("wrestleview"), RINGSIDE)
    assert not result["ready_reports"]
    assert result["special_already_published"][0]["report_key"] == KEY


def test_confirmed_coverage_goes_from_missing_to_ready(newsroom):
    newsroom["calendar"] = {"events": [{**EVENT, "status": "confirmed", "nights": [NIGHT]}]}
    newsroom["now"] = clock(7)
    assert run()["special_missing"][0]["report_key"] == KEY
    assert run(RINGSIDE)["special_ready"][0]["report_key"] == KEY


@pytest.mark.parametrize("calendar_status,day,decision", [
    ("confirmed", "2026-12-18", "calendar_date_conflict"),
    ("cancelled", DAY, "calendar_excluded"),
    ("postponed", DAY, "calendar_excluded"),
])
def test_conflicting_update_preserves_lock_without_publication(newsroom, calendar_status, day, decision):
    run(RINGSIDE)
    newsroom["now"] = clock(9)
    newsroom["calendar"] = {"events": [{**EVENT, "status": calendar_status,
                                       "nights": [{**NIGHT, "date_local": day}]}]}
    result = run(fallback("wrestleview"))
    assert not result["ready_reports"]
    assert pending()[0]["canonical_source_locked"]
    assert decision in {row["decision"] for row in result["calendar_reconciliation"]["observations"]}
    newsroom["calendar"] = {"events": [EVENT]}
    assert run()["ready_reports"][0]["source_url"] == RINGSIDE["url"]


def test_two_independent_reporting_sources_and_calendar_alias_adoption(newsroom):
    newsroom["calendar"] = {"events": []}
    new = {**RINGSIDE, "title": "AEW Winter Storm PPV Results December 19, 2026",
           "url": "https://www.ringsidenews.com/aew-winter-storm-ppv-results-2026-12-19"}
    second = {**fallback("wrestleview"), "title": "AEW Winter Storm Results December 19, 2026",
              "url": "https://www.wrestleview.com/aew-winter-storm-results-2026-12-19"}
    assert not run(new)["ready_reports"]
    assert not pending()
    result = run(new, second)
    assert result["calendar_reconciliation"]["metrics"]["dynamic_validated"] == 1
    key = pending()[0]["report_key"]
    newsroom["calendar"] = {"events": [{**EVENT, "key": "aew_canonical_storm_2026",
        "event_name": "Winter Storm", "aliases": ["Winter Storm PPV"], "status": "confirmed",
        "nights": [{**NIGHT, "night_key": "aew_canonical_storm_2026_main"}]}]}
    newsroom["now"] = clock(9)
    result = run()
    assert [row["report_key"] for row in result["ready_reports"]] == [key]
    assert len(pending()) == 1


def test_source_deadlines_and_existing_source_lock(newsroom):
    newsroom["now"] = clock(8, 29)
    assert not run(fallback("wrestlinginc"), fallback("wrestleview"))["ready_reports"]
    assert not pending()
    newsroom["now"] = clock(8, 30)
    assert run(fallback("wrestlinginc"), fallback("wrestleview"))["ready_reports"][0]["source"] == "wrestleview"
    newsroom["now"] = clock(9)
    assert run(RINGSIDE)["ready_reports"][0]["source"] == "wrestleview"


def test_multinight_uses_distinct_nights_and_dates(newsroom):
    event = {**EVENT, "status": "confirmed", "nights": [
        {**NIGHT, "night_key": "aew_worlds_end_2026_night_1", "date_local": "2026-12-18",
         "aliases": ["AEW Worlds End Night 1"]},
        {**NIGHT, "night_key": "aew_worlds_end_2026_night_2", "aliases": ["AEW Worlds End Night 2"]},
    ]}
    rows = reconcile_candidates([
        {**RINGSIDE, "title": "AEW Worlds End Night 1 Results December 18, 2026",
         "url": "https://www.ringsidenews.com/aew-worlds-end-night-1-results-2026-12-18"},
        {**RINGSIDE, "title": "AEW Worlds End Night 2 Results December 19, 2026"},
    ], {"events": [event]}, clock(9).date())
    assert {row["night_key"] for row in rows} == {
        "aew_worlds_end_2026_night_1", "aew_worlds_end_2026_night_2",
    }


def test_massys_routing_rejects_news_and_preserves_weekly():
    news = {**RINGSIDE, "title": "What AEW Worlds End Results Mean For Darby Allin",
            "url": "https://www.ringsidenews.com/what-worlds-end-results-mean"}
    weekly = {**RINGSIDE, "title": "AEW Dynamite and Collision Results December 19, 2026",
              "url": "https://www.ringsidenews.com/aew-dynamite-and-collision-results-2026-12-19"}
    assert massy.report_hint(dict(RINGSIDE), {"events": [EVENT]})[1] == "special_event_reconciliation_candidate"
    assert not reconcile_candidates([news, weekly], {"events": [EVENT]}, clock(9).date())
    assert simone.combined_aew_results(weekly)


def test_cutoff_and_owner_retirement(newsroom):
    simone.write_json(simone.CALENDAR_ACTIVATION_FILE, {"first_event_date": "2026-12-20"})
    newsroom["now"] = clock(9)
    assert not run(RINGSIDE)["ready_reports"]
    assert not pending()
    simone.write_json(simone.CALENDAR_ACTIVATION_FILE, {"first_event_date": DAY})
    simone.write_json(simone.PENDING_REPORTS, {"reports": [{
        "report_key": KEY, "report_type": "special_event", "date_local": DAY,
        "status": simone.OWNER_RETIRED_STATUS, "source_url": RINGSIDE["url"],
    }]})
    assert not run(RINGSIDE)["ready_reports"]
    assert pending()[0]["status"] == simone.OWNER_RETIRED_STATUS


def test_watchdog_due_notifications_and_publication_resolution():
    snapshot = {"calendar_reconciliation": {"activation_date": DAY},
                "expected_special_events": [{"report_key": KEY, "event_name": "Worlds End", "date": DAY}]}
    key = PREFIX + KEY
    def check(at, history=None, reservation=None, latest=None):
        return coverage(snapshot, {"reports": [reservation] if reservation else []}, history or {},
                        {}, latest or {}, {}, at)[KEY]
    assert check(clock(8, 59))["status"] == "attesa legittima"
    assert check(clock(9))["status"] == "fonte assente"
    assert not check(clock(9, 59))["alert"]
    assert check(clock(10))["alert"]
    assert check(clock(10), reservation={"report_key": KEY, "status": "invalid_canonical_identity",
                                         "source_url": RINGSIDE["url"]})["status"] == "fonte trovata, identità da verificare"
    assert check(clock(10), latest={"results": [{"report_key": KEY, "status": "wp_not_ready"}]})["status"] == "errore infrastrutturale"
    assert check(clock(10), latest={"results": [{"report_key": KEY, "status": "deferred_model_contract"}]})["status"] == "report bloccato dal publisher"
    assert notification_delta({key: "absent"}, {}, None, clock(10)) == ({key}, set(), False)
    assert notification_delta({key: "absent"}, {key: "absent"}, clock(10), clock(17)) == (set(), set(), False)
    assert not check(clock(10, 5), {KEY: {"wp_post_id": 17482}})["alert"]
    assert notification_delta({}, {key: "absent"}, clock(10), clock(10, 5)) == (set(), {key}, False)


def test_published_night_one_does_not_close_night_two():
    report = {"event_key": "wwe_two_nights_2026", "night_key": "wwe_two_nights_2026_night_2",
              "report_key": "special_event_wwe_two_nights_2026_night_2_2026_12_19", "date": DAY}
    previous = {"event_key": report["event_key"], "night_key": "wwe_two_nights_2026_night_1",
                "source_url": "https://www.ringsidenews.com/wwe-two-nights-night-one-results",
                "status": "published", "wp_post_id": 17000}
    assert not simone.report_already_published(report, {}, {"items": [previous]}, [])


def test_wrong_night_designation_does_not_match_another_night():
    event = {**EVENT, "status": "confirmed", "nights": [
        {**NIGHT, "night_key": "aew_worlds_end_2026_night_1", "date_local": "2026-12-18",
         "aliases": ["AEW Worlds End Night 1"]},
        {**NIGHT, "night_key": "aew_worlds_end_2026_night_2", "aliases": ["AEW Worlds End Night 2"]},
    ]}
    rows = reconcile_candidates([
        {**RINGSIDE, "title": "AEW Worlds End Night 1 Results December 19, 2026"},
    ], {"events": [event]}, clock(9).date())
    assert rows[0]["decision"] == "calendar_date_conflict"


def test_calendar_refresh_cannot_revive_cancelled_event():
    from modules.simone_report_integrity import build_effective_registry

    calendar, diagnostics = build_effective_registry({"events": [{**EVENT, "status": "cancelled"}]}, [
        {"promotion": "AEW", "event_name": "Worlds End", "dates": [DAY]},
    ])
    assert calendar["events"][0]["status"] == "cancelled"
    assert diagnostics["skipped"][0]["reason"] == "curated_event_suspended"


def test_feed_metadata_edit_does_not_invalidate_locked_source(newsroom):
    run(RINGSIDE)
    newsroom["now"] = clock(7)
    edited = {**RINGSIDE, "title": "AEW World's End Results December 19, 2026",
              "published": "Sun, 20 Dec 2026 00:01:00 +0000"}
    result = run(edited)
    assert [row["report_key"] for row in result["ready_reports"]] == [KEY]
    assert pending()[0]["source_title"] == RINGSIDE["title"]
    assert pending()[0]["source_url"] == RINGSIDE["url"]


def test_expired_alert_resolves_on_late_authoritative_evidence():
    from modules.report_assurance import closed_report_keys, retained_report_issues

    previous = {PREFIX + KEY: "Report mancante"}
    later = datetime(2026, 12, 25, 10, 0, tzinfo=ROME)
    snapshot = {"calendar_reconciliation": {"activation_date": DAY},
                "expected_special_events": [{"report_key": KEY, "date": DAY}]}
    assert coverage(snapshot, {}, {}, {}, {}, {}, later) == {}
    assert retained_report_issues(previous, {}, set()) == previous
    late_history = {KEY: {"wp_post_id": 17482}}
    assert not retained_report_issues(previous, {}, closed_report_keys(late_history, {}, snapshot, {}))
    retired = {"reports": [{"report_key": KEY, "status": simone.OWNER_RETIRED_STATUS}]}
    assert not retained_report_issues(previous, {}, closed_report_keys({}, {}, snapshot, retired))
    calendar = {"events": [{**EVENT, "status": "cancelled", "nights": [NIGHT]}]}
    assert not retained_report_issues(previous, {}, closed_report_keys({}, {}, snapshot, {}, calendar))


def test_shared_calendar_alias_resolves_by_source_date(newsroom):
    first = {"key": "wwe_snme_december_19", "event_name": "Saturday Night's Main Event",
             "promotion": "WWE", "aliases": ["SNME"], "status": "confirmed",
             "nights": [{"night_key": "wwe_snme_december_19_main", "date_local": DAY}]}
    second = {**first, "key": "wwe_snme_december_20",
              "nights": [{"night_key": "wwe_snme_december_20_main", "date_local": "2026-12-20"}]}
    newsroom["calendar"] = {"events": [first, second]}
    newsroom["now"] = clock(7)
    source = {**RINGSIDE, "title": "WWE SNME Results December 19, 2026",
              "url": "https://www.ringsidenews.com/wwe-snme-results-2026-12-19"}
    result = run(source)
    assert [row["report_key"] for row in result["ready_reports"]] == [
        "special_event_wwe_snme_december_19_main_2026_12_19",
    ]
    assert result["calendar_reconciliation"]["observations"][0]["decision"] == "calendar_confirmed"


@pytest.mark.parametrize("conflict_first", [True, False])
def test_bad_night_headline_does_not_disqualify_another_source(newsroom, conflict_first):
    event = {**EVENT, "status": "confirmed", "nights": [
        {**NIGHT, "night_key": "aew_worlds_end_2026_night_1", "date_local": "2026-12-18",
         "aliases": ["AEW Worlds End Night 1"]},
        {**NIGHT, "night_key": "aew_worlds_end_2026_night_2", "aliases": ["AEW Worlds End Night 2"]},
    ]}
    newsroom["calendar"] = {"events": [event]}
    newsroom["now"] = clock(10)
    bad = {**RINGSIDE, "title": "AEW Worlds End Night 1 Results December 19, 2026"}
    good = {**fallback("wrestleview"), "title": "AEW Worlds End Night 2 Results December 19, 2026"}
    candidates = [bad, good] if conflict_first else [good, bad]
    result = run(*candidates)
    expected_key = "special_event_aew_worlds_end_2026_night_2_2026_12_19"
    assert [(row["report_key"], row["source_url"]) for row in result["ready_reports"]] == [(expected_key, good["url"])]
    snapshot = result["calendar_reconciliation"]
    conflict = next(row for row in snapshot["observations"] if row["decision"] == "calendar_date_conflict")
    assert conflict["source"]["url"] == bad["url"]
    assert conflict["related_report_key"] == expected_key
    health = coverage(result, {"reports": pending()}, {expected_key: {"wp_post_id": 17482}},
                      {}, {}, newsroom["calendar"], clock(10))
    assert health[expected_key]["status"] == "pubblicato"
    assert not any(row["alert"] for row in health.values())


def test_curated_cancellation_overrides_stale_calendar_on_refresh_failure(tmp_path, monkeypatch):
    from modules import simone_report_integrity as integrity

    seed = tmp_path / "static.json"
    cached = tmp_path / "effective.json"
    simone.write_json(seed, {"events": [{**EVENT, "status": "cancelled"}]})
    simone.write_json(cached, {"refreshed_at_utc": "2026-12-18T00:00:00+00:00",
                               "events": [{**EVENT, "status": "confirmed", "nights": [NIGHT]}]})
    monkeypatch.setattr(integrity, "SEED_REGISTRY", seed)
    monkeypatch.setattr(integrity, "EFFECTIVE_REGISTRY", cached)
    monkeypatch.setattr(integrity, "_schedule_files", lambda: [])

    def unavailable():
        raise OSError("offline fixture")

    monkeypatch.setattr(integrity, "_generate_schedule_artifact", unavailable)
    effective, diagnostic = integrity.load_effective_registry(clock(10))
    assert diagnostic["refresh_status"] == "refresh_failed_using_prior_state"
    assert effective["events"][0]["status"] == "cancelled"
    assert json.loads(cached.read_text())["events"][0]["status"] == "cancelled"


def test_undated_calendar_alias_persists_when_entry_disappears(newsroom):
    event = {**EVENT, "key": "wwe_snme_december_19", "event_name": "Saturday Night's Main Event",
             "promotion": "WWE", "aliases": ["SNME"]}
    source = {**RINGSIDE, "title": "WWE SNME Results December 19, 2026",
              "url": "https://www.ringsidenews.com/wwe-snme-results-2026-12-19"}
    newsroom["calendar"] = {"events": [event]}
    run(source)
    assert "SNME" in pending()[0]["calendar_evidence"]["known_event"]["aliases"]
    newsroom["calendar"] = {"events": []}
    newsroom["now"] = clock(7)
    assert run()["ready_reports"][0]["report_key"] == "special_event_wwe_snme_december_19_main_2026_12_19"


@pytest.mark.parametrize("calendar_status", ["expected", "confirmed"])
def test_yearless_locked_date_survives_new_year_and_calendar_loss(newsroom, calendar_status):
    event = {**EVENT, "status": calendar_status,
             "nights": [{**NIGHT, "date_local": "2026-12-31"}] if calendar_status == "confirmed" else []}
    source = {**RINGSIDE, "title": "AEW Worlds End Results December 31",
              "url": "https://www.ringsidenews.com/aew-worlds-end-results-december-31",
              "published": "2026-12-31T22:30:00Z"}
    newsroom["calendar"] = {"events": [event]}
    newsroom["now"] = datetime(2026, 12, 31, 23, 45, tzinfo=ROME)
    assert not run(source)["ready_reports"]
    assert pending()[0]["date_local"] == "2026-12-31"
    newsroom["calendar"] = {"events": []}
    newsroom["now"] = datetime(2027, 1, 1, 7, 0, tzinfo=ROME)
    assert run()["ready_reports"][0]["report_key"] == "special_event_aew_worlds_end_2026_main_2026_12_31"


def test_locked_multinight_report_survives_partial_calendar_refresh(newsroom):
    first = {**NIGHT, "night_key": "aew_worlds_end_2026_night_1", "date_local": "2026-12-18",
             "aliases": ["AEW Worlds End Night 1"]}
    second = {**NIGHT, "night_key": "aew_worlds_end_2026_night_2",
              "aliases": ["AEW Worlds End Night 2"]}
    event = {**EVENT, "status": "confirmed", "nights": [first, second]}
    newsroom["calendar"] = {"events": [event]}
    run({**RINGSIDE, "title": "AEW Worlds End Night 2 Results December 19, 2026"})
    key = "special_event_aew_worlds_end_2026_night_2_2026_12_19"
    assert pending()[0]["report_key"] == key
    newsroom["calendar"] = {"events": [{**event, "nights": [first]}]}
    newsroom["now"] = clock(7)
    assert run()["ready_reports"][0]["report_key"] == key
    newsroom["calendar"] = {"events": []}
    assert run()["ready_reports"][0]["report_key"] == key


def test_locked_publish_deadline_survives_calendar_omission(newsroom):
    calendar = {"events": [{**EVENT, "status": "confirmed",
                           "nights": [{**NIGHT, "report_publish_after_local": "10:00"}]}]}
    newsroom["calendar"] = calendar
    run(RINGSIDE)
    assert pending()[0]["publish_after"] == "10:00"
    newsroom["calendar"] = {"events": []}
    newsroom["now"] = clock(7)
    assert not run()["ready_reports"]
    assert pending()[0]["publish_after"] == "10:00"
    newsroom["now"] = clock(10)
    assert run()["ready_reports"][0]["report_key"] == KEY


def test_source_keyed_alert_resolves_when_report_identity_is_established():
    from modules.report_assurance import closed_report_keys, retained_report_issues

    suffix = "ringsidenews.com/aew-worlds-end-results-highlights-key-moments-december-19-2026"
    old_key = PREFIX + "source:" + suffix
    previous = {old_key: "fonte trovata, identità da verificare"}
    earlier = {"calendar_reconciliation": {"activation_date": DAY, "observations": [{
        "event_name": "Worlds End", "observed_date": "2026-12-20",
        "source": RINGSIDE, "decision": "unverified_source_date"}]}}
    assert coverage(earlier, {}, {}, {}, {}, {}, clock(10))[old_key[len(PREFIX):]]["alert"]
    established = {"calendar_reconciliation": {"activation_date": DAY, "observations": [{
        "event_name": "Worlds End", "date": DAY, "report_key": KEY,
        "source": RINGSIDE, "decision": "editorial_date"}]}}
    assert not retained_report_issues(previous, {}, closed_report_keys({}, {}, established, {}))
    history = {KEY: {"report_key": KEY, "wp_post_id": 17482, "source_url": RINGSIDE["url"]}}
    assert not retained_report_issues(previous, {}, closed_report_keys(history, {}, {}, {}))
    assert coverage(earlier, {}, history, {}, {}, {}, clock(10)) == {}


def test_watchdog_respects_custom_locked_publication_deadline():
    snapshot = {"calendar_reconciliation": {"activation_date": DAY},
                "expected_special_events": [{"report_key": KEY, "date": DAY}]}
    row = {"report_key": KEY, "date_local": DAY, "publish_after": "11:00",
           "publish_date_local": "2026-12-20", "status": "waiting_publish_after",
           "canonical_source_locked": True, "source_url": RINGSIDE["url"]}
    outcome = coverage(snapshot, {"reports": [row]}, {}, {}, {}, {}, clock(10, 30))
    assert outcome[KEY]["status"] == "attesa legittima"
    assert not outcome[KEY]["alert"]


def test_confirmed_timestamp_only_reservation_retains_night_evidence(newsroom):
    event = {**EVENT, "status": "confirmed", "nights": [NIGHT]}
    source = {**RINGSIDE, "title": "AEW Worlds End Results",
              "url": "https://www.ringsidenews.com/aew-worlds-end-results"}
    newsroom["calendar"] = {"events": [event]}
    run(source)
    assert pending()[0]["calendar_evidence"]["confirmed_night"]["nights"][0]["date_local"] == DAY
    newsroom["calendar"] = {"events": []}
    newsroom["now"] = clock(7)
    assert run()["ready_reports"][0]["report_key"] == KEY


def test_watchdog_uses_current_calendar_deadline_with_an_earlier_snapshot():
    snapshot = {"calendar_reconciliation": {"activation_date": DAY},
                "expected_special_events": [{"report_key": KEY, "date": DAY, "publish_after": "06:30"}]}
    event = {**EVENT, "status": "confirmed",
             "nights": [{**NIGHT, "report_publish_after_local": "11:00"}]}
    outcome = coverage(snapshot, {}, {}, {}, {}, {"events": [event]}, clock(10, 30))
    assert outcome[KEY]["status"] == "attesa legittima"
    assert not outcome[KEY]["alert"]


def test_timestamp_only_multinight_lock_survives_partial_calendar(newsroom):
    first = {**NIGHT, "night_key": "aew_worlds_end_2026_night_1", "date_local": "2026-12-18",
             "aliases": ["AEW Worlds End Night 1"]}
    second = {**NIGHT, "night_key": "aew_worlds_end_2026_night_2",
              "aliases": ["AEW Worlds End Night 2"]}
    event = {**EVENT, "status": "confirmed", "timezone": "America/Chicago", "nights": [first, second]}
    source = {**RINGSIDE, "title": "AEW Worlds End Night 2 Results",
              "url": "https://www.ringsidenews.com/aew-worlds-end-night-2-results"}
    newsroom["calendar"] = {"events": [event]}
    run(source)
    key = "special_event_aew_worlds_end_2026_night_2_2026_12_19"
    assert pending()[0]["report_key"] == key
    newsroom["calendar"] = {"events": [{**event, "nights": [first]}]}
    newsroom["now"] = clock(7)
    assert run()["ready_reports"][0]["report_key"] == key


def test_mixed_date_evidence_retains_locked_source_after_calendar_omission(newsroom):
    event = {**EVENT, "status": "confirmed", "nights": [NIGHT]}
    primary = {**RINGSIDE, "title": "AEW Worlds End Results",
               "url": "https://www.ringsidenews.com/aew-worlds-end-results"}
    secondary = {**RINGSIDE, "source": "wrestleview",
                 "url": "https://www.wrestleview.com/aew-worlds-end-results-december-19-2026"}
    newsroom["calendar"] = {"events": [event]}
    run(primary)
    newsroom["calendar"] = {"events": []}
    newsroom["now"] = clock(7)
    result = run(secondary)
    assert [(row["report_key"], row["source_url"]) for row in result["ready_reports"]] == [(KEY, primary["url"])]
    validated = [row for row in result["calendar_reconciliation"]["observations"] if row.get("report_key") == KEY]
    assert len(validated) == 1
    assert validated[0]["source_authorities"] == {primary["url"]: "archived", secondary["url"]: "editorial_date"}
    assert run()["ready_reports"][0]["source_url"] == primary["url"]


def test_mixed_initial_scan_preserves_elected_source_timestamp_proof(newsroom):
    event = {**EVENT, "status": "confirmed", "nights": [NIGHT]}
    primary = {**RINGSIDE, "title": "AEW Worlds End Results",
               "url": "https://www.ringsidenews.com/aew-worlds-end-results"}
    secondary = {**RINGSIDE, "source": "wrestleview",
                 "url": "https://www.wrestleview.com/aew-worlds-end-results-december-19-2026"}
    newsroom["calendar"] = {"events": [event]}
    run(secondary, primary)
    assert pending()[0]["source_url"] == primary["url"]
    assert pending()[0]["calendar_evidence"]["confirmed_night"]["nights"][0]["date_local"] == DAY
    newsroom["calendar"] = {"events": []}
    newsroom["now"] = clock(7)
    assert run()["ready_reports"][0]["source_url"] == primary["url"]


def test_omitted_edition_replays_with_another_edition_sharing_alias(newsroom):
    first = {"key": "wwe_snme_december_19", "event_name": "Saturday Night's Main Event",
             "promotion": "WWE", "aliases": ["SNME"], "status": "confirmed",
             "nights": [{"night_key": "wwe_snme_december_19_main", "date_local": DAY}]}
    second = {**first, "key": "wwe_snme_january_02",
              "nights": [{"night_key": "wwe_snme_january_02_main", "date_local": "2027-01-02"}]}
    newsroom["calendar"] = {"events": [first, second]}
    article = {**RINGSIDE, "title": "WWE SNME Results December 19, 2026",
               "url": "https://www.ringsidenews.com/wwe-snme-results-2026-12-19"}
    run(article)
    key = pending()[0]["report_key"]
    newsroom["calendar"] = {"events": [second]}
    newsroom["now"] = clock(7)
    assert [row["report_key"] for row in run()["ready_reports"]] == [key]


def test_source_alert_closes_when_undated_event_is_excluded():
    from modules.report_assurance import closed_report_keys, retained_report_issues

    source_key = "source:ringsidenews.com/aew-worlds-end-results-highlights-key-moments-december-19-2026"
    row = {"event_name": "Worlds End", "event_key": EVENT["key"], "observed_date": "2026-12-20",
           "source": RINGSIDE, "decision": "unverified_source_date"}
    snapshot = {"calendar_reconciliation": {"activation_date": DAY, "observations": [row]}}
    waiting = coverage(snapshot, {}, {}, {}, {}, {"events": [EVENT]}, clock(10))
    assert waiting[source_key]["alert"]
    previous = {PREFIX + source_key: "fonte trovata, identità da verificare"}
    row["decision"] = "calendar_excluded"
    calendar = {"events": [{**EVENT, "status": "cancelled"}]}
    assert coverage(snapshot, {}, {}, {}, {}, calendar, clock(10)) == {}
    closed = closed_report_keys({}, {}, snapshot, {}, calendar)
    assert not retained_report_issues(previous, {}, closed)
    sources = {source_key: waiting[source_key]["event_key"]}
    assert source_key in closed_report_keys({}, {}, {}, {}, calendar, sources)
