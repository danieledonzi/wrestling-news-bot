from datetime import datetime
from tools.special_events_wikipedia_schedule_layer import parse_date_cell, aggregate
from modules.simone_report_integrity import build_effective_registry
from modules.report_assurance import verify_public_coverage, apply_public_checks


def event(name="Guerra de Titanes", promotion="AAA", dates=None, raw=None):
    return {"event_name":name, "promotion":promotion, "dates":dates or ["2026-12-19"],
            "raw_date":raw, "source_url":"https://example.test/event"}


def test_explicit_year_precedes_inherited_table_year():
    assert parse_date_cell("January 30, 2027", 2026) == ["2027-01-30"]
    assert parse_date_cell("March 7, 2027", 2026) == ["2027-03-07"]
    assert parse_date_cell("April 10–12, 2027", 2026) == [
        "2027-04-10","2027-04-11","2027-04-12"]
    assert parse_date_cell("January 30", None) == []
    assert parse_date_cell("February 30, 2027", 2026) == []


def test_recurring_edition_is_not_overwritten():
    first, _ = build_effective_registry({"events":[]}, [event("Royal Rumble","WWE",["2026-01-31"])])
    second, _ = build_effective_registry(first,[event("Royal Rumble","WWE",["2027-01-30"])])
    assert {e["key"] for e in second["events"]} == {"wwe_royal_rumble_2026","wwe_royal_rumble_2027"}


def test_invalid_artifact_year_rejected():
    cal, diag = build_effective_registry({"events":[]},[event("Royal Rumble","WWE",["2026-01-30"],"January 30, 2027")])
    assert not cal["events"]
    assert diag["skipped"][0]["reason"]=="date_year_conflict"


def test_partial_calendar_preserves_both_nights_and_original_key():
    seed,_=build_effective_registry({"events":[]},[event()])
    old=seed["events"][0]["nights"][0]["night_key"]
    next_cal,_=build_effective_registry({"events":[]},[event(dates=["2026-12-19","2026-12-26"])],prior=seed)
    assert [n["date_local"] for n in next_cal["events"][0]["nights"]] == ["2026-12-19","2026-12-26"]
    assert next_cal["events"][0]["nights"][0]["night_key"]==old
    retained,_=build_effective_registry({"events":[]},[event()],prior=next_cal)
    assert retained["events"][0]["nights"]==next_cal["events"][0]["nights"]
    empty,_=build_effective_registry({"events":[]},[],prior=retained)
    assert empty["events"][0]["nights"]==retained["events"][0]["nights"]


def test_curated_status_and_embargo_win():
    seed,_=build_effective_registry({"events":[]},[event()])
    saved=seed["events"][0]
    saved["nights"][0]["report_publish_after_local"]="11:00"
    cal,_=build_effective_registry({"events":[]},[event()],prior=seed)
    assert cal["events"][0]["nights"][0]["report_publish_after_local"]=="11:00"
    cancelled={**saved,"status":"cancelled"}
    cal,_=build_effective_registry({"events":[cancelled]},[event()],prior=seed)
    assert cal["events"][0]["status"]=="cancelled"


KEY="special_event_aew_worlds_end_2026_main_2026_12_19"
ROW={"event":"Worlds End","event_key":"aew_worlds_end_2026","date":"2026-12-19","status":"pubblicato","alert":False}
HISTORY={KEY:{"wp_post_id":17482,"report_completion":{"version":"totem-r01-completion-v1","report_key":KEY,"date":ROW["date"],"event_key":ROW["event_key"]}}}
POST={"status":"publish","title":{"rendered":"AEW Worlds End del 19 dicembre 2026 – risultati e momenti salienti"},
      "content":{"rendered":"<p>Risultati dell'evento</p>"}}


def test_public_report_verified_and_wrong_public_id_not_trusted():
    good=verify_public_coverage({KEY:ROW},HISTORY,{},lambda id:("ok",POST))
    assert good[KEY]["status"]=="verified"
    bad={**POST,"title":{"rendered":"Tony Khan parla di AEW"}}
    one=verify_public_coverage({KEY:ROW},HISTORY,{},lambda id:("ok",bad))
    assert not apply_public_checks({KEY:dict(ROW)},one)[KEY]["alert"]
    two=verify_public_coverage({KEY:ROW},HISTORY,{},lambda id:("ok",bad),one)
    assert apply_public_checks({KEY:dict(ROW)},two)[KEY]["alert"]
    unavailable=verify_public_coverage({KEY:ROW},HISTORY,{},lambda id:("unavailable",{}),two)
    assert not apply_public_checks({KEY:dict(ROW)},unavailable)[KEY]["alert"]


def test_upcoming_section_year_not_stale_table_id(monkeypatch):
    from tools import special_events_wikipedia_schedule_layer as wiki
    raw = """==Upcoming events==
===2027===
{|id="Upcoming_events_2026" class="wikitable"
|-
! Date
! Event
! Venue
! Location
|-
|February 6
|Royal Rumble
|Arena
|Phoenix
|-
|June 12
|TBA
|Arena
|Phoenix
|}
"""
    monkeypatch.setattr(wiki,"SOURCES",[{"key":"wwe_nxt_wikipedia_schedule","promotion":"WWE",
        "brand":"WWE","page":"Test","sections":["Upcoming events"]}])
    monkeypatch.setattr(wiki,"fetch_raw",lambda page:{"ok":True,"status":"http_200","text":raw})
    result=wiki.build({"events":[]})
    assert [(r["event_name"],r["dates"]) for r in result["events"]] == [("Royal Rumble",["2027-02-06"])]


def test_weekly_unique_obligation_summary():
    from modules.report_assurance import update_coverage_ledger, weekly_coverage_summary, ROME
    now=datetime(2026,12,23,12,tzinfo=ROME)
    rows={KEY:{**ROW,"assurance_deadline":"2026-12-20T10:00:00+01:00",
               "public_verification":{"status":"verified","published_at":"2026-12-20T12:00:00+01:00"}}}
    ledger=update_coverage_ledger({},rows,now)
    ledger=update_coverage_ledger(ledger,rows,now)
    summary=weekly_coverage_summary(ledger,now)
    assert summary["due"]==summary["verified"]==summary["late"]==1


def test_expanded_main_identity_accepts_explicit_night_one():
    from modules.event_calendar_reconciliation import _numbered_night_matches
    seed,_=build_effective_registry({"events":[]},[event()])
    old=seed["events"][0]["nights"][0]["night_key"]
    next_cal,_=build_effective_registry({"events":[]},[event(dates=["2026-12-19","2026-12-26"])],prior=seed)
    night=next_cal["events"][0]["nights"][0]
    assert night["night_key"]==old
    assert _numbered_night_matches("Guerra de Titanes Night 1 Results",old,night["night_number"])
    assert not _numbered_night_matches("Guerra de Titanes Night 2 Results",old,night["night_number"])
