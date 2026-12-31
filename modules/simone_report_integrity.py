"""Deterministic v95.13.1 report reservation, registry and cleanup helpers."""
from __future__ import annotations

import copy
import json
import re
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[1]
SEED_REGISTRY = ROOT / "config" / "special_events.json"
REPORTS_CONFIG = ROOT / "config" / "reports_v92.json"
EFFECTIVE_REGISTRY = ROOT / "state" / "newsroom" / "special_events_effective.json"
PENDING_REPORTS = ROOT / "state" / "newsroom" / "simone_pending_reports.json"
SCHEDULE_REPORT_DIR = ROOT / "reports"
SCHEDULE_RUNTIME_DIR = ROOT / "state" / "newsroom" / "special_events_schedule_runtime"
SUSPENDED_EVENT_STATUSES = {"cancelled", "canceled", "postponed", "excluded", "retired", "disabled"}
TRUSTED_PROMOTIONS = {"WWE", "AEW", "TNA", "ROH", "AAA"}
CANONICAL_REPORT_SOURCE = "ringsidenews"
FALLBACK_REPORT_SOURCE = "wrestleview"
TERTIARY_REPORT_SOURCE = "wrestlinginc"
FALLBACK_REPORT_SOURCES = {FALLBACK_REPORT_SOURCE, TERTIARY_REPORT_SOURCE}
REPORT_FALLBACK_AFTER_LOCAL = "08:30"
REPORT_SOURCE_POLICY = "ringside_until_0830_wrestleview_wrestlinginc_v2"
LEGACY_REPORT_SOURCE_POLICY = "ringside_until_0830_wrestleview_v1"
REFRESH_INTERVAL = timedelta(hours=20)
REFRESH_TIMEOUT_SECONDS = 75
ARTIFACT_CLOCK_SKEW = timedelta(minutes=10)
ECA_CALENDAR_VERSION = "eca-calendar-v1"


def _load(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _write(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def normalize_url(url: str) -> str:
    p = urlsplit((url or "").strip())
    query = [(k, v) for k, v in parse_qsl(p.query) if not k.lower().startswith("utm_") and k.lower() not in {"fbclid", "gclid"}]
    return urlunsplit(((p.scheme or "https").lower(), p.netloc.lower(), p.path.rstrip("/") or "/", urlencode(query), ""))


def _slug(value: str) -> str:
    return re.sub(r"_+", "_", re.sub(r"[^a-z0-9]+", "_", value.lower())).strip("_")


def source_identity_text(entry: dict[str, Any]) -> str:
    """Use the original headline and article slug, never routing folders or our title."""
    title = str(entry.get('source_title') or entry.get('title') or '')
    slugs = [unquote(urlsplit(str(entry.get(field) or '')).path.rstrip('/').rsplit('/', 1)[-1])
             for field in ('url', 'source_url')]
    return ' '.join([title, *slugs])


def is_canonical_report_source(entry: dict[str, Any], *, legacy_lock: bool = False) -> bool:
    sources = {CANONICAL_REPORT_SOURCE, *FALLBACK_REPORT_SOURCES}
    if legacy_lock and entry.get("canonical_source_locked") is True and entry.get("canonical_identity") == "wrestlinginc_results":
        sources.add("wrestlinginc")
    host = (urlsplit(str(entry.get("url") or entry.get("source_url") or "")).hostname or "").lower().removeprefix("www.")
    source = host.removesuffix(".com")
    if source not in sources or host != f"{source}.com" or str(entry.get("source") or source).lower() != source:
        return False
    if legacy_lock and source in FALLBACK_REPORT_SOURCES and not (source == TERTIARY_REPORT_SOURCE and entry.get("canonical_source_locked") is True and entry.get("canonical_identity") == "wrestlinginc_results" and not entry.get("source_selection_policy")):
        # An old pending row is not proof that fallback was elected on time.
        # Only our durable, deadline-bound reservation can establish this lock.
        try:
            selected_at = _parse_timestamp(str(entry.get("discovered_at") or ""))
            deadline = report_fallback_deadline(str(entry.get("date_local") or entry.get("date") or ""))
            if (entry.get("canonical_source_locked") is not True or
                    entry.get("source_selection_policy") not in ({REPORT_SOURCE_POLICY, LEGACY_REPORT_SOURCE_POLICY} if source == FALLBACK_REPORT_SOURCE else {REPORT_SOURCE_POLICY}) or
                    selected_at is None or selected_at.tzinfo is None or selected_at < deadline):
                return False
        except (ValueError, TypeError):
            return False
    # TOTEM-R01: preliminary material is not a complete Results report for
    # EITHER canonical source. In particular, taping spoilers from the
    # preferred Ringside source cannot establish an immutable URL lock.
    # Inspect only the original headline/slug, not body text or generated titles.
    explicit = _slug(source_identity_text(entry)).replace("_", " ")
    return not bool(re.search(r"\b(?:spoilers?|quick results|preview|predictions?)\b", explicit))


def report_source_name(entry: dict[str, Any]) -> str:
    return (urlsplit(str(entry.get("url") or entry.get("source_url") or "")).hostname or "").lower().removeprefix("www.").removesuffix(".com")


def report_fallback_deadline(date_iso: str) -> datetime:
    day = datetime.strptime(date_iso, "%Y-%m-%d").date() + timedelta(days=1)
    hour, minute = map(int, REPORT_FALLBACK_AFTER_LOCAL.split(":"))
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=ZoneInfo("Europe/Rome"))


def choose_report_source(candidates: list[dict[str, Any]], date_iso: str,
                         now: datetime | None = None) -> dict[str, Any] | None:
    """Elect once: timely Ringside, then Wrestleview, then WrestlingInc after the deadline.

    Callers pass already identity-validated candidates. Existing locks are handled
    before this election. A timestamp proves timely Ringside publication even if
    the next scheduled scan occurs after 08:30. Missing dates cannot prove that.
    With no clock this is an identity-only query, never fallback authorization.
    """
    primary = [c for c in candidates if report_source_name(c) == CANONICAL_REPORT_SOURCE]
    if now is None:
        return next(iter(primary), None)
    rome = ZoneInfo("Europe/Rome")
    now = now.replace(tzinfo=rome) if now.tzinfo is None else now.astimezone(rome)
    deadline = report_fallback_deadline(date_iso)
    if now <= deadline and primary:
        return primary[0]
    for candidate in primary:
        raw = candidate.get("published") or candidate.get("published_at")
        try:
            published = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            try:
                published = parsedate_to_datetime(str(raw))
            except (TypeError, ValueError, IndexError):
                continue
        if published.tzinfo is not None and published <= deadline:
            return candidate
    if now >= deadline:
        return next((c for source in (FALLBACK_REPORT_SOURCE, TERTIARY_REPORT_SOURCE) for c in candidates if report_source_name(c) == source), None)
    return None


def weekly_result_identities(report: dict[str, Any]) -> set[str]:
    """Build the configured, explicitly result-oriented identities for a weekly show."""
    identities: set[str] = set()
    show_name = _slug(str(report.get("show_name") or "")).replace("_", " ")
    if show_name:
        identities.add(f"{show_name} results")
    for keyword in report.get("match_keywords", []):
        phrase = _slug(str(keyword or "")).replace("_", " ")
        if re.search(r"\b(results|risultati)\b", phrase, re.I):
            identities.add(phrase)
    return {phrase for phrase in identities if phrase}


def matches_full_show_branded_weekly_identity(explicit: str, report: dict[str, Any]) -> bool:
    """Match a bounded branded edition only after the complete show name."""
    blob = _slug(explicit).replace("_", " ")
    show_name = _slug(str(report.get("show_name") or "")).replace("_", " ")
    return bool(show_name and re.search(rf"\b{re.escape(show_name)}(?:\s+[a-z0-9]+){{1,3}}\s+(?:results?|risultati)\b", blob))


def matches_weekly_result_identity(explicit: str, report: dict[str, Any], *, allow_branded_modifier: bool = True, allow_special_editions: bool = True) -> bool:
    """Match a weekly results identity only against explicit title/URL material."""
    blob = _slug(explicit).replace("_", " ")
    if any(re.search(rf"\b{re.escape(identity)}\b", blob) for identity in weekly_result_identities(report)):
        return True
    if allow_special_editions:
        for alias in report.get("special_edition_aliases", []):
            name = _slug(str(alias)).replace("_", " ")
            if name and re.search(rf"\b{re.escape(name)}(?:\s+week\s+\d+)?\s+(?:results|risultati)\b", blob):
                return True
    if not allow_branded_modifier:
        return False
    # Branded editions retain the full configured show identity but can place a
    # short event modifier before "Results" (for example, "Rebel Heart").  Keep
    # this deliberately bounded and do not apply it to broad keyword aliases.
    return matches_full_show_branded_weekly_identity(explicit, report)



def weekly_special_override(report: dict[str, Any], date_iso: str, registry: dict[str, Any]) -> dict[str, Any] | None:
    """A confirmed special broadcast owns the weekly slot on that exact date."""
    for event in registry.get("events", []):
        if (not isinstance(event, dict) or event.get("status") not in {"confirmed", "active"}
                or report.get("id") not in (event.get("replaces_weekly_report_ids") or [])):
            continue
        if any(isinstance(n, dict) and n.get("enabled", True) and n.get("date_local") == date_iso
               for n in event.get("nights", [])):
            return event
    return None

def _nights(key: str, dates: list[str], promotion: str, name: str) -> list[dict[str, Any]]:
    dates = sorted(set(dates))
    many = len(dates) > 1
    return [{"night_key": f"{key}_night_{i}" if many else f"{key}_main", "label": f"Night {i}" if many else "Main show", "date_local": date, "report_publish_after_local": "06:30", "enabled": True, "aliases": [f"{name} results", f"{promotion} {name} results"]} for i, date in enumerate(dates, 1)]


def _proposal_event(row: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    promotion = str(row.get("promotion") or "").upper()
    dates = sorted(set(str(x) for x in (row.get("dates") or []) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(x))))
    name = str(row.get("event_name") or "").strip()
    if not dates:
        return None, "missing_concrete_date"
    try:
        if len({date.fromisoformat(d).year for d in dates}) != 1:
            return None, "ambiguous_or_mixed_year"
    except ValueError:
        return None, "invalid_calendar_date"
    explicit = set(re.findall(r"\b20\d{2}\b", str(row.get("raw_date") or "")))
    if explicit and explicit != {d[:4] for d in dates}:
        return None, "date_year_conflict"
    if promotion not in TRUSTED_PROMOTIONS:
        return None, "excluded_promotion" if promotion else "missing_promotion"
    if not dates:
        return None, "missing_concrete_date"
    if not name:
        return None, "missing_event_name"
    key = f"{promotion.lower()}_{_slug(name)}_{dates[0][:4]}"
    return {"key": key, "promotion": promotion, "brand": row.get("brand") or promotion, "event_name": name, "aliases": sorted(set([name, f"{promotion} {name}"] + list(row.get("aliases") or []))), "status": "confirmed", "coverage_policy": "multi_night_report_and_post_event_freeze" if len(dates) > 1 else "report_and_post_event_freeze", "category_hint": "World" if promotion == "AAA" else promotion, **({"replaces_weekly_report_ids": ["aaa_on_fox"], "timezone": "America/Mexico_City"} if promotion == "AAA" else {}), "nights": _nights(key, dates, promotion, name), "venue": row.get("venue"), "location": row.get("location"), "source": row.get("source") or "trusted_structured_schedule", "last_verified_at_utc": datetime.now(timezone.utc).isoformat()}, "trusted_dated_event"


def _event_year(event):
    match = re.search(r"_(20\d{2})$", str(event.get("key") or ""))
    if match:
        return match.group(1)
    years = {str(n.get("date_local") or "")[:4] for n in event.get("nights", []) if n.get("date_local")}
    return next(iter(years)) if len(years) == 1 else None


def _night_dates(event):
    return {n["date_local"]: n for n in event.get("nights", [])
            if isinstance(n, dict) and n.get("date_local")}


def _merge_calendar_nights(target, candidate):
    """Retain identities, curated dates and embargoes. Source omission is not cancellation."""
    old, new = _night_dates(target), _night_dates(candidate)
    if not old:
        target["nights"] = _nights(target["key"], sorted(new), target["promotion"], target["event_name"])
        return "confirmed_new_dates"
    if set(new) <= set(old):
        return "confirmed_or_partial_retained"
    # Add only a corroborated, contiguous extension of a known programme.
    # An unrelated date (including a reschedule) needs explicit owner evidence.
    union = sorted(set(old) | set(new))
    if not set(old) & set(new) or union[0] != min(old):
        return "calendar_date_conflict_retained"
    if any((date.fromisoformat(b)-date.fromisoformat(a)).days > 7 for a,b in zip(union, union[1:])):
        return "calendar_date_conflict_retained"
    # A newly inserted night would renumber an existing obligation.
    if union[:len(old)] != sorted(old):
        return "calendar_date_conflict_retained"
    for i, day in enumerate(union, 1):
        if day in old:
            continue
        row = _nights(target["key"], union, target["promotion"], target["event_name"])[i-1]
        if any(n.get("night_key") == row["night_key"] for n in target.get("nights", [])):
            return "calendar_date_conflict_retained"
    for i, day in enumerate(union, 1):
        if day not in old:
            target.setdefault("nights", []).append(_nights(
                target["key"], union, target["promotion"], target["event_name"])[i-1])
        else:
            night = old[day]
            night["night_number"] = i
            if night.get("label") == "Main show":
                night["label"] = f"Night {i}"
            night["aliases"] = sorted(set(night.get("aliases", []) + [
                f"{target['event_name']} Night {i}", f"{target['promotion']} {target['event_name']} Night {i}"]))
    target["coverage_policy"] = "multi_night_report_and_post_event_freeze"
    return "new_night_preserved_identity"


def build_effective_registry(seed: dict[str, Any], proposals: Iterable[dict[str, Any]], *, prior=None) -> tuple[dict[str, Any], dict[str, Any]]:
    effective = copy.deepcopy(seed)
    events = effective.setdefault("events", [])
    by_key = {str(e.get("key")): e for e in events if isinstance(e, dict)}
    diagnostics: dict[str, Any] = {"accepted": [], "skipped": [], "ambiguous": [], "retained": []}
    # Only import previous runtime dates that were validated under ECA. Legacy
    # snapshots may contain precisely the wrong-year defects being migrated.
    if isinstance(prior, dict) and prior.get("eca_calendar_version") == ECA_CALENDAR_VERSION:
        for old in prior.get("events", []):
            if not isinstance(old, dict) or not old.get("key") or old.get("status") not in {"confirmed", "active"}:
                continue
            current = by_key.get(old["key"])
            if current is None:
                saved = copy.deepcopy(old)
                events.append(saved); by_key[old["key"]] = saved
            elif current.get("status") not in SUSPENDED_EVENT_STATUSES and (
                    current.get("status") == "expected" or
                    set(_night_dates(current)) <= set(_night_dates(old))):
                # Curated changes and individual night flags win.
                old_nights = copy.deepcopy(old.get("nights", []))
                curated = _night_dates(current)
                current["nights"] = [{**n, **curated.get(n.get("date_local"), {})} for n in old_nights]
                current["status"] = "confirmed"
            else:
                continue
            diagnostics["retained"].append({"key": old["key"], "reason": "prior_confirmed_obligation"})
    for row in proposals:
        event, reason = _proposal_event(row)
        if event is None:
            diagnostics["skipped"].append({"event_name": row.get("event_name"), "promotion": row.get("promotion"), "reason": reason})
            continue
        exact = by_key.get(event["key"])
        aliases = {_slug(str(event.get("event_name") or "")), *(_slug(str(a)) for a in event.get("aliases", []))}
        possible = [e for e in events if isinstance(e, dict) and str(e.get("promotion") or "").upper() == event["promotion"]
                    and _event_year(e) == _event_year(event) and bool(aliases & {_slug(str(e.get("event_name") or "")), *(_slug(str(a)) for a in e.get("aliases", []))})]
        if exact is None and len(possible) > 1:
            diagnostics["ambiguous"].append({"event_name": event["event_name"], "matches": [e.get("key") for e in possible]})
            continue
        target = exact or (possible[0] if possible else None)
        if target is None:
            event["calendar_evidence"] = [{"source_url": row.get("source_url"), "raw_date": row.get("raw_date"),
                                          "date_evidence": row.get("date_evidence", []), "dates": sorted(_night_dates(event))}]
            events.append(event); by_key[event["key"]] = event
        elif str(target.get("status") or "").lower() in SUSPENDED_EVENT_STATUSES:
            diagnostics["skipped"].append({"key": target.get("key"), "reason": "curated_event_suspended"})
            continue
        elif any(word in str(target.get("coverage_policy") or "").lower() for word in ("skip", "exclude", "disabled", "manual_only", "no_report")):
            diagnostics["skipped"].append({"key": target.get("key"), "reason": "curated_coverage_excluded"})
            continue
        else:
            reason = _merge_calendar_nights(target, event)
            if reason == "calendar_date_conflict_retained":
                diagnostics["ambiguous"].append({"key": target.get("key"), "reason": reason,
                                                  "retained_dates": sorted(_night_dates(target)), "candidate_dates": sorted(_night_dates(event))})
                continue
            target["status"] = "confirmed"
            if target.get("coverage_policy") == "await_manual_confirmation":
                target["coverage_policy"] = event["coverage_policy"]
            target["aliases"] = sorted(set(list(target.get("aliases") or []) + list(event["aliases"])))
            evidence = {"source_url": row.get("source_url"), "raw_date": row.get("raw_date"),
                        "date_evidence": row.get("date_evidence", []), "dates": sorted(_night_dates(event))}
            if evidence not in target.setdefault("calendar_evidence", []):
                target["calendar_evidence"].append(evidence)
            target["last_verified_at_utc"] = event["last_verified_at_utc"]
        diagnostics["accepted"].append({"key": (target or event).get("key"), "reason": reason})
    effective["eca_calendar_version"] = ECA_CALENDAR_VERSION
    return effective, diagnostics


def _schedule_files() -> list[Path]:
    files = list(SCHEDULE_RUNTIME_DIR.glob("special_events_wikipedia_schedule_layer_*.json"))
    files.extend(SCHEDULE_REPORT_DIR.glob("special_events_wikipedia_schedule_layer_*.json"))
    return files


def _artifact_generated_at(path: Path) -> datetime | None:
    raw = _load(path, {})
    value = str(raw.get("generated_at_utc") or "") if isinstance(raw, dict) else ""
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            return None
        return parsed.astimezone(timezone.utc)
    except Exception:
        return None


def _newest_valid_artifact(paths: Iterable[Path], now: datetime) -> tuple[Path | None, datetime | None]:
    valid = []
    for path in paths:
        generated_at = _artifact_generated_at(path)
        if generated_at is None or generated_at > now + ARTIFACT_CLOCK_SKEW:
            continue
        valid.append((generated_at, path))
    if not valid:
        return None, None
    generated_at, path = max(valid, key=lambda item: item[0])
    return path, generated_at


def _generate_schedule_artifact() -> Path:
    """Run only the trusted schedule collector, isolated from newsroom publishing."""
    SCHEDULE_RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [sys.executable, str(ROOT / "tools" / "special_events_wikipedia_schedule_layer.py"), "--repo-dir", str(ROOT), "--report-dir", str(SCHEDULE_RUNTIME_DIR)],
        check=True, timeout=REFRESH_TIMEOUT_SECONDS, capture_output=True, text=True,
    )
    files = list(SCHEDULE_RUNTIME_DIR.glob("special_events_wikipedia_schedule_layer_*.json"))
    path, _generated_at = _newest_valid_artifact(files, datetime.now(timezone.utc))
    if path is None:
        raise RuntimeError("schedule generator produced no JSON artifact")
    return path


def load_effective_registry(now: datetime | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    now = now or datetime.now(timezone.utc)
    seed = _load(SEED_REGISTRY, {})
    prior = _load(EFFECTIVE_REGISTRY, {})
    if isinstance(prior, dict) and isinstance(prior.get("events"), list) and isinstance(seed, dict):
        prior_events = {row.get("key"): row for row in prior["events"] if isinstance(row, dict)}
        suspensions_changed = False
        for event in seed.get("events", []):
            if (not isinstance(event, dict) or not event.get("key")
                    or str(event.get("status") or "").lower() not in SUSPENDED_EVENT_STATUSES):
                continue
            cached = prior_events.get(event["key"])
            if cached is None:
                prior["events"].append(copy.deepcopy(event))
                suspensions_changed = True
            elif cached.get("status") != event["status"] or cached.get("nights") != event.get("nights", []):
                cached.update(status=event["status"], nights=copy.deepcopy(event.get("nights", [])))
                suspensions_changed = True
        if suspensions_changed:
            _write(EFFECTIVE_REGISTRY, prior)
    refreshed = str(prior.get("refreshed_at_utc") or "") if isinstance(prior, dict) else ""
    try:
        age = now - datetime.fromisoformat(refreshed.replace("Z", "+00:00"))
    except Exception:
        age = REFRESH_INTERVAL + timedelta(seconds=1)
    legacy_runtime_dates = (prior.get("eca_calendar_version") != ECA_CALENDAR_VERSION and any(
        isinstance(e, dict) and e.get("source") in {"trusted_structured_schedule", "wikipedia_schedule_auto_applied"}
        for e in prior.get("events", []))) if isinstance(prior, dict) else False
    if isinstance(prior, dict) and prior.get("events") and age < REFRESH_INTERVAL and not legacy_runtime_dates:
        # A fresh runtime cache can predate newly curated static metadata (for example
        # an event timezone). Rehydrate only missing non-runtime fields from the seed
        # so cached schedule/state remains authoritative while new curated metadata is
        # immediately available after a deploy.
        seed_events = {
            str(event.get("key")): event
            for event in seed.get("events", []) if isinstance(event, dict) and event.get("key")
        } if isinstance(seed, dict) else {}
        runtime_owned = {"status", "nights", "venue", "location", "source", "last_verified_at_utc"}
        changed = False
        known_keys = {str(e.get("key")) for e in prior.get("events", []) if isinstance(e, dict)}
        for key, curated in seed_events.items():
            if key not in known_keys:
                prior["events"].append(copy.deepcopy(curated))
                changed = True
        for event in prior.get("events", []):
            if not isinstance(event, dict):
                continue
            curated = seed_events.get(str(event.get("key") or ""))
            if not isinstance(curated, dict):
                continue
            for field, value in curated.items():
                if field in runtime_owned or value is None or field in event:
                    continue
                event[field] = copy.deepcopy(value)
                changed = True
        if changed:
            _write(EFFECTIVE_REGISTRY, prior)
        return prior, {"effective_registry_source": "prior_runtime_state", "refresh_status": "fresh_cache", "artifact_generated_at_utc": prior.get("artifact_generated_at_utc")}
    files = _schedule_files()
    artifact: Path | None = None
    artifact_generated_at: datetime | None = None
    refresh_status = "refresh_used_existing_fresh_artifact"
    newest_artifact, newest_generated_at = _newest_valid_artifact(files, now)
    if (newest_artifact is not None and newest_generated_at is not None and timedelta(0) <= now - newest_generated_at < REFRESH_INTERVAL
            and _load(newest_artifact, {}).get("schema_version") != "v94_wikipedia_schedule_layer_2_3"):
        artifact, artifact_generated_at = newest_artifact, newest_generated_at
    else:
        try:
            artifact = _generate_schedule_artifact()
            artifact_generated_at = _artifact_generated_at(artifact)
            if artifact_generated_at is None or artifact_generated_at > now + ARTIFACT_CLOCK_SKEW or now - artifact_generated_at >= REFRESH_INTERVAL:
                raise RuntimeError("generated schedule artifact has invalid or stale generated_at_utc")
            refresh_status = "refresh_generated_new_artifact"
        except Exception as exc:
            if isinstance(prior, dict) and prior.get("events"):
                return prior, {"effective_registry_source": "prior_runtime_state", "refresh_status": "refresh_failed_using_prior_state", "refresh_error": str(exc)[:500], "artifact_generated_at_utc": newest_generated_at.isoformat() if newest_generated_at else None}
            return seed, {"effective_registry_source": "static_fallback", "refresh_status": "refresh_failed_using_static_fallback", "refresh_error": str(exc)[:500], "artifact_generated_at_utc": newest_generated_at.isoformat() if newest_generated_at else None}
    if artifact:
        raw = _load(artifact, {})
        proposals = raw.get("events") or raw.get("proposals") or raw.get("schedule") or []
        if isinstance(proposals, list) and (proposals or not isinstance(prior, dict) or not prior.get("events")):
            effective, diag = build_effective_registry(seed, [x for x in proposals if isinstance(x, dict)], prior=prior)
            effective["refreshed_at_utc"] = now.isoformat()
            effective["artifact_generated_at_utc"] = artifact_generated_at.isoformat() if artifact_generated_at else None
            effective["runtime_diagnostics"] = diag
            _write(EFFECTIVE_REGISTRY, effective)
            return effective, {"effective_registry_source": "refreshed_structured_schedule", "refresh_status": refresh_status, "schedule_artifact": str(artifact), "artifact_generated_at_utc": artifact_generated_at.isoformat() if artifact_generated_at else None, **diag}
    if isinstance(prior, dict) and prior.get("events"):
        return prior, {"effective_registry_source": "prior_runtime_state", "refresh_status": "refresh_failed_using_prior_state", "refresh_error": "invalid_schedule_artifact", "artifact_generated_at_utc": artifact_generated_at.isoformat() if artifact_generated_at else None}
    return seed, {"effective_registry_source": "static_fallback", "refresh_status": "refresh_failed_using_static_fallback", "refresh_error": "invalid_schedule_artifact", "artifact_generated_at_utc": artifact_generated_at.isoformat() if artifact_generated_at else None}


REPORT_WORDS = re.compile(r"\b(results?|risultati|live[\s-]+results?)\b", re.I)

MONTH_NUMBERS = {name.lower(): number for number, names in enumerate(((), ("january", "jan"), ("february", "feb"), ("march", "mar"), ("april", "apr"), ("may",), ("june", "jun"), ("july", "jul"), ("august", "aug"), ("september", "sep", "sept"), ("october", "oct"), ("november", "nov"), ("december", "dec"))) for name in names}


def _parse_timestamp(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except Exception:
        try:
            return parsedate_to_datetime(value)
        except Exception:
            return None


def candidate_date_evidence(entry: dict[str, Any], expected_date: str, *, timezone_name: str | None = None, allow_utc_fallback: bool = True) -> dict[str, Any]:
    """Apply explicit-date evidence first, then timezone-normalized feed timestamps."""
    try:
        expected = datetime.strptime(expected_date, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return {"matches": False, "explicit_content_dates": set(), "feed_timestamp_dates": set()}
    content = source_identity_text(entry)
    explicit: set[str] = set()
    for year, month, day in re.findall(r"\b(20\d{2})[-/](\d{1,2})[-/](\d{1,2})\b", content):
        explicit.add(f"{int(year):04d}-{int(month):02d}-{int(day):02d}")
    for month, day, year in re.findall(r"(?<!\d)(\d{1,2})/(\d{1,2})/(20\d{2}|\d{2})(?!\d)", content):
        explicit.add(f"{int(year) if len(year) == 4 else 2000 + int(year):04d}-{int(month):02d}-{int(day):02d}")
    for month, day in re.findall(r"(?<!\d[-/])(?<![\d/])(\d{1,2})[/-](\d{1,2})(?![/\d])", content):
        explicit.add(f"{expected.year:04d}-{int(month):02d}-{int(day):02d}")
    month_pattern = "|".join(sorted(MONTH_NUMBERS, key=len, reverse=True))
    for month, day, year in re.findall(rf"\b({month_pattern})\s+(\d{{1,2}})(?:,?\s+(20\d{{2}}))?\b", content, re.I):
        explicit.add(f"{int(year) if year else expected.year:04d}-{MONTH_NUMBERS[month.lower()]:02d}-{int(day):02d}")
    stamps = {_parse_timestamp(str(entry.get(k) or "")) for k in ("published", "published_at", "updated")}
    event_tz = None
    if timezone_name:
        try:
            event_tz = ZoneInfo(timezone_name)
        except Exception:
            event_tz = None
    if event_tz is not None:
        feed_dates = {stamp.astimezone(event_tz).date().isoformat() for stamp in stamps if stamp is not None}
    elif allow_utc_fallback:
        feed_dates = {stamp.date().isoformat() for stamp in stamps if stamp is not None}
    else:
        feed_dates = set()
    legacy_wi = report_source_name(entry) == TERTIARY_REPORT_SOURCE and entry.get("canonical_source_locked") is True and entry.get("canonical_identity") == "wrestlinginc_results" and not entry.get("source_selection_policy")
    if report_source_name(entry) in FALLBACK_REPORT_SOURCES and not explicit and not legacy_wi:
        matches = False  # Publication time cannot establish a fallback show's date.
    elif explicit:
        matches = expected.isoformat() in explicit
        if report_source_name(entry) in FALLBACK_REPORT_SOURCES:
            matches = matches and explicit == {expected.isoformat()}
    else:
        next_date = (expected + timedelta(days=1)).isoformat()
        matches = bool(feed_dates & {expected.isoformat(), next_date})
    return {"matches": matches, "explicit_content_dates": explicit, "feed_timestamp_dates": feed_dates}


def explicit_special_results_identity(raw: str, aliases: Iterable[str]) -> bool:
    """An event name immediately qualifying Results outranks a weekly brand, not a contextual mention."""
    blob = _slug(raw).replace("_", " ")
    # Never match across the title/slug boundary following an earlier Results.
    first = re.search(r"\b(?:results|risultati)\b", blob)
    if first is None:
        return False
    blob = blob[:first.end()]
    for alias in aliases:
        name = _slug(str(alias)).replace("_", " ").removesuffix(" results")
        if len(name) < 4:
            continue
        if re.search(rf"\b{re.escape(name)}(?: (?:wwe|raw|nxt|smackdown|aew|dynamite|collision)){{0,2}} (?:results|risultati)\b", blob):
            return True
        # Explicit parenthetical naming of a separate same-day broadcast.
        if re.search(rf"\(\s*{re.escape(name)}\s*,\s*(?:2nd|second)\s+(?:raw|nxt|smackdown|dynamite|collision)\s+of the day\s*\)", raw, re.I):
            return True
    return False


def configured_special_event_identity(entry: dict[str, Any], registry: dict[str, Any], *, results_required: bool = False) -> tuple[dict[str, Any] | None, str]:
    """Identify an event solely through the configured registry identity contract."""
    raw = source_identity_text(entry)
    explicit_report = bool(re.search(r"\bresults\b|\brisultati\b", raw, re.I))
    if results_required and not explicit_report:
        return None, "rejected_non_results_event_article"
    weekly_cfg = _load(REPORTS_CONFIG, {"reports": []})
    weekly_conflict = any(isinstance(weekly, dict) and matches_weekly_result_identity(raw, weekly, allow_branded_modifier=False, allow_special_editions=False) for weekly in weekly_cfg.get("reports", [])) if isinstance(weekly_cfg, dict) else False
    blob = _slug(raw).replace("_", " ")
    matches: list[tuple[int, dict[str, Any]]] = []
    for event in registry.get("events", []):
        if not isinstance(event, dict) or str(event.get("status") or "").lower() not in {"confirmed", "active"}:
            continue
        event_aliases = [event.get("event_name")] + list(event.get("aliases") or [])
        enabled_nights = [night for night in event.get("nights", [])
                          if isinstance(night, dict) and night.get("enabled", True)]
        multi_night = len(enabled_nights) > 1
        event_timezone = str(event.get("timezone") or "").strip() or None
        for night in event.get("nights", []):
            if not isinstance(night, dict) or not night.get("enabled", True):
                continue
            night_aliases = list(night.get("aliases") or [])
            aliases = event_aliases + night_aliases
            hits = sorted({str(a) for a in aliases if a and len(_slug(str(a))) >= 4 and _slug(str(a)).replace("_", " ") in blob}, key=len, reverse=True)
            if not hits or (weekly_conflict and not explicit_special_results_identity(raw, aliases)):
                continue
            night_date = str(night.get("date_local") or "")
            date_evidence = candidate_date_evidence(
                entry,
                night_date,
                timezone_name=event_timezone,
                allow_utc_fallback=not multi_night,
            )
            if not date_evidence["matches"]:
                continue
            explicit_dates = date_evidence["explicit_content_dates"]
            feed_dates = date_evidence["feed_timestamp_dates"]
            try:
                next_date = (datetime.strptime(night_date, "%Y-%m-%d").date() + timedelta(days=1)).isoformat()
            except ValueError:
                next_date = ""
            exact_feed_date = night_date in feed_dates
            next_day_feed_date = bool(next_date and next_date in feed_dates)
            timestamp_compatible = exact_feed_date or next_day_feed_date
            night_alias_hit = next((hit for hit in hits if hit in night_aliases), None)
            timestamp_score = 120 if exact_feed_date else (100 if next_day_feed_date else 0)
            score = len(_slug(hits[0])) + (200 if night_date in explicit_dates else 0) + timestamp_score + (50 if night_alias_hit else 0)
            metadata = {
                "event_key": event.get("key"), "night_key": night.get("night_key"),
                "report_key": f"special_event_{night.get('night_key')}_{night_date.replace('-', '_')}",
                "date_local": night_date,
                "publish_after": night.get("report_publish_after_local") or registry.get("default_report_publish_after_local") or "06:30",
                "category_hint": event.get("category_hint") or event.get("promotion"),
                "event_name": event.get("event_name"), "promotion": event.get("promotion"),
                "event_type": event.get("event_type"), "report_type": "special_event",
                "aliases": sorted({str(alias) for alias in aliases if alias}),
                "match_evidence": {"strong_alias": hits[0], "night_alias": night_alias_hit, "alias_hits": hits, "explicit_content_dates": sorted(explicit_dates), "feed_timestamp_dates": sorted(feed_dates), "explicit_date_match": night_date in explicit_dates, "feed_timestamp_compatible": timestamp_compatible, "feed_timestamp_exact_date": exact_feed_date, "promotion_support": str(event.get("promotion") or "").lower() in blob},
            }
            matches.append((score, metadata))
    matches.sort(key=lambda item: item[0], reverse=True)
    if not matches or (len(matches) > 1 and matches[0][0] == matches[1][0]):
        return None, "ambiguous_event_match" if matches else "rejected_conflicting_weekly_identity" if weekly_conflict else "event_alias_not_found"
    return matches[0][1], ("special_event_report_identity_match" if results_required else
                           "configured_special_event_identity_match")


def special_event_report_identity(entry: dict[str, Any], registry: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    """Identify a configured special-event results page, regardless of source."""
    return configured_special_event_identity(entry, registry, results_required=True)


def dynamic_special_event_match(entry: dict[str, Any], registry: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    """Return a configured special-event match only for the canonical source."""
    if not is_canonical_report_source(entry):
        return None, "waiting_for_canonical_results_source"
    match, reason = special_event_report_identity(entry, registry)
    if match is None:
        return None, reason
    return {**match, "canonical_identity": f"{report_source_name(entry)}_results"}, "canonical_results_match"


def reserve_report(candidate: dict[str, Any], identity: dict[str, Any], *, now: datetime, pending_path: Path = PENDING_REPORTS) -> dict[str, Any]:
    """Reserve a validated source without allowing later URLs to reopen selection."""
    state = _load(pending_path, {"reports": []}); rows = state.get("reports", []) if isinstance(state, dict) else []
    url = normalize_url(str(candidate.get("url") or candidate.get("source_url") or "")); key = str(identity.get("report_key") or "")
    locked = next((r for r in rows if isinstance(r, dict) and r.get("report_key") == key and r.get("canonical_source_locked") is True and r.get("status") not in {"published", "already_published"}), None)
    if locked is None and report_source_name(candidate) in FALLBACK_REPORT_SOURCES:
        day = str(identity.get("date_local") or identity.get("date") or "")
        rome = ZoneInfo("Europe/Rome")
        local = now.replace(tzinfo=rome) if now.tzinfo is None else now.astimezone(rome)
        if local < report_fallback_deadline(day):
            raise ValueError("Fallback report cannot be reserved before 08:30 Europe/Rome")
    existing = next((r for r in rows if isinstance(r, dict) and r.get("report_key") == key and r.get("normalized_url") == url), None)
    if existing is None:
        existing = {**identity, "source_url": url, "normalized_url": url, "source": candidate.get("source"), "source_title": candidate.get("title"), "published": candidate.get("published"), "published_at": candidate.get("published_at"), "updated": candidate.get("updated"), "discovered_at": now.isoformat(), "source_selection_policy": REPORT_SOURCE_POLICY, "status": "waiting_publish_after", "last_checked_at": None, "readiness": None, "retry_count": 0}
        rows.append(existing)
    else:
        for field, value in identity.items():
            if value is not None:
                existing[field] = value
    if locked is None:
        if existing.get("status") not in {"published", "already_published"}:
            existing["status"] = "waiting_publish_after"
        existing["canonical_source_locked"] = True
        existing["identity_reason"] = "canonical_source_locked"
    elif locked is not existing:
        existing["canonical_source_locked"] = False
        existing["status"] = "later_canonical_candidate_ignored"
        existing["identity_reason"] = "later_canonical_candidate_ignored"
        existing["locked_source_url"] = locked.get("source_url")
    state = {"updated_at": now.isoformat(), "reports": rows}; _write(pending_path, state)
    return locked or existing


OUTCOME_RE = re.compile(r"\b(defeated|defeats|winner|won|retained|retains|pinfall|submission|disqualification|via pin|via submission|new champion)\b", re.I)
RESULT_HEADING_RE = re.compile(r"\b(?:match\s+\d+\s*[:\-]|(?:official\s+)?result|winner)\s*[:\-]", re.I)
PREVIEW_RE = re.compile(r"\b(will face|scheduled|tonight['’]?s card|announced card|previously|last week|previous event|background|storyline|is set to|will challenge)\b", re.I)


def report_readiness(blocks: Iterable[Any]) -> dict[str, Any]:
    texts = [str(b.get("text") or "") if isinstance(b, dict) else BeautifulSoup(str(b), "html.parser").get_text(" ", strip=True) for b in blocks]
    current_units = historical = headings = 0
    for index, text in enumerate(texts):
        if PREVIEW_RE.search(text):
            historical += len(OUTCOME_RE.findall(text)); continue
        heading = bool(RESULT_HEADING_RE.search(text))
        outcome = bool(OUTCOME_RE.search(text))
        adjacent_heading = index > 0 and bool(RESULT_HEADING_RE.search(texts[index - 1])) and not PREVIEW_RE.search(texts[index - 1])
        if heading: headings += 1
        if (heading and outcome) or (outcome and adjacent_heading) or (outcome and re.search(r"\b(?:via|by)\s+(?:pinfall|submission|disqualification)|\bretained\s+(?:the|his|her)\s+title\b", text, re.I)):
            current_units += 1
    ready = current_units >= 2
    return {"ready": ready, "reason": "ready_complete_results" if ready else "waiting_source_completion", "evidence": {"current_result_units": current_units, "structured_result_headings": headings, "historical_outcome_markers_excluded": historical}}


INTRO_RE = re.compile(r"^(?:welcome to (?:wrestling inc\.?['’]?s|our) (?:live coverage|results)(?:\s+for)?|this is wrestling inc\.?['’]?s (?:live coverage|results)|wrestling inc\.? will provide live coverage|coverage begins at)\b", re.I)
BIO_SIGNALS = [re.compile(x, re.I) for x in [r"ringside news", r"(?:cover(?:ing|s)|writes?) wrestling news|(?:si occupa|scrive) di news di wrestling", r"(?:nearly |for )?\w+ years|da .+ anni", r"articles? (?:have been )?(?:picked up|featured)|articoli (?:sono stati )?(?:ripresi|pubblicati)", r"\b(?:TMZ|Forbes|The Sun)\b"]]


def is_author_bio(text: str, *, explicit_container: bool = False) -> bool:
    hits = sum(bool(p.search(text or "")) for p in BIO_SIGNALS)
    return hits >= (2 if explicit_container else 3)


def cleanup_blocks(blocks: list[dict[str, Any]], source: str = "") -> tuple[list[dict[str, Any]], dict[str, int]]:
    out = list(blocks); intro = bio = 0
    if "wrestlinginc" in _slug(source):
        while out[:1] and INTRO_RE.search(str(out[0].get("text") or "").strip()): out.pop(0); intro += 1
    # Only trailing prose is considered unless the scraper explicitly identified a bio container.
    for i in range(len(out) - 1, max(-1, len(out) - 7), -1):
        block = out[i]; explicit = "author" in str(block.get("class") or block.get("type") or "").lower()
        if is_author_bio(str(block.get("text") or ""), explicit_container=explicit): out.pop(i); bio += 1
    return out, {"wrestlinginc_intro_blocks_removed": intro, "author_bio_blocks_removed": bio}


def cleanup_rendered_html(content: str, source: str = "") -> tuple[str, dict[str, int]]:
    soup = BeautifulSoup(content or "", "html.parser"); removed = 0
    blocks = soup.find_all(["p", "div", "section", "aside"], recursive=False)
    for i, node in enumerate(list(blocks)):
        text = node.get_text(" ", strip=True); classes = " ".join(node.get("class", []))
        if (i < 3 and "wrestlinginc" in _slug(source) and INTRO_RE.search(text)) or is_author_bio(text, explicit_container="author" in classes.lower()): node.decompose(); removed += 1
    return str(soup), {"final_boilerplate_blocks_removed": removed}
