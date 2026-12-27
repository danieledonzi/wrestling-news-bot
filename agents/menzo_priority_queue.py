"""Persistent MUST/SHOULD handoff; only confirmed publication or terminal decisions drain it."""
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Mapping

from agents import menzo_policy_v93_15 as menzo
from agents.news_scheduling import is_successful_news_publication


def queue_path() -> Path:
    return Path(menzo.SOFTPOOL_FILE).with_name('menzo_priority_queue.json')


def _key(row: Mapping[str, Any]) -> str:
    return menzo.source_key(str(row.get('url') or row.get('source_url') or ''))


def _class(row: Mapping[str, Any]) -> str:
    return str((row.get('editorial_director') or {}).get('editorial_class') or '')


def _read() -> list[dict[str, Any]]:
    path = queue_path()
    if not path.exists():
        return []
    value = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(value, dict) or not isinstance(value.get('items'), list):
        raise ValueError('invalid_priority_queue')
    return value['items']


def _published_keys() -> set[str]:
    raw = menzo.load_json(menzo.publisher_history_file(), {})
    rows = raw.values() if isinstance(raw, dict) else raw if isinstance(raw, list) else []
    return {_key(row) for row in rows if isinstance(row, dict)
            and is_successful_news_publication(row) and not row.get('dry_run')}


def _write(rows: list[dict[str, Any]]) -> None:
    path = queue_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps({'version': 1, 'updated_at': menzo.utc_now(), 'items': rows},
                                    ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)


def discard_terminal(rows: list[dict[str, Any]]) -> None:
    """Persist validated terminal decisions even when sibling processing fails."""
    terminal = {_key(row) for row in rows if row.get('decision_authority') in
                {'editorial_director', 'deterministic_exact_duplicate', 'semantic_duplicate_gate'}}
    if not terminal:
        return
    queued = _read()
    remaining = [row for row in queued if _key(row) not in terminal]
    if len(remaining) != len(queued):
        _write(remaining)


def augment_board(board: Mapping[str, Any]) -> dict[str, Any]:
    """Retry strong candidates even when the feed no longer contains their URL."""
    result = copy.deepcopy(dict(board))
    published = _published_keys()
    closed = menzo.terminal_skip_memory()
    from agents import menzo_primary_classification_store as primary
    frozen = primary.load()
    queued = [row for row in _read() if _key(row) not in published and _key(row) not in closed]
    # Reconcile historical promotions against the first primary authority without
    # reviving closed/published URLs or discarding an eligible original soft item.
    restored_soft = []
    retained = []
    for row in queued:
        entry = frozen.get(_key(row))
        if entry:
            row['editorial_director'] = {**row.get('editorial_director', {}),
                **primary.decision(entry, row.get('candidate_id')), 'policy_version': entry.get('policy_version'),
                'classified_at': entry.get('classified_at'), 'first_seen_at': entry.get('first_seen_at')}
        if _class(row) in {'MUST_PUBLISH', 'SHOULD_PUBLISH'}:
            retained.append(row)
        elif _class(row) == 'PUBLISHABLE_SOFT' and entry:
            row.update(decision='defer', priority='medium')
            row.setdefault('soft_board_first_seen_at', entry.get('first_seen_at') or menzo.utc_now())
            restored_soft.append(row)
    if restored_soft:
        pool = json.loads(Path(menzo.SOFTPOOL_FILE).read_text(encoding='utf-8')) if Path(menzo.SOFTPOOL_FILE).exists() else {'items': []}
        if not isinstance(pool, dict) or not isinstance(pool.get('items'), list):
            raise ValueError('invalid_soft_pool')
        items = {_key(row): row for row in pool['items'] if _key(row) not in closed}
        for row in restored_soft:
            items.setdefault(_key(row), row)
        menzo.write_json(Path(menzo.SOFTPOOL_FILE), {**pool, 'items': list(items.values())})
    queued = retained
    _write(queued)
    by_key = {_key(row): copy.deepcopy(row) for row in queued}
    feed_keys = set()
    for row in board.get('news_candidates_for_menzo', []):
        if not isinstance(row, dict) or _key(row) in published or _key(row) in closed:
            continue
        key = _key(row)
        feed_keys.add(key)
        prior = by_key.get(key, {})
        by_key[key] = {**prior, **copy.deepcopy(row)}
        if prior.get('priority_queue_first_seen_at'):
            by_key[key]['priority_queue_first_seen_at'] = prior['priority_queue_first_seen_at']
    queued_by_key = {_key(row): row for row in queued}
    for key, row in by_key.items():
        prior = queued_by_key.get(key)
        if prior and all(row.get(field) == prior.get(field) for field in ('title', 'summary', 'canonical_source_body')):
            row['_priority_queue_editorial'] = copy.deepcopy(prior.get('editorial_director', {}))
        else:
            row.pop('_priority_queue_editorial', None)
    # A downstream outage must not let queue growth permanently exceed Active's
    # candidate guard. Keep overflow on disk and retry within current headroom.
    from agents.menzo_editorial_director_shadow import MAX_CANDIDATES
    headroom = max(0, MAX_CANDIDATES - len(feed_keys))
    retry_keys = [key for key in by_key if key not in feed_keys][:headroom]
    admitted_keys = feed_keys | set(retry_keys)
    result['news_candidates_for_menzo'] = [row for key, row in by_key.items() if key in admitted_keys]
    result['priority_queue_reintroduced'] = sum(key in queued_by_key for key in admitted_keys)
    result['priority_queue_waiting_capture_capacity'] = len(queued_by_key.keys() - admitted_keys)
    return result


def schedule(projected: dict[str, Any], snapshot: Mapping[str, Any]) -> None:
    """Reserve capacity for strong news before the soft board and persist overflow."""
    from agents.bob import dynamic_article_capacity
    now = str(snapshot.get('observation_timestamp') or menzo.utc_now())
    published = _published_keys()
    closed = menzo.terminal_skip_memory()
    by_key = {_key(row): copy.deepcopy(row) for row in _read() if _key(row) not in published and _key(row) not in closed}
    for section in ('skipped', 'pending'):
        for row in projected.get(section, []):
            # New validated primary decisions supersede an old queue entry.
            if row.get('decision_authority') in {'editorial_director', 'deterministic_exact_duplicate',
                                                'semantic_duplicate_gate'}:
                by_key.pop(_key(row), None)
    selected = projected.get('selected', [])
    selected = [row for row in selected if _key(row) not in closed]
    strong = [row for row in selected if _class(row) in {'MUST_PUBLISH', 'SHOULD_PUBLISH'}]
    for row in strong:
        key = _key(row)
        prior = by_key.get(key, {})
        row['priority_queue_first_seen_at'] = str(prior.get('priority_queue_first_seen_at') or
                                                 row.get('priority_queue_first_seen_at') or now)
        row['editorial_director']['first_seen_at'] = row['priority_queue_first_seen_at']
        row.pop('_priority_queue_editorial', None)
        by_key[key] = copy.deepcopy(row)
    must = [row for row in strong if _class(row) == 'MUST_PUBLISH']
    should = [row for row in strong if _class(row) == 'SHOULD_PUBLISH']
    # Factual show identity is scheduling metadata; Gemini still owns the class.
    def order(row):
        live = bool((row.get('show_report_id') or row.get('event_report_key') or row.get('special_event_match'))
                    and not row.get('corresponding_report_published'))
        return (not (row.get('editorial_director') or {}).get('coverage_priority', False),
                not live, row.get('priority_queue_first_seen_at', now))
    should.sort(key=order)
    capacity, reason = dynamic_article_capacity(projected, should)
    from agents import editorial_publication_policy as pressure
    count = pressure.published_count(now=now)
    reserved = count + len(must)
    kept, deferred, rejected = [], [], []
    for row in should:
        rejection = pressure.rejection_reason(row, reserved)
        if rejection:
            rejected.append(pressure.terminal_skip(row, rejection, reserved, stage='before_translation'))
            by_key.pop(_key(row), None)
        elif len(kept) < max(0, capacity):
            kept.append(row)
            reserved += 1
        else:
            deferred.append(row)
    projected.setdefault('skipped', []).extend(rejected)
    menzo.save_hard_skips({'skipped': rejected})
    projected.setdefault('postprocess', {})['publication_pressure'] = {
        'policy_version': pressure.POLICY_VERSION, 'window_hours': 24,
        'published_news_24h': count, 'reserved_after_strong': reserved,
        'soft_stop': pressure.SOFT_STOP, 'ordinary_should_stop': pressure.ORDINARY_SHOULD_STOP,
        'priority_should_stop': pressure.PRIORITY_SHOULD_STOP,
        'should_priority_selected': sum(pressure.coverage_priority(row) for row in kept),
        'terminal_skipped': [{'url': row.get('url') or row.get('source_url'),
            'editorial_class': pressure.primary_class(row), 'reason': row['reason'],
            'coverage_priority': pressure.coverage_priority(row),
            'projected_news_count': row['publication_pressure']['projected_news_count']}
            for row in rejected]}

    projected['selected'] = must + kept + [row for row in selected if row not in strong]
    for row in deferred:
        row['decision'] = 'defer'
        row['scheduling_override'] = {'reason': 'should_wait_capacity', 'final_action': 'DEFER',
                                      'original_recommended_action': 'SELECT'}
        projected.setdefault('pending', []).append(row)
    projected.setdefault('postprocess', {}).update(
        priority_queue_size=len(by_key), should_deferred_capacity=len(deferred),
        strong_ordinary_capacity=capacity, strong_capacity_reason=reason,
        should_deferred_urls=[row.get('url') or row.get('source_url') for row in deferred])
    _write(list(by_key.values()))
