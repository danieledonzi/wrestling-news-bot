from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo
from pathlib import Path
from typing import Any

from modules.simone_report_integrity import PENDING_REPORTS, candidate_date_evidence, dynamic_special_event_match, is_canonical_report_source, load_effective_registry, matches_weekly_result_identity, normalize_url, reserve_report, source_identity_text, weekly_special_override
from modules.simone_report_integrity import explicit_special_results_identity, choose_report_source, report_source_name, report_fallback_deadline, REPORT_SOURCE_POLICY, REPORT_FALLBACK_AFTER_LOCAL
from modules.report_source_dates import report_page_date
from modules.event_calendar_reconciliation import reconcile_candidates, source_evidence, VALIDATED_DECISIONS

ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR = ROOT / "config"
STATE_DIR = ROOT / "state"
NEWSROOM_STATE_DIR = STATE_DIR / "newsroom"
ARTIFACT_DIR = ROOT / "artifacts" / "newsroom"

REPORTS_CONFIG = CONFIG_DIR / "reports_v92.json"
REPORT_STATUS_FILE = STATE_DIR / "report_status.json"
SIMONE_REPORT_HISTORY_FILE = NEWSROOM_STATE_DIR / "simone_report_history.json"
MASSY_BOARD_FILE = NEWSROOM_STATE_DIR / "massy_board_latest.json"
SIMONE_DECISIONS_FILE = NEWSROOM_STATE_DIR / "simone_reports_latest.json"
ARTIFACT_SIMONE_FILE = ARTIFACT_DIR / "simone_reports.json"
SPECIAL_EVENTS_CONFIG = CONFIG_DIR / "special_events.json"
MANUAL_RUNS_FILE = STATE_DIR / "manual_runs.json"
REPORT_REGISTRY_FILE = NEWSROOM_STATE_DIR / "report_publication_registry.json"
SIMONE_EXPECTED_EVENTS_FILE = NEWSROOM_STATE_DIR / "simone_expected_events_latest.json"
ARTIFACT_EXPECTED_EVENTS_FILE = ARTIFACT_DIR / "simone_expected_events_latest.json"

CALENDAR_ACTIVATION_FILE = NEWSROOM_STATE_DIR / "event_calendar_activation.json"

SIMONE_VERSION = "v95.22_source_independent_report_completion"

DAY_NAMES = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}

MONTHS_IT = [
    "gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno",
    "luglio", "agosto", "settembre", "ottobre", "novembre", "dicembre",
]


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


ROME = ZoneInfo("Europe/Rome")


def rome_time(value: datetime) -> datetime:
    """Return an aware Europe/Rome time; naive scheduler inputs are local Rome."""
    return value.replace(tzinfo=ROME) if value.tzinfo is None else value.astimezone(ROME)


def local_now() -> datetime:
    return datetime.now(ROME)


def rome_now() -> datetime:
    return datetime.now(ROME)


def load_json(path: Path, default: Any) -> Any:
    try:
        if not path.exists():
            return default
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def normalize(text: str) -> str:
    text = (text or "").lower()
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def date_it(date_iso: str) -> str:
    y, m, d = [int(x) for x in date_iso.split("-")]
    return f"{d} {MONTHS_IT[m - 1]} {y}"


def build_report_title(report: dict[str, Any], date_iso: str) -> str:
    template = report.get("title_template") or "{show_name} del {date_it} - risultati e momenti salienti"
    return template.format(
        show_name=report.get("show_name", report.get("id", "Report")),
        date_iso=date_iso,
        date_it=date_it(date_iso),
        year=date_iso[:4],
    )


def report_due_today(report: dict[str, Any], now: datetime) -> bool:
    now = rome_time(now)
    if not report.get("enabled", True):
        return False
    expected_day = str(report.get("expected_day_after") or "").strip().lower()
    expected = DAY_NAMES.get(expected_day)
    if expected is not None and now.weekday() != expected:
        return False
    publish_after = str(report.get("publish_after") or "00:00")
    try:
        hour, minute = [int(x) for x in publish_after.split(":", 1)]
    except Exception:
        hour, minute = 0, 0
    return now.time() >= now.replace(hour=hour, minute=minute, second=0, microsecond=0).time()


def report_key_and_date(report: dict[str, Any], now: datetime) -> tuple[str, str]:
    now = rome_time(now)
    show_date = now.date() - timedelta(days=int(report.get("show_date_offset_days", 1)))
    date_iso = show_date.isoformat()
    return f"{report.get('id')}_{date_iso.replace('-', '_')}", date_iso


def discovery_report_identity(report: dict[str, Any], now: datetime) -> tuple[str, str, str]:
    """Key an evening discovery using the Europe/Rome calendar."""
    now = rome_time(now)
    expected = DAY_NAMES.get(str(report.get("expected_day_after") or "").lower())
    if expected is not None and now.weekday() == (expected - 1) % 7:
        show_date = now.date(); publish_date = show_date + timedelta(days=1)
    else:
        show_date = now.date() - timedelta(days=int(report.get("show_date_offset_days", 1)))
        publish_date = now.date()
    date_iso = show_date.isoformat()
    return f"{report.get('id')}_{date_iso.replace('-', '_')}", date_iso, publish_date.isoformat()


def pending_due(row: dict[str, Any], now: datetime) -> bool:
    try:
        hour, minute = [int(x) for x in str(row.get("publish_after") or "06:30").split(":", 1)]
        publish_date = str(row.get("publish_date_local") or row.get("date_local"))
        y, m, d = [int(x) for x in publish_date.split("-")]
        due_at = datetime(y, m, d, hour, minute, tzinfo=ROME)
        return rome_time(now) >= due_at
    except Exception:
        return False



def load_special_events_config() -> dict[str, Any]:
    data, _diagnostics = load_effective_registry()
    return data if isinstance(data, dict) else {}


def parse_local_event_time(date_iso: str, hhmm: str) -> datetime | None:
    try:
        hour, minute = [int(x) for x in str(hhmm or "06:30").split(":", 1)]
        y, m, d = [int(x) for x in str(date_iso).split("-")]
        return datetime(y, m, d, hour, minute, tzinfo=ZoneInfo("Europe/Rome"))
    except Exception:
        return None


def next_calendar_date(date_iso: str) -> str | None:
    """Return the following local calendar date without raising on registry data."""
    try:
        return (datetime.strptime(str(date_iso or ""), "%Y-%m-%d").date() + timedelta(days=1)).isoformat()
    except (TypeError, ValueError):
        return None


def special_report_key(night_key: str, date_iso: str) -> str:
    return f"special_event_{night_key}_{date_iso.replace('-', '_')}"


def special_display_name(event: dict[str, Any]) -> str:
    promotion = str(event.get("promotion") or "").strip()
    name = str(event.get("event_name") or event.get("key") or "Special Event").strip()
    aliases = [str(x).strip() for x in event.get("aliases", []) if str(x).strip()] if isinstance(event.get("aliases"), list) else []
    if any("AEW x NJPW" in a or "AEW×NJPW" in a for a in aliases):
        return "AEW x NJPW Forbidden Door"
    if promotion and promotion.upper() == "WWE" and str(event.get("brand") or "").upper() == "NXT" and not name.upper().startswith("NXT"):
        return f"NXT {name.removeprefix('The ').strip()}"
    if promotion and promotion.upper() not in name.upper():
        return f"{promotion} {name}"
    return name


def special_report_window_hours(cfg: dict[str, Any]) -> int:
    if not isinstance(cfg, dict):
        return 72
    return max(int(cfg.get("default_lookback_hours") or 18),
               int(cfg.get("simone_special_report_window_hours") or 72))


def build_expected_special_reports(cfg: dict[str, Any], now: datetime | None = None, *, include_not_due: bool = False) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    now = rome_time(now or rome_now())
    window_hours = special_report_window_hours(cfg)
    expected: list[dict[str, Any]] = []
    blocked: list[dict[str, Any]] = []
    events = cfg.get("events", []) if isinstance(cfg, dict) else []
    if not isinstance(events, list):
        return expected, blocked
    for event in events:
        if not isinstance(event, dict):
            continue
        if str(event.get("status") or "").lower() not in {"confirmed", "active"}:
            continue
        nights = event.get("nights", []) if isinstance(event.get("nights"), list) else []
        for night in nights:
            if not isinstance(night, dict) or not night.get("enabled", True):
                continue
            date_iso = str(night.get("date_local") or "")
            publish_date_local = next_calendar_date(date_iso)
            due_at = parse_local_event_time(publish_date_local or "", str(night.get("report_publish_after_local") or cfg.get("default_report_publish_after_local") or "06:30"))
            night_key = str(night.get("night_key") or "")
            if not due_at or not night_key:
                blocked.append({"event_key": event.get("key"), "night_key": night_key, "reason": "invalid_special_event_schedule"})
                continue
            if now < due_at and not include_not_due:
                blocked.append({"event_key": event.get("key"), "night_key": night_key, "reason": "not_due_yet", "due_at_local": due_at.isoformat()})
                continue
            age_hours = (now - due_at).total_seconds() / 3600
            if age_hours > window_hours:
                blocked.append({"event_key": event.get("key"), "night_key": night_key, "reason": "outside_special_event_lookback_window", "age_hours": round(age_hours, 2), "window_hours": window_hours})
                continue
            aliases = []
            for source in (event.get("aliases"), night.get("aliases")):
                if isinstance(source, list):
                    aliases.extend(str(x) for x in source if x)
            aliases.append(str(event.get("event_name") or ""))
            show_name = special_display_name(event)
            expected.append({
                "event_key": str(event.get("key") or ""),
                "night_key": night_key,
                "report_key": special_report_key(night_key, date_iso),
                "promotion": event.get("promotion"),
                "category_hint": event.get("category_hint") or event.get("promotion"),
                "event_name": event.get("event_name"),
                "aliases": sorted(set(a for a in aliases if a)),
                "title": f"{show_name} del {date_it(date_iso)} - risultati e momenti salienti",
                "date": date_iso,
                "publish_date_local": publish_date_local,
                "due_at_local": due_at.isoformat(),
                "publish_after": due_at.strftime("%H:%M"),
                "report_type": "special_event",
                "event_type": event.get("event_type"),
            })
    return expected, blocked


REPORT_SIGNAL_RE = re.compile(r"\b(results|risultati)\b", re.I)
def _is_wrestlinginc(candidate: dict[str, Any]) -> bool:
    source = f"{candidate.get('source', '')} {candidate.get('url', '')} {candidate.get('source_url', '')}".lower()
    return "wrestlinginc" in source.replace(" ", "")


def _candidate_date_matches(candidate: dict[str, Any], date_iso: str) -> bool:
    return bool(candidate_date_evidence(candidate, date_iso)["matches"])


def candidate_matches_special_report(candidate: dict[str, Any], report: dict[str, Any], *, legacy_lock: bool = False) -> tuple[bool, str]:
    explicit_raw = source_identity_text(candidate)
    explicit_blob = normalize(explicit_raw)
    aliases = [normalize(x) for x in report.get("aliases", []) if x]
    if not is_canonical_report_source(candidate, legacy_lock=legacy_lock):
        return False, "rejected_non_results_event_article"
    if not REPORT_SIGNAL_RE.search(explicit_raw):
        return False, "rejected_non_results_event_article"
    reports_cfg = load_json(REPORTS_CONFIG, {"reports": []})
    for weekly in reports_cfg.get("reports", []) if isinstance(reports_cfg, dict) else []:
        if isinstance(weekly, dict) and matches_weekly_result_identity(explicit_raw, weekly, allow_branded_modifier=False, allow_special_editions=False) and not explicit_special_results_identity(explicit_raw, report.get("aliases", [])):
            return False, "rejected_conflicting_weekly_identity"
    if not any(alias and alias in explicit_blob for alias in aliases):
        return False, "event_alias_not_found"
    date_iso = str(report.get("date") or report.get("date_local") or "")
    if not _candidate_date_matches(candidate, date_iso):
        return False, "rejected_non_results_event_article"
    return True, "canonical_results_match"

def choose_special_report_candidate(candidates: list[dict[str, Any]], report: dict[str, Any], now: datetime | None = None) -> tuple[dict[str, Any] | None, str]:
    matches = []
    rejections: list[str] = []
    for c in candidates:
        ok, reason = candidate_matches_special_report(c, report)
        if ok:
            matches.append(c)
        elif reason != "event_alias_not_found" and any(normalize(a) in normalize(source_identity_text(c)) for a in report.get("aliases", []) if a):
            rejections.append(reason)
    if not matches:
        for reason in ["rejected_conflicting_weekly_identity", "rejected_non_results_event_article"]:
            if reason in rejections:
                return None, reason
        return None, "waiting_for_canonical_results_source"
    chosen = choose_report_source(matches, str(report.get("date") or report.get("date_local") or ""), now)
    return chosen, "canonical_results_match" if chosen else "waiting_for_canonical_results_source"


PUBLISHED_STATUS_VALUES = {"", "published", "already_published", "completed", "dry_run"}


def published_record_compatible(record: dict[str, Any], *, require_evidence: bool = False) -> bool:
    status = str(record.get("status") or "").strip().lower()
    if status and status not in PUBLISHED_STATUS_VALUES:
        return False
    if require_evidence:
        return bool(record.get("wp_post_id") or record.get("link") or record.get("wp_link"))
    return True


def report_identity_values(report: dict[str, Any]) -> set[str]:
    values = {str(report.get(k) or "").strip() for k in ["report_key", "event_key", "night_key", "source_url", "wp_post_id"]}
    event_key = str(report.get("event_key") or "").strip()
    night_key = str(report.get("night_key") or "").strip()
    if event_key:
        values.add(f"manual:{event_key}")
    if night_key:
        values.add(f"manual:{night_key}")
    return {v for v in values if v}


def record_identity_values(record: dict[str, Any], *, keyed_report_key: str = "") -> set[str]:
    values = {keyed_report_key.strip()} if keyed_report_key else set()
    for key in ["report_key", "event_key", "night_key", "source_url", "url", "link", "wp_link", "wp_post_id"]:
        value = str(record.get(key) or "").strip()
        if value:
            values.add(value)
    job = record.get("job") if isinstance(record.get("job"), dict) else {}
    for key in ["report_key", "event_key", "night_key", "source_url", "url", "link", "wp_link", "wp_post_id"]:
        value = str(job.get(key) or "").strip()
        if value:
            values.add(value)
    for key in [
        str(record.get("event_key") or "").strip(),
        str(record.get("night_key") or "").strip(),
        str(job.get("event_key") or "").strip(),
        str(job.get("night_key") or "").strip(),
    ]:
        if key:
            values.add(f"manual:{key}")
    return {v for v in values if v}


def title_fallback_matches(report: dict[str, Any], record: dict[str, Any]) -> bool:
    report_title = normalize(str(report.get("title") or ""))
    if not report_title:
        return False
    titles = [str(record.get("title") or ""), str(record.get("source_title") or "")]
    job = record.get("job") if isinstance(record.get("job"), dict) else {}
    titles.extend([str(job.get("title") or ""), str(job.get("source_title") or "")])
    return any(report_title and normalize(title) == report_title for title in titles if title)


def _record_source_url(record: dict[str, Any]) -> str:
    job = record.get("job") if isinstance(record.get("job"), dict) else {}
    return str(record.get("source_url") or record.get("url") or job.get("source_url") or job.get("url") or "")


# A combined broadcast is one editorial report. Keep Dynamite's canonical key
# and recognize Collision coverage only from dated, real publication evidence.
OWNER_RETIRED_STATUS = "retired_owner_no_recovery"
TERMINAL_PENDING_STATUSES = {"published", "already_published", OWNER_RETIRED_STATUS}


def combined_aew_results(candidate: dict[str, Any]) -> bool:
    explicit = normalize(source_identity_text(candidate))
    return bool(re.search(
        r"\baew\s+(?:dynamite\s*(?:(?:and|e)\s+)?(?:aew\s+)?collision|"
        r"collision\s*(?:(?:and|e)\s+)?(?:aew\s+)?dynamite)\s+(?:results|risultati)\b",
        explicit,
    )) and not bool(re.search(r"\b(?:quick results|spoilers?|preview|predictions?)\b", explicit))


def combined_aew_title(report: dict[str, Any], date_iso: str, candidate: dict[str, Any]) -> str:
    title = build_report_title(report, date_iso)
    if report.get("id") == "aew_dynamite" and combined_aew_results(candidate):
        return title.replace("AEW Dynamite", "AEW Dynamite e Collision", 1)
    return title


def combined_aew_covers_collision(report: dict[str, Any], record: dict[str, Any], *, keyed_report_key: str = "") -> bool:
    key = str(report.get("report_key") or "")
    if not re.fullmatch(r"aew_collision_\d{4}_\d{2}_\d{2}", key):
        return False
    date_iso = key[-10:].replace("_", "-")
    job = record.get("job") if isinstance(record.get("job"), dict) else {}
    stored_key = str(record.get("report_key") or job.get("report_key") or keyed_report_key)
    if stored_key != "aew_dynamite_" + key[-10:]:
        return False
    if not published_record_compatible(record, require_evidence=True) or str(record.get("status") or "").lower() == "dry_run":
        return False
    candidate = {"source_title": record.get("source_title") or job.get("source_title"),
                 "source_url": _record_source_url(record)}
    if not combined_aew_results(candidate):
        return False
    explicit = source_identity_text(candidate)
    dates = candidate_date_evidence({**candidate, "source_title": explicit + " " + re.sub(r"[-_]+", " ", explicit)}, date_iso)
    return dates["matches"] and dates["explicit_content_dates"] == {date_iso}


def published_report_closes_identity(report: dict[str, Any], record: dict[str, Any], *, keyed_report_key: str = "") -> bool:
    """Recognize a completed obligation without electing or authorizing a source.

    Legacy publication records retain their original URL/headline. Validate those
    factual identity fields, never the generated Italian title or publication date.
    No current source allowlist/deadline participates in recognizing past success.
    """
    if not published_record_compatible(record, require_evidence=True) or str(record.get('status') or '').lower() == 'dry_run':
        return False
    job = record.get('job') if isinstance(record.get('job'), dict) else {}
    key = str(report.get('report_key') or '')
    stored_key = str(record.get('report_key') or job.get('report_key') or keyed_report_key)
    if not key or key != stored_key:
        return False
    date_iso = str(report.get('date') or report.get('date_local') or report.get('show_date') or '')
    if not date_iso and re.search(r'\d{4}_\d{2}_\d{2}$', key):
        date_iso = key[-10:].replace('_', '-')
    completion = record.get('report_completion')
    if (isinstance(completion, dict) and completion.get('version') == 'totem-r01-completion-v1'
            and completion.get('report_key') == key and re.fullmatch(r'\d{4}-\d{2}-\d{2}', date_iso)
            and completion.get('date') == date_iso):
        return all(not report.get(field) or not completion.get(field) or report[field] == completion[field]
                   for field in ('event_key', 'night_key', 'report_id'))
    original_title = str(record.get('source_title') or job.get('source_title') or '')
    candidate = {'source_url': _record_source_url(record), 'source_title': original_title, 'title': original_title}
    explicit = source_identity_text(candidate)
    if (not REPORT_SIGNAL_RE.search(explicit) or
            re.search(r'\b(?:spoilers?|preview|predictions?|quick[\s-]+results)\b', explicit, re.I)):
        return False
    # Historic history rows may only retain the URL; English month/date slugs
    # carry the same explicit date as a spaced original source headline.
    dates = candidate_date_evidence({**candidate, 'source_title': explicit + ' ' + re.sub(r'[-_]+', ' ', explicit)}, date_iso)
    if not dates['matches'] or dates['explicit_content_dates'] != {date_iso}:
        return False
    configured = load_json(REPORTS_CONFIG, {'reports': []}).get('reports', [])
    aliases = [str(x) for x in report.get('aliases', []) if x]
    aliases.extend(str(report.get(x) or '') for x in ('event_name', 'event_identity'))
    if any(aliases):
        if any(isinstance(row, dict) and matches_weekly_result_identity(explicit, row, allow_branded_modifier=False)
               for row in configured):
            return False
        blob = normalize(explicit)
        return any(normalize(alias) and normalize(alias) in blob for alias in aliases)
    report_id = str(report.get('report_id') or (key[:-11] if date_iso and key.endswith(date_iso.replace('-', '_')) else ''))
    weekly = next((row for row in configured if isinstance(row, dict) and str(row.get('id')) == report_id), None)
    return bool(weekly and matches_weekly_result_identity(explicit, weekly))


def report_already_published(report: dict[str, Any], status: dict[str, Any], registry: dict[str, Any], manual_runs: list[Any]) -> bool:
    """A valid completed identity is final; exact-URL legacy evidence also remains usable."""
    expected_raw_url = str(report.get("source_url") or "")
    expected_url = normalize_url(expected_raw_url) if expected_raw_url else ""
    records: list[tuple[dict[str, Any], bool, str]] = []
    if isinstance(status, dict):
        records.extend((value, False, str(key)) for key, value in status.items() if isinstance(value, dict))
    items = registry.get("items", []) if isinstance(registry, dict) else []
    records.extend((item, True, '') for item in items if isinstance(item, dict))
    records.extend((run, True, '') for run in manual_runs if isinstance(run, dict))
    for record, require_evidence, stored_key in records:
        if (published_report_closes_identity(report, record, keyed_report_key=stored_key)
                or combined_aew_covers_collision(report, record, keyed_report_key=stored_key.removeprefix("history:"))):
            return True
        if not published_record_compatible(record, require_evidence=require_evidence):
            continue
        recorded_raw_url = _record_source_url(record)
        recorded_url = normalize_url(recorded_raw_url) if recorded_raw_url else ""
        if expected_url and recorded_url:
            if recorded_url == expected_url:
                return True
            continue
        # With no canonical URL available, explicit event/night identity plus
        # publication evidence remains valid; a report_key alone is insufficient.
        shared = report_identity_values(report) & record_identity_values(record)
        non_key = {str(report.get("event_key") or ""), str(report.get("night_key") or ""), f"manual:{report.get('event_key') or ''}", f"manual:{report.get('night_key') or ''}"}
        job = record.get("job") if isinstance(record.get("job"), dict) else {}
        expected_night = str(report.get("night_key") or "")
        recorded_night = str(record.get("night_key") or job.get("night_key") or "")
        if expected_night and recorded_night and expected_night != recorded_night:
            continue
        if shared & {value for value in non_key if value and value != "manual:"}:
            return True
    return False

def source_rank(source: str, report: dict[str, Any]) -> int:
    if source.lower() == str(report.get("preferred_source") or "").lower():
        return 0
    if source.lower() == str(report.get("fallback_source") or "").lower():
        return 1
    return 9


def _canonical_structured_special_match(candidate: dict[str, Any]) -> bool:
    match = candidate.get("special_event_match")
    if not isinstance(match, dict) or match.get("canonical_identity") not in {"wrestlinginc_results", "ringsidenews_results", "wrestleview_results"}:
        return False
    report = {
        "report_key": match.get("report_key"),
        "aliases": match.get("aliases") or (match.get("match_evidence") or {}).get("alias_hits") or [],
        "date": match.get("date_local"),
    }
    return candidate_matches_special_report(candidate, report)[0]


def candidate_report_identity(candidate: dict[str, Any], report: dict[str, Any], date_iso: str, *, legacy_lock: bool = False, registry: dict[str, Any] | None = None) -> tuple[bool, str]:
    explicit = source_identity_text(candidate)
    if not is_canonical_report_source(candidate, legacy_lock=legacy_lock) or not re.search(r"\b(results|risultati)\b", explicit, re.I):
        return False, "waiting_for_canonical_results_source"
    if _canonical_structured_special_match(candidate):
        return False, "rejected_special_event_as_weekly"
    special_cfg = registry if registry is not None else load_json(SPECIAL_EVENTS_CONFIG, {"events": []})
    if weekly_special_override(report, date_iso, special_cfg):
        return False, "replaced_by_scheduled_special"
    special, _reason = dynamic_special_event_match(candidate, special_cfg)
    if special:
        return False, "rejected_special_event_as_weekly"
    combined = combined_aew_results(candidate)
    if combined and report.get("id") == "aew_collision":
        return False, "combined_aew_owned_by_dynamite"
    if not (combined and report.get("id") == "aew_dynamite") and not matches_weekly_result_identity(explicit, report):
        return False, "rejected_conflicting_weekly_identity"
    date_evidence = candidate_date_evidence(candidate, date_iso)
    if not date_evidence["matches"]:
        if not date_evidence["explicit_content_dates"] and report_source_name(candidate) == "wrestleview":
            page_evidence = report_page_date(candidate, report, date_iso)
            if page_evidence["matches"]:
                return True, "page_show_date_verified"
            return False, page_evidence["reason"]
        return False, "rejected_conflicting_weekly_identity"
    return True, "canonical_results_match"


def candidate_matches_report(candidate: dict[str, Any], report: dict[str, Any], date_iso: str, *, legacy_lock: bool = False, registry: dict[str, Any] | None = None) -> bool:
    return candidate_report_identity(candidate, report, date_iso, legacy_lock=legacy_lock, registry=registry)[0]

def candidate_published_score(candidate: dict[str, Any]) -> str:
    raw = str(candidate.get("published") or candidate.get("published_at") or "")
    if not raw:
        return ""
    try:
        return parsedate_to_datetime(raw).isoformat()
    except Exception:
        return raw


def choose_report_candidate(candidates: list[dict[str, Any]], report: dict[str, Any], date_iso: str, now: datetime | None = None, publish_date_iso: str | None = None) -> tuple[dict[str, Any] | None, str]:
    evaluated = [(c, *candidate_report_identity(c, report, date_iso)) for c in candidates]
    matches = [c for c, matched, _reason in evaluated if matched]
    chosen = choose_report_source(matches, date_iso, now) if matches else None
    # Fetch only an otherwise eligible undated fallback when no existing source
    # can be elected, and never before the fallback deadline.
    expected_day = DAY_NAMES.get(str(report.get("expected_day_after") or "").lower())
    page_check_due = now is not None and (expected_day is None or rome_time(now).weekday() == expected_day)
    if (chosen is None or report_source_name(chosen) == "wrestlinginc") and page_check_due and rome_time(now) >= report_fallback_deadline(date_iso):
        for index, (candidate, matched, reason) in enumerate(evaluated):
            if matched or not reason.startswith("source_show_date_"):
                continue
            evidence = report_page_date(candidate, report, date_iso, allow_fetch=True)
            if evidence["matches"]:
                candidate = {**candidate, "source_date_evidence": evidence}
                matches.append(candidate)
            else:
                evaluated[index] = (candidate, False, evidence["reason"])
        chosen = choose_report_source(matches, date_iso, now) if matches else None
    if chosen:
        evidence = report_page_date(chosen, report, date_iso)
        if evidence["matches"]:
            chosen = {**chosen, "source_date_evidence": evidence}
        return chosen, "canonical_results_match"
    reasons = [reason for _c, _matched, reason in evaluated]
    for reason in ["source_show_date_conflict", "source_show_date_unverified",
                   "source_show_date_fetch_failed", "source_show_date_persistence_failed",
                   "rejected_special_event_as_weekly", "rejected_conflicting_weekly_identity"]:
        if reason in reasons:
            return None, reason
    return None, "waiting_for_canonical_results_source"


def _pending_lock(report_key: str) -> dict[str, Any] | None:
    state = load_json(PENDING_REPORTS, {"reports": []})
    rows = state.get("reports", []) if isinstance(state, dict) else []
    return next((
        row for row in rows
        if isinstance(row, dict)
        and row.get("report_key") == report_key
        and row.get("canonical_source_locked") is True
        and row.get("status") not in TERMINAL_PENDING_STATUSES
        and row.get("source_url")
    ), None)


def _pending_candidate(row: dict[str, Any]) -> dict[str, Any]:
    return {**row, "url": row.get("source_url"), "title": row.get("source_title")}


def reconciled_report(observation: dict[str, Any]) -> dict[str, Any]:
    day = observation["date"]
    publish_date = next_calendar_date(day)
    name = special_display_name(observation)
    category = observation.get("category_hint") or (
        "World" if observation["promotion"] == "AAA" else observation["promotion"]
    )
    return {
        **{field: observation[field] for field in ("report_key", "event_key", "night_key",
                                                    "event_name", "promotion", "date")},
        "title": f"{name} del {date_it(day)} - risultati e momenti salienti",
        "aliases": sorted({observation["event_name"], *(observation.get("aliases") or [])}),
        "event_type": observation.get("event_type"),
        "publish_after": "06:30",
        "publish_date_local": publish_date,
        "due_at_local": parse_local_event_time(publish_date, "06:30").isoformat(),
        "category_hint": category,
        "report_type": "special_event",
        "date_authority": ("prior_calendar_confirmation" if observation.get("calendar_provenance") == "archived"
                           else observation["decision"]),
    }


def special_reservation(report, candidate, observation):
    reservation = {
        **report, "report_id": report["night_key"], "date_local": report["date"],
        "event_identity": report["event_name"], "category": report["category_hint"],
        "source_url": source_evidence(candidate)["url"],
        "categories": [x for x in ["Editoriali", report["category_hint"]] if x],
        "canonical_identity": f"{report_source_name(candidate)}_results",
        "counts_as_news": False,
    }
    if observation and source_evidence(candidate)["url"] in {row["url"] for row in observation["sources"]}:
        evidence = {"version": 1, "sources": observation["sources"],
                    "date_authority": observation["decision"]}
        prior = candidate.get("calendar_evidence") or {}
        confirmed_night = prior.get("confirmed_night") or observation.get("confirmed_nights_by_source", {}).get(
            source_evidence(candidate)["url"],
        )
        if confirmed_night:
            evidence["confirmed_night"] = confirmed_night
        if observation["decision"] in {"editorial_date", "calendar_confirmed"}:
            evidence["known_event"] = {
                "key": report["event_key"], "event_name": report["event_name"],
                "promotion": report["promotion"], "aliases": report["aliases"],
                "event_type": report.get("event_type"), "category_hint": report.get("category_hint"),
                "status": "expected", "nights": [],
            }
        elif prior.get("known_event"):
            evidence["known_event"] = prior["known_event"]
        reservation["calendar_evidence"] = evidence
    return reservation


def valid_pending_special(candidate, report, observations):
    if not report:
        return False
    if candidate.get("calendar_evidence"):
        observation = observations.get(report["report_key"])
        return bool(observation and is_canonical_report_source(candidate, legacy_lock=True)
                    and any(source == source_evidence(candidate) for source in observation["sources"]))
    return candidate_matches_special_report(candidate, report, legacy_lock=True)[0]


def run_simone(massy_board: dict[str, Any] | None = None) -> dict[str, Any]:
    board = massy_board if isinstance(massy_board, dict) else load_json(MASSY_BOARD_FILE, {})
    report_candidates = board.get("report_candidates", []) if isinstance(board, dict) else []
    if not isinstance(report_candidates, list):
        report_candidates = []

    reports_cfg = load_json(REPORTS_CONFIG, {"reports": []})
    special_cfg, registry_diagnostics = load_effective_registry()
    status = load_json(REPORT_STATUS_FILE, {})
    history = load_json(SIMONE_REPORT_HISTORY_FILE, {})
    if isinstance(status, dict) and isinstance(history, dict):
        status = {**status, **{f'history:{key}': {**row, 'report_key': row.get('report_key') or key}
                              for key, row in history.items() if isinstance(row, dict)}}
    publication_registry = load_json(REPORT_REGISTRY_FILE, {"items": []})
    manual_runs = load_json(MANUAL_RUNS_FILE, [])
    reports = reports_cfg.get("reports", []) if isinstance(reports_cfg, dict) else []
    now = local_now()
    activation = load_json(CALENDAR_ACTIVATION_FILE, {})
    cutoff = activation.get("first_event_date") if isinstance(activation, dict) else None
    _, special_blocked = build_expected_special_reports(special_cfg, now)

    # Validate legacy pending rows and establish a lock only from canonical identity.
    pending_seed = load_json(PENDING_REPORTS, {"reports": []})
    pending_seed_rows = pending_seed.get("reports", []) if isinstance(pending_seed, dict) else []
    retired_keys = {str(row.get("report_key")) for row in pending_seed_rows if isinstance(row, dict) and row.get("status") == OWNER_RETIRED_STATUS}
    locked_keys = {str(row.get("report_key")) for row in pending_seed_rows if isinstance(row, dict) and row.get("canonical_source_locked") is True}
    observations = reconcile_candidates(report_candidates, special_cfg, rome_time(now).date(),
                                        cutoff=cutoff, pending=pending_seed_rows)
    current_observations = len(observations)
    # Discrepancies remain visible after feed rotation. They are never used
    # to elect a source or to validate a lock; only current or reserved proof is.
    prior_artifact = load_json(SIMONE_EXPECTED_EVENTS_FILE, {})
    prior_observations = (prior_artifact.get("calendar_reconciliation") or {}).get("observations", [])
    observed_urls = {source["url"] for row in observations for source in row.get("sources", [row["source"]])}
    stale_diagnostics = []
    for row in prior_observations:
        source_url = (row.get("source") or {}).get("url")
        day = row.get("date") or row.get("observed_date")
        if (row.get("decision") not in VALIDATED_DECISIONS and source_url not in observed_urls
                and day and (not cutoff or day >= cutoff)
                and day >= (rome_time(now).date() - timedelta(days=3)).isoformat()):
            stale_diagnostics.append({**row, "outside_current_feed": True})
    conflicting_urls = {source["url"] for row in observations
                        if row["decision"] in {"calendar_date_conflict", "calendar_excluded",
                                               "ambiguous_event_identity"}
                        for source in row.get("sources", [row["source"]])}
    special_candidates = [candidate for candidate in report_candidates
                          if isinstance(candidate, dict) and source_evidence(candidate)["url"] not in conflicting_urls]
    reconciled_by_key = {row["report_key"]: row for row in observations
                         if row["decision"] in VALIDATED_DECISIONS}
    schedule, _ = build_expected_special_reports(special_cfg, now, include_not_due=True)
    special_schedule = {row["report_key"]: row for row in schedule
                        if not cutoff or row["date"] >= cutoff}
    earliest_due = rome_time(now) - timedelta(hours=special_report_window_hours(special_cfg))
    for key, row in reconciled_by_key.items():
        adopted = special_schedule.pop(row.get("calendar_report_key"), None)
        if adopted:
            special_schedule[key] = {**adopted, "report_key": key, "event_key": row["event_key"],
                                     "night_key": row["night_key"]}
        elif key not in special_schedule:
            reconciled = reconciled_report(row)
            if datetime.fromisoformat(reconciled["due_at_local"]) >= earliest_due:
                special_schedule[key] = reconciled
    # An already elected source retains its original embargo. When a later
    # calendar has a stricter deadline, use the stricter time for replay too.
    for reservation in pending_seed_rows:
        if not isinstance(reservation, dict) or reservation.get("canonical_source_locked") is not True:
            continue
        key = reservation.get("report_key")
        scheduled = special_schedule.get(key)
        if not scheduled:
            continue
        reserved_day = reservation.get("publish_date_local") or next_calendar_date(scheduled["date"])
        reserved_time = str(reservation.get("publish_after") or "06:30")
        reserved_due = parse_local_event_time(reserved_day or "", reserved_time)
        if reserved_due and reserved_due > datetime.fromisoformat(scheduled["due_at_local"]):
            special_schedule[key] = {**scheduled, "publish_date_local": reserved_day,
                                     "publish_after": reserved_time, "due_at_local": reserved_due.isoformat()}
    expected_special = [report for report in special_schedule.values()
                        if rome_time(now) >= datetime.fromisoformat(report["due_at_local"])]
    for row in pending_seed_rows:
        if not isinstance(row, dict) or row.get("status") in TERMINAL_PENDING_STATUSES:
            continue
        key = str(row.get("report_key") or "")
        if (cutoff and key.startswith("special_event_")
                and str(row.get("date_local") or "") < cutoff):
            continue
        weekly_cfg = next((x for x in reports if isinstance(x, dict) and str(x.get("id")) == str(row.get("report_id"))), None)
        special_report = special_schedule.get(key)
        if row.get("report_id") == "aew_collision" and combined_aew_results(_pending_candidate(row)) and report_already_published(row, status, publication_registry, manual_runs):
            row["status"] = "already_published"
            row["identity_reason"] = "covered_by_combined_aew_report"
            continue
        candidate = _pending_candidate(row)
        valid = candidate_matches_report(candidate, weekly_cfg, str(row.get("date_local") or ""), legacy_lock=True, registry=special_cfg) if weekly_cfg else valid_pending_special(candidate, special_report, reconciled_by_key)
        if source_evidence(candidate)["url"] in conflicting_urls and not weekly_cfg:
            valid = False
        if not valid and row.get("calendar_evidence"):
            row["status"] = "invalid_canonical_identity"
            row["identity_reason"] = "reconciliation_evidence_conflict"
            continue  # Retain the elected source lock while calendar evidence conflicts.
        if not valid and (weekly_cfg or special_report):
            row["status"] = "invalid_canonical_identity"
            row["identity_reason"] = "invalid_canonical_identity"
            if row.get("canonical_source_locked") is True:
                row["canonical_source_locked"] = False
                locked_keys.discard(key)
        elif valid and key not in locked_keys:
            row["canonical_source_locked"] = True
            row["identity_reason"] = "canonical_source_locked"
            locked_keys.add(key)
        elif valid and row.get("canonical_source_locked") is not True:
            row["status"] = "later_canonical_candidate_ignored"
            row["identity_reason"] = "later_canonical_candidate_ignored"
    if isinstance(pending_seed, dict):
        pending_seed["reports"] = pending_seed_rows; pending_seed["updated_at"] = utc_now(); write_json(PENDING_REPORTS, pending_seed)

    for report in special_schedule.values():
        key = report["report_key"]
        if key in retired_keys or report_already_published(report, status, publication_registry, manual_runs):
            continue
        observation = reconciled_by_key.get(key)
        if observation and observation["decision"] != "calendar_confirmed":
            eligible = observation["sources"]
        else:
            eligible = [candidate for candidate in special_candidates
                        if candidate_matches_special_report(candidate, report)[0]]
        elected = choose_report_source(eligible, report["date"], now)
        if not elected:
            continue
        existing_lock = _pending_lock(key)
        # Keep the canonical URL forever; other URLs from the elected source
        # are retained with the existing ignored-candidate audit disposition.
        for candidate in [elected, *(item for item in eligible if item is not elected
                                      and report_source_name(item) == report_source_name(elected))]:
            if existing_lock and source_evidence(candidate)["url"] == existing_lock.get("normalized_url"):
                continue
            reservation = special_reservation(report, candidate, observation)
            if not report_already_published(reservation, status, publication_registry, manual_runs):
                reserve_report(candidate, reservation, now=now, pending_path=PENDING_REPORTS)

    combined_primary_dates = {
        str(row.get("date_local")) for row in pending_seed_rows
        if isinstance(row, dict) and row.get("report_id") == "aew_dynamite"
        and row.get("canonical_source_locked") is True
        and row.get("status") not in TERMINAL_PENDING_STATUSES
        and combined_aew_results(_pending_candidate(row))
    }
    ready: list[dict[str, Any]] = []
    waiting: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    special_ready: list[dict[str, Any]] = []
    special_missing: list[dict[str, Any]] = []
    special_already: list[dict[str, Any]] = []

    print(f"[SIMONE v95.1.1] Avvio controllo report | candidates={len(report_candidates)} reports={len(reports)}", flush=True)

    for report in reports:
        if not isinstance(report, dict):
            continue
        report_id = str(report.get("id") or "")
        report_key, date_iso, publish_date_iso = discovery_report_identity(report, now)
        if report_key in retired_keys:
            skipped.append({"report_id": report_id, "report_key": report_key, "decision": "skip", "reason": OWNER_RETIRED_STATUS})
            continue
        override = weekly_special_override(report, date_iso, special_cfg)
        if override:
            skipped.append({"report_id": report_id, "report_key": report_key,
                            "decision": "skip", "reason": "replaced_by_scheduled_special",
                            "event_key": override.get("key"), "date": date_iso})
            continue
        title = build_report_title(report, date_iso)
        completed = {**report, 'report_id': report_id, 'report_key': report_key, 'title': title, 'date': date_iso}
        if report_already_published(completed, status, publication_registry, manual_runs):
            skipped.append({**completed, 'decision': 'skip', 'reason': 'already_published'})
            continue
        if report_id == "aew_collision" and date_iso in combined_primary_dates:
            skipped.append({**completed, "decision": "skip", "reason": "combined_aew_owned_by_dynamite"})
            continue
        locked = _pending_lock(report_key)
        if locked:
            locked_candidate = _pending_candidate(locked)
            if candidate_matches_report(locked_candidate, report, date_iso, legacy_lock=True):
                chosen, reason = locked_candidate, "canonical_source_locked"
            else:
                chosen, reason = None, "invalid_canonical_identity"
        else:
            chosen, reason = choose_report_candidate(report_candidates, report, date_iso, now=now, publish_date_iso=publish_date_iso)
        if chosen:
            title = combined_aew_title(report, date_iso, chosen)
            if report_id == "aew_dynamite" and combined_aew_results(chosen):
                combined_primary_dates.add(date_iso)
            item = {
                "report_id": report_id,
                "report_key": report_key,
                "title": title,
                "decision": "ready_for_bob_or_v92",
                "reason": reason,
                "date": date_iso,
                "source": chosen.get("source"),
                "source_url": chosen.get("url") or chosen.get("source_url"),
                "source_title": chosen.get("title"),
                "categories": [x for x in [report.get("editorial_category", "Editoriali"), report.get("category")] if x],
                "counts_as_news": False,
                "report_type": "weekly",
            }
            if report_already_published(item, status if isinstance(status, dict) else {}, publication_registry if isinstance(publication_registry, dict) else {}, manual_runs if isinstance(manual_runs, list) else []):
                item.update({"decision": "skip", "reason": "already_published"})
                skipped.append(item)
                continue
            reservation = reserve_report(chosen, {
                "report_key": report_key, "report_id": report_id, "event_identity": report.get("show_name"), "canonical_identity": f"{chosen.get('source')}_results",
                **({"source_date_evidence": chosen["source_date_evidence"]} if chosen.get("source_date_evidence") else {}),
                "date_local": date_iso, "publish_after": report.get("publish_after") or "06:30",
                "publish_date_local": publish_date_iso, "category": report.get("category"), "title": title,
                "categories": [x for x in [report.get("editorial_category", "Editoriali"), report.get("category")] if x], "counts_as_news": False,
            }, now=now, pending_path=PENDING_REPORTS)
        else:
            reservation = None
        if not report_due_today(report, now):
            skipped.append({
                "report_id": report_id,
                "report_key": report_key,
                "title": title,
                "decision": "skip",
                "reason": "waiting_publish_after" if reservation else f"not_due_today:{report.get('expected_day_after')}",
                **({"source_url": reservation.get("source_url"), "status": "waiting_publish_after"} if reservation else {}),
            })
            continue
        if not chosen:
            waiting.append({
                "report_id": report_id,
                "report_key": report_key,
                "title": title,
                "decision": "waiting",
                "reason": reason,
                "date": date_iso,
            })
            continue
        ready.append(item)


    for report in expected_special:
        key = report["report_key"]
        if key in retired_keys:
            skipped.append({**report, "decision": "skip", "reason": OWNER_RETIRED_STATUS})
            continue
        if report_already_published(report, status, publication_registry, manual_runs):
            item = {**report, 'decision': 'skip', 'reason': 'already_published'}
            special_already.append(item); skipped.append(item)
            continue
        locked = _pending_lock(str(report.get("report_key") or ""))
        if locked:
            locked_candidate = _pending_candidate(locked)
            if (source_evidence(locked_candidate)["url"] not in conflicting_urls and
                    valid_pending_special(locked_candidate, report, reconciled_by_key)):
                chosen, reason = locked_candidate, "canonical_source_locked"
            else:
                chosen, reason = None, "invalid_canonical_identity"
        else:
            observation = reconciled_by_key.get(key)
            if observation and observation["decision"] != "calendar_confirmed":
                chosen = choose_report_source(observation["sources"], report["date"], now)
                reason = "canonical_results_match" if chosen else "waiting_for_canonical_results_source"
            else:
                chosen, reason = choose_special_report_candidate(special_candidates, report, now=now)
        if not chosen:
            item = {**report, "decision": "missing", "reason": reason}
            special_missing.append(item)
            waiting.append(item)
            continue
        item = {
            **report,
            "report_id": report.get("night_key"),
            "decision": "ready_for_bob_or_v92",
            "reason": reason,
            "source": chosen.get("source"),
            "source_url": chosen.get("url") or chosen.get("source_url"),
            "source_title": chosen.get("title"),
            "categories": [x for x in ["Editoriali", report.get("category_hint")] if x],
            "counts_as_news": False,
        }
        if report_already_published(item, status if isinstance(status, dict) else {}, publication_registry if isinstance(publication_registry, dict) else {}, manual_runs if isinstance(manual_runs, list) else []):
            item.update({"decision": "skip", "reason": "already_published"})
            special_already.append(item); skipped.append(item)
            continue
        reserve_report(chosen, special_reservation(report, chosen, reconciled_by_key.get(key)),
                       now=now, pending_path=PENDING_REPORTS)
        special_ready.append(item)
        ready.append(item)

    # Pending state is authoritative: replay a reservation even when this run's
    # feed no longer contains its URL.
    pending_state = load_json(PENDING_REPORTS, {"reports": []})
    pending_rows = pending_state.get("reports", []) if isinstance(pending_state, dict) else []
    recovered_keys = set()
    for pending_row in pending_rows:
        if not isinstance(pending_row, dict) or pending_row.get("status") in TERMINAL_PENDING_STATUSES:
            continue
        key = str(pending_row.get("report_key") or "")
        if (cutoff and key.startswith("special_event_")
                and str(pending_row.get("date_local") or "") < cutoff):
            continue
        weekly_cfg = next((x for x in reports if isinstance(x, dict) and str(x.get("id")) == str(pending_row.get("report_id"))), None)
        special_expected_row = special_schedule.get(key)
        candidate = _pending_candidate(pending_row)
        valid = candidate_matches_report(candidate, weekly_cfg, str(pending_row.get("date_local") or ""), legacy_lock=True, registry=special_cfg) if weekly_cfg else valid_pending_special(candidate, special_expected_row, reconciled_by_key)
        if source_evidence(candidate)["url"] in conflicting_urls and not weekly_cfg:
            valid = False
        if valid and pending_row.get("calendar_evidence") and pending_row.get("status") == "invalid_canonical_identity":
            pending_row["status"] = "waiting_publish_after"
            pending_row["identity_reason"] = "reconciliation_restored"
            recovered_keys.add(key)
        if not valid and (weekly_cfg or special_expected_row or pending_row.get("report_type") == "special_event"):
            pending_row["status"] = "invalid_canonical_identity"
            pending_row["identity_reason"] = "invalid_canonical_identity"
            if pending_row.get("canonical_source_locked") is True and not pending_row.get("calendar_evidence"):
                pending_row["canonical_source_locked"] = False
        elif valid and pending_row.get("canonical_source_locked") is not True:
            pending_row["status"] = "later_canonical_candidate_ignored"
            pending_row["identity_reason"] = "later_canonical_candidate_ignored"
    for row in pending_rows:
        if not isinstance(row, dict) or row.get("status") in TERMINAL_PENDING_STATUSES | {"invalid_canonical_identity", "later_canonical_candidate_ignored"}:
            continue
        if (cutoff and str(row.get("report_key") or "").startswith("special_event_")
                and str(row.get("date_local") or "") < cutoff):
            continue
        report = {**row, "source_url": row.get("source_url"), "url": row.get("source_url"), "source_title": row.get("source_title"), "report_id": row.get("report_id") or row.get("night_key"), "categories": row.get("categories") or [x for x in ["Editoriali", row.get("category")] if x], "counts_as_news": False, "decision": "ready_for_bob_or_v92", "reason": "pending_queue_replay"}
        weekly_cfg = next((x for x in reports if isinstance(x, dict) and str(x.get("id")) == str(row.get("report_id"))), None)
        special_expected = special_schedule.get(str(row.get("report_key")))
        if weekly_cfg:
            report["title"] = combined_aew_title(weekly_cfg, str(row.get("date_local") or ""), report)
            report["report_type"] = "weekly"
        elif special_expected:
            report["title"] = special_expected["title"]
            report["event_type"] = special_expected.get("event_type")
            report["report_type"] = "special_event"
        if report_already_published(report, status if isinstance(status, dict) else {}, publication_registry if isinstance(publication_registry, dict) else {}, manual_runs if isinstance(manual_runs, list) else []):
            row["status"] = "already_published"
            if not any(item.get('report_key') == report.get('report_key') and item.get('reason') == 'already_published' for item in skipped):
                skipped.append({**report, "decision": "skip", "reason": "already_published"})
            continue
        if report.get("report_key") in retired_keys:
            continue
        if report.get("report_id") == "aew_collision" and str(row.get("date_local")) in combined_primary_dates:
            skipped.append({**report, "decision": "skip", "reason": "combined_aew_owned_by_dynamite"})
            continue
        special_due = datetime.fromisoformat(special_expected["due_at_local"]) if special_expected else None
        if not pending_due(row, now) or (special_due and rome_time(now) < special_due):
            row["status"] = "waiting_publish_after"; waiting.append({**report, "decision": "waiting", "reason": "waiting_publish_after"})
            continue
        valid_pending = candidate_matches_report(report, weekly_cfg, str(row.get("date_local") or ""), legacy_lock=True, registry=special_cfg) if weekly_cfg else valid_pending_special(report, special_expected, reconciled_by_key)
        if not valid_pending:
            row["status"] = "invalid_canonical_identity"
            skipped.append({**report, "decision": "skip", "reason": "invalid_canonical_identity"})
            continue
        if pending_due(row, now):
            ready.append(report)
        else:
            row["status"] = "waiting_publish_after"; waiting.append({**report, "decision": "waiting", "reason": "waiting_publish_after"})
    if isinstance(pending_state, dict):
        pending_state["reports"] = pending_rows; pending_state["updated_at"] = utc_now(); write_json(PENDING_REPORTS, pending_state)

    # One identity appears once even if both current feed and queue supplied it.
    ready_by_key: dict[str, dict[str, Any]] = {}
    pending_by_key = {str(x.get("report_key")): x for x in pending_rows if isinstance(x, dict) and x.get("report_key")}
    for item in ready:
        row = pending_by_key.get(str(item.get("report_key") or ""))
        if row is not None and not pending_due(row, now):
            continue
        if item.get("report_key"):
            ready_by_key.setdefault(str(item.get("report_key")), item)
    ready = list(ready_by_key.values())
    ready_keys = set(ready_by_key)
    special_ready = [item for item in special_ready if str(item.get("report_key") or "") in ready_keys]
    waiting = list({f"{x.get('report_key')}:{x.get('reason')}": x for x in waiting}.values())

    reconciliation = {
        "activation_date": cutoff,
        "observations": observations + stale_diagnostics,
        "metrics": {
            "expected": len(expected_special),
            "detected": current_observations,
            "reconciled": len(reconciled_by_key),
            "dynamic_validated": sum(row["decision"] == "dynamic_validated" for row in observations),
            "conflicts": sum(row["decision"] in {"calendar_date_conflict", "ambiguous_event_identity"}
                             for row in observations),
            "reservations_recovered": len(recovered_keys),
            "published": len(special_already),
            "missing": len(special_missing),
        },
    }
    result = {
        "agent": "Simone",
        "version": SIMONE_VERSION,
        "generated_at": utc_now(),
        "mode": "report_director",
        "source_policy": {"version": REPORT_SOURCE_POLICY, "primary": "ringsidenews", "fallback": "wrestleview", "tertiary": "wrestlinginc", "fallback_after_local": REPORT_FALLBACK_AFTER_LOCAL, "timezone": "Europe/Rome", "locked_source_is_final": True},
        "input": {
            "massy_version": board.get("version") if isinstance(board, dict) else None,
            "report_candidates": len(report_candidates),
            "configured_reports": len(reports),
            "expected_special_events": len(expected_special),
        },
        "ready_reports": ready,
        "waiting_reports": waiting,
        "skipped_reports": skipped,
        "expected_special_events": expected_special,
        "special_ready": special_ready,
        "special_missing": special_missing,
        "special_already_published": special_already,
        "special_blocked": special_blocked,
        "effective_registry": registry_diagnostics,
        "calendar_reconciliation": reconciliation,
        "handoff": {
            "ready": len(ready),
            "waiting": len(waiting),
            "skipped": len(skipped),
            "expected_special_events": len(expected_special),
            "special_ready": len(special_ready),
            "special_missing": len(special_missing),
            "special_already_published": len(special_already),
            "special_blocked": len(special_blocked),
            "report_urls_reserved": sum(1 for x in report_candidates if x.get("url") or x.get("source_url")),
            "reports_waiting_publish_after": sum(1 for x in skipped if x.get("reason") == "waiting_publish_after"),
            "multiple_reports_processed": len(ready) if len(ready) > 1 else 0,
        },
    }
    expected_artifact = {"generated_at": result["generated_at"], "expected_special_events": expected_special, "special_ready": special_ready, "special_missing": special_missing, "special_already_published": special_already, "special_blocked": special_blocked}
    expected_artifact["calendar_reconciliation"] = reconciliation
    write_json(SIMONE_EXPECTED_EVENTS_FILE, expected_artifact)
    write_json(ARTIFACT_EXPECTED_EVENTS_FILE, expected_artifact)
    write_json(ARTIFACT_SIMONE_FILE, result)
    write_json(SIMONE_DECISIONS_FILE, result)
    print(
        "[SIMONE v95.1.1] Decisione report pronta | "
        f"ready={len(ready)} waiting={len(waiting)} skipped={len(skipped)}",
        flush=True,
    )
    return result


if __name__ == "__main__":
    out = run_simone()
    print(json.dumps(out.get("handoff", {}), ensure_ascii=False, indent=2))
