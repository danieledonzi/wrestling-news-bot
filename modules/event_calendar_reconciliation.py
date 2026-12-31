"""Validate dated special-event reports independently of Massy's routing metadata."""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, timedelta
from zoneinfo import ZoneInfo
from urllib.parse import unquote, urlsplit

from modules.simone_report_integrity import (
    TRUSTED_PROMOTIONS,
    _load,
    _parse_timestamp,
    _slug,
    candidate_date_evidence,
    is_canonical_report_source,
    matches_weekly_result_identity,
    normalize_url,
    report_source_name,
    special_event_report_identity,
    REPORTS_CONFIG,
)

CONFIRMED = {"active", "confirmed"}
VALIDATED_DECISIONS = {"calendar_confirmed", "editorial_date", "dynamic_validated"}
RESULT_HEADLINE = re.compile(
    r"^(?P<name>.+?)\s+(?P<marker>live results|results|risultati)\b"
    r"(?P<tail>(?:\s*[,|:–—()\-]\s*|\s+).*)?$", re.I,
)
RESULT_TAIL = re.compile(r"^(?:(?:and\s+)?highlights\b|(?:and\s+)?key moments\b|\d|"
                         r"january|february|march|april|may|june|july|august|september|"
                         r"october|november|december)", re.I)
SPECIAL_TYPE = re.compile(r"\b(?:ppv|ple|pay.per.view|premium live event)\b", re.I)
MULTI_NIGHT = re.compile(r"\b(?:night|part)\s+(?:[1-9]|one|two|three)\b", re.I)
WEEKLY_BRAND = re.compile(r"\b(?:raw|smackdown|nxt|dynamite|collision|rampage|impact)\b", re.I)
OUT_OF_SCOPE = re.compile(r"\b(?:kickoff|pre.show|zero hour|countdown|dark match|ratings|poll|"
                          r"reaction|backstage|review|recap|rumou?r|spoilers?)\b", re.I)


def event_name_key(value):
    return _slug(str(value or "").replace("'", "").replace("’", ""))


def event_aliases(event):
    return {event_name_key(alias).removesuffix("_results")
            for alias in [event.get("event_name"), *(event.get("aliases") or [])]
            if event_name_key(alias)}


def source_evidence(candidate):
    """Only original headline, article URL and source timestamps are retained."""
    url = str(candidate.get("url") or candidate.get("source_url") or "")
    return {
        "url": normalize_url(url) if url else "",
        "title": str(candidate.get("source_title") or candidate.get("title") or ""),
        **{field: candidate[field] for field in ("source", "published", "published_at", "updated")
           if candidate.get(field)},
    }


def special_observation(candidate):
    if not is_canonical_report_source(candidate):
        return None
    evidence = source_evidence(candidate)
    match = RESULT_HEADLINE.fullmatch(evidence["title"].strip())
    if not match:
        return None
    name = match["name"].strip(" –—-:|")
    tail = (match["tail"] or "").strip(" ,|:–—()-")
    if OUT_OF_SCOPE.search(name) or (tail and not RESULT_TAIL.match(tail)):
        return None
    return evidence, name


def _known_events(name, events):
    key = re.sub(r"_20\d{2}$", "", event_name_key(SPECIAL_TYPE.sub("", name)))
    return [event for event in events
            if key in event_aliases(event)
            or key.removeprefix(event_name_key(event.get("promotion")) + "_") in event_aliases(event)
            or any(key in event_aliases(night) for night in event.get("nights", []) if isinstance(night, dict))
            or (MULTI_NIGHT.search(name) and
                event_name_key(MULTI_NIGHT.sub("", name)) in event_aliases(event))]


def reconciliation_hint(candidate, registry):
    observation = special_observation(candidate)
    if not observation:
        return None
    _, name = observation
    if _known_events(name, [row for row in registry.get("events", []) if isinstance(row, dict)]):
        return name
    # Require explicit event-type evidence or a full date even to route an unknown
    # headline into reconciliation. The admission decision still needs two feeds.
    if _unknown_name(name) and (SPECIAL_TYPE.search(name) or re.search(r"\b20\d{2}\b", observation[0]["title"])):
        return name
    return None


def _unknown_name(name):
    promotion, _, remainder = name.partition(" ")
    if promotion.upper() not in TRUSTED_PROMOTIONS:
        return None
    event_name = SPECIAL_TYPE.sub("", remainder).strip(" –—-:|()")
    if (len(event_name_key(event_name)) < 5 or WEEKLY_BRAND.search(event_name)
            or MULTI_NIGHT.search(event_name)):
        return None
    return promotion.upper(), event_name


def _source_observed_date(source):
    stamp = _parse_timestamp(str(source.get("published") or source.get("published_at") or ""))
    if stamp and stamp.tzinfo is not None:
        return stamp.astimezone(ZoneInfo("Europe/Rome")).date().isoformat()
    return None


def _explicit_dates(evidence, reference, events, reserved_day):
    def parse(anchor):
        return candidate_date_evidence(evidence, anchor)["explicit_content_dates"]

    if reserved_day:
        return parse(reserved_day)
    # A confirmed calendar night supplies the year for an otherwise yearless
    # headline. An explicitly written year is still checked by the parser.
    scheduled = {night.get("date_local") for event in events for night in event.get("nights", [])
                 if isinstance(night, dict) and night.get("date_local")}
    matching = {day for day in scheduled if parse(day) == {day}}
    if matching:
        return matching
    current = parse(reference.isoformat())
    earliest = reference - timedelta(days=4)
    if earliest.year != reference.year and not any(earliest.isoformat() <= day <= reference.isoformat()
                                                    for day in current):
        previous = parse(earliest.isoformat())
        if len(previous) == 1 and all(earliest.isoformat() <= day <= reference.isoformat() for day in previous):
            return previous
    return current


def _numbered_night_matches(name, night_key, number=None):
    numbered = MULTI_NIGHT.search(name)
    if not numbered:
        return True
    label = numbered[0].split()[-1].lower()
    ordinal = {"one": "1", "two": "2", "three": "3"}.get(label, label)
    return str(number) == ordinal if number is not None else str(night_key).endswith("_night_" + ordinal)


def _other_numbered_nights(nights, reserved_night, reserved_date):
    return bool(isinstance(reserved_night, str) and re.search(r"_night_\d+$", reserved_night)
                and nights and all(
                    isinstance(night, dict) and re.search(r"_night_\d+$", str(night.get("night_key") or ""))
                    and night["night_key"] != reserved_night and night.get("date_local") != reserved_date
                    for night in nights
                ))


def _coverage_excluded(event):
    status = str(event.get("status") or "").lower()
    policy = str(event.get("coverage_policy") or "").lower()
    return (status not in CONFIRMED | {"expected"}
            or any(word in policy for word in ("skip", "exclude", "disabled", "manual_only", "no_report")))


def _timestamp_calendar_match(evidence, matches, reserved):
    matched, _ = special_event_report_identity(
        evidence, {"events": [event for event in matches if not _coverage_excluded(event)]},
    )
    if matched and (not reserved or matched["date_local"] == reserved.get("date_local")):
        event = next(row for row in matches if row.get("key") == matched["event_key"])
        night = next(row for row in event.get("nights", []) if isinstance(row, dict)
                     and row.get("night_key") == matched["night_key"] and row.get("date_local") == matched["date_local"])
        archived = {**{field: event.get(field) for field in ("key", "promotion", "event_name", "aliases",
                                                               "event_type", "timezone", "category_hint")},
                    "status": "confirmed", "nights": [night]}
        # A match that used the timestamp of a multi-night broadcast required
        # the configured timezone. Carry it into the archived single night.
        return matched, archived, "current"
    if not reserved:
        return None, None, None
    archived = (reserved.get("calendar_evidence") or {}).get("confirmed_night")
    if not isinstance(archived, dict) or archived.get("key") != reserved.get("event_key"):
        return None, None, None
    current = [event for event in matches if event.get("key") == archived["key"]]
    if any(_coverage_excluded(event) or (
            event.get("nights") and not _other_numbered_nights(
                event["nights"], reserved.get("night_key"), reserved.get("date_local"),
            )) for event in current):
        return None, None, None
    # A renamed event or a different matching edition may have authoritative
    # schedule information. Do not mask it with archived evidence.
    if matches and not current:
        return None, None, None
    matched, _ = special_event_report_identity(evidence, {"events": [archived]})
    if matched and matched["report_key"] == reserved.get("report_key"):
        return matched, archived, "archived"
    return None, None, None


def evaluate_candidate(candidate, registry, reference, weekly_reports, *, reserved=None):
    observation = special_observation(candidate)
    if not observation:
        return None
    evidence, name = observation
    raw_events = registry.get("events", [])
    events = [event for event in raw_events if isinstance(event, dict)]
    matches = _known_events(name, events)
    if len(matches) > 1:
        promotion_hint = name.partition(" ")[0].upper()
        promotion_matches = [row for row in matches if row.get("promotion") == promotion_hint]
        matches = promotion_matches or matches
    if reserved:
        bound = [row for row in matches if row.get("key") == reserved.get("event_key")
                 and (row.get("nights") or _coverage_excluded(row))]
        if bound:
            matches = bound
    if not matches and any(matches_weekly_result_identity(name + " Results", weekly)
                           for weekly in weekly_reports if isinstance(weekly, dict)):
        return None
    unknown = _unknown_name(name) if not matches else None
    if not matches and not unknown:
        return None
    # Extract from the headline and normalized article slug, never the timestamp.
    slug = unquote(urlsplit(evidence["url"]).path.rstrip("/").rsplit("/", 1)[-1])
    date_reference = {"title": evidence["title"] + " " + re.sub(r"[-_]+", " ", slug), "url": evidence["url"]}
    dates = _explicit_dates(date_reference, reference, matches, (reserved or {}).get("date_local"))
    if len(dates) != 1:
        if len(matches) == 1 and _coverage_excluded(matches[0]):
            return {"source": evidence, "event_name": name, "decision": "calendar_excluded",
                    "event_key": matches[0].get("key"), "observed_date": _source_observed_date(evidence)}
        # Keep the existing confirmed-calendar identity check when it can
        # validate the original source timestamp and choose a single night.
        if not dates:
            matched, archived, provenance = _timestamp_calendar_match(evidence, matches, reserved)
            if matched:
                return {**matched, "source": evidence, "date": matched["date_local"],
                        "decision": "calendar_confirmed", "confirmed_night": archived,
                        "calendar_provenance": provenance}
        return {"source": evidence, "event_name": name,
                "decision": "ambiguous_event_identity" if len(matches) > 1 else "unverified_source_date",
                "event_key": matches[0].get("key") if len(matches) == 1 else None,
                "observed_date": _source_observed_date(evidence)}
    try:
        event_date = date.fromisoformat(next(iter(dates)))
    except ValueError:
        return None
    if len(matches) > 1:
        dated_matches = [row for row in matches if any(
            isinstance(night, dict) and night.get("date_local") == event_date.isoformat()
            for night in row.get("nights", [])
        )]
        reserved_matches = [
            row for row in matches if reserved and row.get("key") == reserved.get("event_key")
            and event_date.isoformat() == reserved.get("date_local")
        ]
        if len(reserved_matches) == 1 and (not dated_matches or reserved_matches[0] in dated_matches):
            matches = reserved_matches
        elif len(dated_matches) == 1:
            matches = dated_matches
        else:
            return {"source": evidence, "event_name": name, "decision": "ambiguous_event_identity",
                    "date": event_date.isoformat(), "observed_date": _source_observed_date(evidence)}
    event = matches[0] if matches else None
    promotion, event_name = (event.get("promotion"), event.get("event_name")) if event else unknown
    key = event.get("key") if event else f"{promotion.lower()}_{event_name_key(event_name)}_{event_date.year}"
    row = {"event_key": key, "event_name": event_name, "promotion": promotion,
           "date": event_date.isoformat(), "source": evidence,
           "explicit_special_type": bool(SPECIAL_TYPE.search(name))}
    if not key or promotion not in TRUSTED_PROMOTIONS:
        return None
    if not event:
        return {**row, "decision": "uncorroborated_event"}
    row.update(aliases=[alias for alias in (event.get("aliases") or []) if isinstance(alias, str)],
               event_type=event.get("event_type"), category_hint=event.get("category_hint"))
    status = str(event.get("status") or "").lower()
    policy = str(event.get("coverage_policy") or "").lower()
    nights = [night for night in event.get("nights", []) if isinstance(night, dict)]
    if _coverage_excluded(event):
        return {**row, "decision": "calendar_excluded"}
    reserved_night = (reserved or {}).get("night_key")
    locked_night_evidence = (
        reserved_night and (reserved or {}).get("event_key") == row["event_key"]
        and (reserved or {}).get("date_local") == row["date"]
        and _numbered_night_matches(name, reserved_night)
    )
    if nights:
        same_date = [night for night in nights if night.get("date_local") == row["date"]]
        if len(same_date) == 1 and same_date[0].get("enabled", True) and same_date[0].get("night_key"):
            night_key = same_date[0]["night_key"]
            if not _numbered_night_matches(name, night_key, same_date[0].get("night_number")):
                return {**row, "decision": "calendar_date_conflict"}
            return {**row, "night_key": night_key,
                    "decision": "calendar_confirmed" if status in CONFIRMED else "editorial_date"}
        if len(same_date) > 1:
            return {**row, "decision": "ambiguous_event_identity"}
        if not same_date and locked_night_evidence and _other_numbered_nights(nights, reserved_night, row["date"]):
            return {**row, "night_key": reserved_night, "decision": "editorial_date"}
        return {**row, "decision": "calendar_excluded" if same_date else "calendar_date_conflict"}
    if locked_night_evidence:
        return {**row, "night_key": reserved_night, "decision": "editorial_date"}
    if MULTI_NIGHT.search(name) or policy.startswith("multi_night"):
        return {**row, "decision": "unverified_night"}
    return {**row, "night_key": f"{key}_main", "decision": "editorial_date"}


def reconcile_candidates(candidates, registry, reference, *, cutoff=None, pending=()):
    """Project validated sources onto the existing report queue, without changing the calendar."""
    weekly = _load(REPORTS_CONFIG, {"reports": []}).get("reports", [])
    persisted = []
    previous_by_url = {}
    reserved_identity_by_url = {}
    recovered_calendar = list(registry.get("events", []))
    for reservation in pending:
        if not isinstance(reservation, dict) or reservation.get("status") == "retired_owner_no_recovery":
            continue
        proof = reservation.get("calendar_evidence")
        if not isinstance(proof, dict) or proof.get("version") != 1:
            continue
        locked_url = source_evidence(reservation)["url"]
        if locked_url and reservation.get("canonical_source_locked") is True:
            previous_by_url[locked_url] = reservation
            if reservation.get("date_local"):
                for source in proof.get("sources", []):
                    if isinstance(source, dict) and source.get("url"):
                        reserved_identity_by_url.setdefault(source["url"], reservation)
        original = proof.get("known_event")
        day = reservation.get("date_local")
        if (locked_url and reservation.get("canonical_source_locked") is True
                and day and (reference - timedelta(days=4)).isoformat() <= day <= reference.isoformat()
                and (not cutoff or day >= cutoff)
                and isinstance(original, dict) and original.get("key")
                and not any(isinstance(event, dict) and (
                    event.get("key") == original["key"] or (
                        event.get("promotion") == original.get("promotion")
                        and event_aliases(event) & event_aliases(original)
                        and any(isinstance(night, dict) and night.get("date_local") == day
                                for night in event.get("nights", []))))
                    for event in recovered_calendar)):
            recovered_calendar.append(original)
    registry = {**registry, "events": recovered_calendar}
    for row in pending:
        proof = row.get("calendar_evidence") if isinstance(row, dict) and row.get("status") != "retired_owner_no_recovery" else None
        if not isinstance(proof, dict) or proof.get("version") != 1:
            continue
        persisted.extend(source for source in proof.get("sources", []) if isinstance(source, dict))
    groups = defaultdict(list)
    observations = []
    seen = set()
    # Check the locked article's original evidence before current feed metadata.
    # A headline/timestamp edit on the same URL cannot change its reservation.
    locked_sources = [source for source in persisted if source_evidence(source)["url"] in previous_by_url]
    for candidate in [*locked_sources, *candidates, *persisted]:
        if not isinstance(candidate, dict):
            continue
        original_url = source_evidence(candidate)["url"]
        row = evaluate_candidate(candidate, registry, reference, weekly,
                                 reserved=reserved_identity_by_url.get(original_url))
        if not row:
            continue
        day = row.get("date")
        observed_day = day or row.get("observed_date")
        if observed_day and (observed_day > reference.isoformat() or observed_day < (reference - timedelta(days=4)).isoformat()
                    or cutoff and observed_day < cutoff):
            continue
        source_url = row["source"]["url"]
        if not source_url or source_url in seen:
            continue
        seen.add(source_url)
        decision = row["decision"]
        if row.get("event_key") and day and decision in VALIDATED_DECISIONS | {"uncorroborated_event"}:
            groups[(row["event_key"], day, decision, row.get("night_key"))].append(row)
        else:
            observations.append(row)
    dates_by_event = defaultdict(set)
    for event_key, day, decision, night_key in groups:
        if decision in {"editorial_date", "uncorroborated_event"} and not re.search(r"_night_\d+$", night_key or ""):
            dates_by_event[event_key].add(day)
    eligible_coverage = defaultdict(set)
    for (event_key, day, decision, night_key), rows in groups.items():
        result = rows[0]
        if decision == "uncorroborated_event":
            if (len({report_source_name(row["source"]) for row in rows}) >= 2
                    and any(row["explicit_special_type"] for row in rows)):
                result = {**result, "decision": "dynamic_validated", "night_key": f"{event_key}_main"}
        if (len(dates_by_event[event_key]) > 1
                and decision in {"editorial_date", "uncorroborated_event"}
                and not re.search(r"_night_\d+$", night_key or "")):
            result = {**result, "decision": "calendar_date_conflict"}
            result.pop("night_key", None)
        night = result.get("night_key")
        scheduled_night = night
        for row in rows:
            previous = previous_by_url.get(row["source"]["url"])
            if (night and previous and previous.get("date_local") == day
                    and previous.get("promotion") == result["promotion"]
                    and previous.get("night_key")
                    and not re.search(r"_night_\d+$", str(night))):
                night = previous["night_key"]
                result = {**result, "night_key": night, "event_key": previous.get("event_key") or event_key}
                break
        if night and scheduled_night != night:
            result = {**result, "calendar_report_key": f"special_event_{scheduled_night}_{day.replace('-', '_')}"}
        sources = [row["source"] for row in rows]
        if night:
            report_key = f"special_event_{night}_{day.replace('-', '_')}"
            result = {**result, "report_key": report_key}
            eligible_coverage[(event_key, day)].add(report_key)
        source_authorities = {row["source"]["url"]: row.get("calendar_provenance") or result["decision"]
                              for row in rows}
        confirmed_nights = {row["source"]["url"]: row["confirmed_night"]
                            for row in rows if row.get("confirmed_night")}
        observations.append({**result, "sources": sources, "source_authorities": source_authorities,
                             "confirmed_nights_by_source": confirmed_nights})
    for observation in observations:
        keys = eligible_coverage.get((observation.get("event_key"), observation.get("date")), set())
        if not observation.get("report_key") and len(keys) == 1:
            observation["related_report_key"] = next(iter(keys))
    # Different validation paths can establish the same night. Keep all eligible
    # URLs together and retain their individual date authorities for audit.
    by_report = {}
    diagnostics = []
    for row in observations:
        if row["decision"] not in VALIDATED_DECISIONS:
            diagnostics.append(row)
            continue
        key = row["report_key"]
        current = by_report.get(key)
        if current is None:
            by_report[key] = row
            continue
        preferred = row if row["decision"] == "calendar_confirmed" and (
            current["decision"] != "calendar_confirmed" or row.get("calendar_provenance") == "current"
        ) else current
        by_report[key] = {
            **preferred,
            "sources": [*current["sources"], *row["sources"]],
            "source_authorities": {**current["source_authorities"], **row["source_authorities"]},
            "confirmed_nights_by_source": {**current["confirmed_nights_by_source"], **row["confirmed_nights_by_source"]},
        }
        calendar_key = current.get("calendar_report_key") or row.get("calendar_report_key")
        if calendar_key:
            by_report[key]["calendar_report_key"] = calendar_key
    return [*diagnostics, *by_report.values()]
