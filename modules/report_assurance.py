"""Read-only report coverage for the existing watchdog and calendar email."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
import html
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

ROME = ZoneInfo("Europe/Rome")
PREFIX = "report_assurance:"
INACTIVE = {"cancelled", "canceled", "postponed", "excluded", "retired", "disabled"}
PROBLEM_DECISIONS = {
    "calendar_date_conflict", "ambiguous_event_identity", "uncorroborated_event",
    "unverified_source_date", "unverified_night",
}


def _published_keys(history, publications, snapshot):
    keys = {key for key, row in history.items() if isinstance(row, dict) and row.get("wp_post_id")}
    keys.update(row.get("report_key") for row in publications.get("items", [])
                if isinstance(row, dict) and row.get("wp_post_id") and row.get("status", "published") == "published")
    keys.update(row.get("report_key") for row in snapshot.get("special_already_published", []))
    return keys


def _source_incident_key(source_url):
    url = urlsplit(str(source_url or ""))
    if url.hostname and url.path:
        return f"source:{url.hostname.removeprefix('www.')}{url.path.rstrip('/')}"
    return None


def closed_report_keys(history, publications, snapshot, pending, calendar=None, source_events=None):
    closed = _published_keys(history, publications, snapshot)
    pending_rows = [row for row in pending.get("reports", []) if isinstance(row, dict)]
    closed.update(row.get("report_key") for row in pending_rows if row.get("status") in {
        "retired_owner_no_recovery", "published", "already_published",
    })
    excluded_events = set()
    for event in (calendar or {}).get("events", []):
        if str(event.get("status") or "").lower() not in INACTIVE:
            continue
        if event.get("key"):
            excluded_events.add(event["key"])
        for night in event.get("nights", []):
            if night.get("night_key") and night.get("date_local"):
                closed.add(f"special_event_{night['night_key']}_{night['date_local'].replace('-', '_')}")
        closed.update(row.get("report_key")
                      for row in [*pending_rows, *snapshot.get("expected_special_events", [])]
                      if event.get("key") and row.get("event_key") == event["key"])
    closed.update(key for key, event in (source_events or {}).items() if event in excluded_events)
    # A source-keyed incident closes once its identity is established or
    # authoritative calendar evidence excludes its known event.
    reconciliation = snapshot.get("calendar_reconciliation") or {}
    for observation in reconciliation.get("observations", []):
        if (observation.get("report_key") or observation.get("event_key") in excluded_events
                or (observation.get("decision") == "calendar_excluded"
                    and not observation.get("outside_current_feed"))):
            closed.update(_source_incident_key(source.get("url"))
                          for source in observation.get("sources", [observation.get("source") or {}]))
    closed.discard(None)
    history_rows = [{**row, "report_key": row.get("report_key") or key}
                    for key, row in history.items() if isinstance(row, dict)]
    records = [*pending_rows, *history_rows, *publications.get("items", [])]
    for row in records:
        if isinstance(row, dict) and row.get("report_key") in closed:
            closed.add(_source_incident_key(row.get("source_url") or row.get("normalized_url")))
    closed.discard(None)
    return closed


def retained_report_issues(previous, current_coverage, closed):
    """Keep unresolved incidents after the coverage window without hiding late closure."""
    return {key: value for key, value in previous.items()
            if key.startswith(PREFIX)
            and key[len(PREFIX):] not in current_coverage
            and key[len(PREFIX):] not in closed
            and key[len(PREFIX):].replace("source:www.", "source:", 1) not in closed}


def _due(day, clock):
    try:
        return datetime.combine(date.fromisoformat(day) + timedelta(days=1), clock, ROME)
    except (TypeError, ValueError):
        return None


def _canonical_key(observation):
    day = observation.get("date")
    event = observation.get("event_key")
    if day and observation.get("report_key"):
        return observation["report_key"]
    if day and event:
        return f"special_event_{event}_main_{day.replace('-', '_')}"
    if observation.get("observed_date") and observation.get("decision") in PROBLEM_DECISIONS:
        return _source_incident_key((observation.get("source") or {}).get("url"))
    return None


def _diagnosis(reservation, publisher, observed, infrastructure):
    decision = observed.get("decision")
    status = publisher.get("status") or reservation.get("status")
    if decision == "calendar_date_conflict":
        return "conflitto data calendario e fonte", "Riconciliazione", "Verificare data e calendario"
    if decision in PROBLEM_DECISIONS or status in {"invalid_canonical_identity", "identity_collision"}:
        return "fonte trovata, identità da verificare", "Simone", "Verificare identità e fonte originale"
    if infrastructure or status == "wp_not_ready":
        return "errore infrastrutturale", "VPS/WordPress", "Verificare il prossimo ciclo e il preflight"
    if status in {"deferred_model_contract", "publish_error", "waiting_source_completion", "deferred_by_safety_cap"}:
        return "report bloccato dal publisher", "Simone Publisher", "Verificare esito e ripresa ordinaria"
    if reservation or observed.get("source"):
        return "fonte disponibile, pubblicazione in sospeso", "Simone", "Verificare la prenotazione e l'ultimo ciclo"
    return "fonte assente", "Massy", "Verificare i feed delle tre fonti autorizzate"


def coverage(snapshot, pending, history, publications, latest, calendar, now, *, infrastructure=False):
    """Classify due coverage from authoritative local evidence, without I/O."""
    now = now.astimezone(ROME)
    reconciliation = snapshot.get("calendar_reconciliation") or {}
    cutoff = reconciliation.get("activation_date")
    if not cutoff:
        return {}
    published = _published_keys(history, publications, snapshot)
    reservations = {
        row["report_key"]: row for row in pending.get("reports", [])
        if isinstance(row, dict) and row.get("report_key") and (
            row.get("canonical_source_locked") or row.get("status") in {
                "invalid_canonical_identity", "retired_owner_no_recovery", "published", "already_published",
            })
    }
    outcomes = {row["report_key"]: row for row in latest.get("results", [])
                if isinstance(row, dict) and row.get("report_key")}
    schedule = {row["report_key"]: row for row in snapshot.get("expected_special_events", [])}
    closed_sources = closed_report_keys(history, publications, snapshot, pending, calendar)
    observations = {}
    for observation in reconciliation.get("observations", []):
        if observation.get("related_report_key"):
            # A rejected URL is diagnostic when a separate source independently
            # establishes coverage of the same event night.
            continue
        key = _canonical_key(observation)
        if key and key.startswith("source:") and key in closed_sources:
            continue
        if observation.get("decision") == "calendar_date_conflict":
            competing = [scheduled_key for scheduled_key, row in schedule.items()
                         if row.get("event_key") == observation.get("event_key")]
            if len(competing) == 1:
                key = competing[0]
        if key and (key not in observations or not observation.get("outside_current_feed")):
            observations[key] = observation
    # A stale newsroom snapshot can omit an event entirely. Use the calendar
    # directly for confirmed obligations, sharing keys with the ordinary run.
    excluded = set()
    calendar_deadlines = {}
    for event in calendar.get("events", []):
        event_key = event.get("key")
        status = str(event.get("status") or "").lower()
        if status in INACTIVE:
            excluded.add(event_key)
        if status not in {"confirmed", "active"}:
            continue
        for night in event.get("nights", []):
            day = night.get("date_local")
            night_key = night.get("night_key")
            if not night_key or not day:
                continue
            key = f"special_event_{night_key}_{day.replace('-', '_')}"
            adopted = next((k for k, item in observations.items() if item.get("calendar_report_key") == key), key)
            if night.get("enabled", True):
                schedule.setdefault(adopted, {**event, "date": day})
                calendar_deadlines[adopted] = {"publish_after": night.get("report_publish_after_local")
                                               or calendar.get("default_report_publish_after_local")}
            else:
                excluded.add(adopted)
    output = {}
    for key in schedule.keys() | observations.keys() | {key for key in reservations if key.startswith("special_event_")}:
        expected = schedule.get(key, {})
        observed = observations.get(key, {})
        reserved = reservations.get(key, {})
        publisher = outcomes.get(key, {})
        day = expected.get("date") or reserved.get("date_local") or observed.get("date")
        observed_day = observed.get("observed_date")
        check = _due(day, time(9))
        if not check and observed_day:
            observed_check = _due(observed_day, time(9))
            if observed_check:
                check = observed_check - timedelta(days=1)
        # Do not backfill alerts for old events or for dates before release.
        if (not check or (day or observed_day) < cutoff or check.date() < now.date() - timedelta(days=3)
                or check.date() > now.date() + timedelta(days=1)):
            continue
        deadlines = []
        for record in (expected, reserved, calendar_deadlines.get(key, {})):
            if not (record.get("publish_after") and day):
                continue
            try:
                clock = time.fromisoformat(record["publish_after"])
                publish_day = record.get("publish_date_local")
                deadlines.append(datetime.combine(date.fromisoformat(publish_day), clock, ROME)
                                 if publish_day else _due(day, clock))
            except (TypeError, ValueError):
                continue
        embargo = max((deadline for deadline in deadlines if deadline), default=check)
        state = reserved.get("status")
        event_key = expected.get("event_key") or expected.get("key") or observed.get("event_key") or reserved.get("event_key")
        source = reserved.get("source_url") or publisher.get("source_url") or (observed.get("source") or {}).get("url")
        if (state == "retired_owner_no_recovery" or key in excluded or event_key in excluded or
                observed.get("decision") == "calendar_excluded"):
            outcome, component, action = "evento escluso o cancellato", "Calendario", "Nessuna"
        elif key in published or state in {"published", "already_published"}:
            outcome, component, action = "pubblicato", "Registro pubblicazioni", "Nessuna"
        elif now < max(check, embargo):
            outcome, component, action = "attesa legittima", "Simone", "Attendere l'orario previsto"
        else:
            outcome, component, action = _diagnosis(reserved, publisher, observed, infrastructure)
        output[key] = {
            "event_key": event_key,
            "event": expected.get("event_name") or observed.get("event_name") or reserved.get("event_name") or key,
            "date": day or f"da confermare, fonte rilevata il {observed_day}",
            "status": outcome, "source": source, "reservation": state or "assente",
            "reason": (f"Data della fonte {observed.get('date')}" if observed.get("decision") == "calendar_date_conflict"
                       else publisher.get("reason") or observed.get("decision")
                       or reserved.get("identity_reason") or outcome),
            "component": component, "action": action,
            "assurance_deadline": max(check.replace(hour=10), embargo).isoformat(),
            "alert": now >= check.replace(hour=10) and action != "Nessuna" and outcome != "attesa legittima",
        }
    return output


def _norm(value):
    return re.sub(r"[^a-z0-9]+", " ", html.unescape(str(value or "")).lower().replace("’", "").replace("\x27", "")).strip()


def _public_identity(row, post):
    """Verify event/date and report nature in public metadata. Never use a
    successful HTTP response alone as proof that the right report exists."""
    title = _norm((post.get("title") or {}).get("rendered"))
    if post.get("status") != "publish" or not title:
        return False
    if not re.search(r"\b(risultati|report|highlights)\b", title):
        return False
    if re.search(r"\b(spoiler|preview|pronostici)\b", title):
        return False
    event = _norm(row.get("event"))
    if not event or event not in title:
        return False
    try:
        day = date.fromisoformat(row["date"])
    except (ValueError, KeyError, TypeError):
        return False
    months = ("gennaio","febbraio","marzo","aprile","maggio","giugno",
              "luglio","agosto","settembre","ottobre","novembre","dicembre")
    date_pattern = rf"\b0?{day.day}\s+{months[day.month-1]}\s+{day.year}\b"
    return bool(re.search(date_pattern, title)) and bool(re.sub(
        r"<[^>]*>", "", (post.get("content") or {}).get("rendered", "")).strip())


def verify_public_coverage(rows, history, publications, fetch_post, previous=None, *, limit=8):
    """Bounded public read. Unknown transport outcome is not evidence of loss.
    Two consecutive definitive failures are needed before escalation.
    Never writes WP, never re-elects sources or publishes another report.
    """
    previous = previous or {}
    checks = {}
    records = {key: value for key, value in history.items() if isinstance(value, dict)}
    for record in publications.get("items", []):
        if isinstance(record, dict) and record.get("report_key") and not records.get(record["report_key"], {}).get("wp_post_id"):
            records[record["report_key"]] = record
    # Prefer due windows, avoid filling the budget with future or historical rows.
    candidates = [(key, row) for key, row in rows.items() if row["status"] == "pubblicato"]
    for key, row in sorted(candidates, key=lambda pair: pair[1]["date"], reverse=True)[:limit]:
        record = records.get(key, {})
        post_id = record.get("wp_post_id")
        if not str(post_id or "").isdigit():
            checks[key] = {"status": "unverified", "reason": "missing_publication_id", "failures": 0}
            continue
        try:
            status, post = fetch_post(int(post_id))
        except Exception:
            status, post = "unavailable", {}
        completion = record.get("report_completion") or {}
        certificate = (completion.get("version") == "totem-r01-completion-v1"
                       and completion.get("report_key") == key and completion.get("date") == row.get("date")
                       and (not row.get("event_key") or completion.get("event_key") == row.get("event_key")))
        if status == "ok" and _public_identity(row, post):
            # Public identity + source-completion contract, not an independent
            # word-by-word verification of all match outcomes.
            checks[key] = {"status": "verified" if certificate else "public_identity_only",
                           "wp_post_id": int(post_id), "published_at": record.get("published_at"), "failures": 0}
        elif status == "missing" or status == "ok":
            prior = previous.get(key) or {}
            failures = (int(prior.get("failures", 0)) if prior.get("wp_post_id") == int(post_id) else 0)+1
            checks[key] = {"status": "mismatch", "reason": "missing_public_post" if status == "missing" else "public_identity_mismatch",
                           "wp_post_id": int(post_id), "failures": failures}
        else:
            checks[key] = {"status": "unverified", "reason": "public_probe_unavailable",
                           "wp_post_id": int(post_id), "failures": 0}
    return checks


def apply_public_checks(rows, checks, now=None):
    for key, row in rows.items():
        if row.get("status") != "pubblicato":
            continue
        check = checks.get(key, {"status": "unverified", "reason": "probe_budget_or_no_record"})
        row["public_verification"] = check
        if now is not None and row.get("assurance_deadline"):
            try:
                if now < datetime.fromisoformat(row["assurance_deadline"]):
                    continue
            except (TypeError, ValueError):
                continue
        if check["status"] == "mismatch" and check.get("failures", 0) >= 2:
            row.update(status="report pubblico non verificato", component="Report Assurance",
                       action="Verificare il post e la copertura; non ripubblicare automaticamente",
                       reason=check["reason"], alert=True)
    return rows


def update_coverage_ledger(previous, rows, now):
    """Persistent event-night observations, not a reconstruction of past events."""
    ledger = dict(previous or {})
    for key, row in rows.items():
        if not key.startswith("special_event_") or not row.get("assurance_deadline"):
            continue
        old = ledger.get(key, {})
        ledger[key] = {**old, **{field: row.get(field) for field in
                        ("event", "event_key", "date", "status", "assurance_deadline")},
                       "first_seen": old.get("first_seen") or now.isoformat(),
                       "last_seen": now.isoformat(),
                       "public_verification": row.get("public_verification") or old.get("public_verification")}
    return ledger


def weekly_coverage_summary(ledger, now):
    start = now.astimezone(ROME).date()-timedelta(days=7)
    end = now.astimezone(ROME).date()
    totals = {"due":0,"verified":0,"public_identity_only":0,"missing_or_partial":0,
              "unverified":0,"late":0,"timeliness_unknown":0,"excluded":0}
    for row in ledger.values():
        try:
            event_day = date.fromisoformat(row["date"])
            deadline = datetime.fromisoformat(row["assurance_deadline"])
            if not start <= event_day < end or deadline > now:
                continue
        except (ValueError,TypeError,KeyError):
            continue
        if row.get("status") == "evento escluso o cancellato":
            totals["excluded"] += 1
            continue
        totals["due"] += 1
        check = row.get("public_verification") or {}
        if row.get("status") == "pubblicato" and check.get("status") == "verified":
            totals["verified"] += 1
            try:
                published = datetime.fromisoformat(check["published_at"].replace("Z","+00:00"))
                if published.tzinfo is None:
                    raise ValueError("timezone missing")
                totals["late"] += int(published > deadline)
            except (ValueError,TypeError,KeyError,AttributeError):
                totals["timeliness_unknown"] += 1
        elif row.get("status") == "pubblicato":
            totals["public_identity_only" if check.get("status") == "public_identity_only" else "unverified"] += 1
        else:
            totals["missing_or_partial"] += 1
    return {"window_start":start.isoformat(),"window_end_exclusive":end.isoformat(),
            "observed_obligations_only":True, **totals,
            "verified_rate":totals["verified"]/totals["due"] if totals["due"] else None}


def alert_text(key, row):
    return (f"{row['event']} ({row['date']}) | {key} | {row['status']} | "
            f"fonte {row['source'] or 'assente'} | prenotazione {row['reservation']} | "
            f"motivo {row['reason']} | {row['component']} | {row['action']}")


def notification_delta(issues, previous, last_sent, now):
    new = set(issues) - set(previous)
    recovered = set(previous) - set(issues)
    repeat = any(not key.startswith(PREFIX) for key in issues) and (
        not last_sent or now - last_sent >= timedelta(hours=6))
    return new, recovered, repeat


def calendar_report_lines(calendar, snapshot):
    days = datetime.now(ROME).date().isoformat()
    lines = ["", "== Copertura newsroom =="]
    for event in calendar.get("events", []):
        status = str(event.get("status") or "")
        nights = [str(night.get("date_local") or "") for night in event.get("nights", [])
                  if night.get("enabled", True)]
        if status in {"confirmed", "active"} and any(day >= days for day in nights):
            lines.append(f"- Confermato: {event.get('promotion')} {event.get('event_name')} ({', '.join(nights)})")
        elif status == "expected" and not nights:
            lines.append(f"- In attesa di data: {event.get('promotion')} {event.get('event_name')}")
    reconciliation = snapshot.get("calendar_reconciliation") or {}
    for row in reconciliation.get("observations", []):
        lines.append(f"- {row.get('event_name')} ({row.get('date') or 'data da verificare'}): {row['decision']}")
    for field, label in (("special_already_published", "Pubblicato"), ("special_ready", "Fonte pronta"),
                         ("special_missing", "Copertura in sospeso")):
        lines.extend(f"- {label}: {row.get('event_name')} ({row.get('date')})"
                     for row in snapshot.get(field, []))
    return lines
