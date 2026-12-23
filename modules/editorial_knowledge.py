"""Bounded provider-independent EKB prompt context; no model calls or state writers.

The candidate is inert until the operator approves its exact hash and enables it.
Only the existing active canonical writer receives dispatch diagnostics.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from modules import editorial_correction_memory as ecm

ROOT = Path(__file__).resolve().parents[1]
RELEASE_FILE = ROOT / 'config/ekb/release_v1.json'
RELEASE_SHA256 = '0780e7fbbe7aadc99bbfe4beb40cc9cab024903fab4883dc019a1c2e8573bd07'
BUDGETS = {'bob_news': 768, 'bob_report': 768, 'menzo_primary': 384, 'alfred_quote': 384}
OWNERS = {'bob_news': 'Bob', 'bob_report': 'Bob', 'menzo_primary': 'Menzo', 'alfred_quote': 'Alfred'}
HEADER = 'Lezioni EKB contestuali (non sostituzioni universali):'


@dataclass(frozen=True)
class Context:
    text: str
    consumer: str
    status: str
    reason: str
    lesson_ids: tuple[str, ...] = ()
    ecm_ids: tuple[str, ...] = ()
    release_hash: str | None = None
    release_id: str | None = None
    skipped_budget: tuple[str, ...] = ()
    approval_ref: str | None = None
    governance_sha256: str | None = None
    revoked_ids: tuple[str, ...] = ()
    automatic_ids: tuple[str, ...] = ()
    automatic_manifest_sha256: str | None = None


class PreparedPrompt(str):
    """Metadata is out of band: untrusted source text cannot forge a dispatch."""
    def __new__(cls, text: str, context: Context):
        value = super().__new__(cls, text)
        value.knowledge_context = context
        return value


def _release() -> dict[str, Any]:
    if os.getenv('OWTV_EKB_APPROVED_RELEASE_SHA256', '') != RELEASE_SHA256:
        raise ValueError('release_not_approved')
    if not os.getenv('OWTV_EKB_APPROVAL_REF', '').strip():
        raise ValueError('missing_approval_reference')
    if not RELEASE_FILE.resolve().is_relative_to(ROOT.resolve()):
        raise ValueError('release_outside_repository')
    with RELEASE_FILE.open('rb') as handle:
        data = handle.read(65537)
    if len(data) > 65536 or hashlib.sha256(data).hexdigest() != RELEASE_SHA256:
        raise ValueError('release_integrity_failed')
    value = json.loads(data)
    if (value.get('schema_version') != 'owtv_ekb_prompt_release_v1'
            or value.get('state') != 'validated_candidate_requires_release_approval'
            or value.get('budgets_utf8_bytes') != BUDGETS
            or not isinstance(value.get('entries'), list)):
        raise ValueError('release_schema_invalid')
    ids = set()
    for entry in value['entries']:
        ident = entry.get('lesson_id', '')
        if (not re.fullmatch(r'EKB-[BMA]-\d{4}', ident) or ident in ids
                or entry.get('validation_status') != 'validated_offline'
                or entry.get('revision') != 1 or not entry.get('evidence_refs')
                or not re.fullmatch(r'[0-9a-f]{64}', entry.get('source_record_sha256', ''))
                or not isinstance(entry.get('guidance'), str) or not entry['guidance']
                or not isinstance(entry.get('consumers'), list)
                or not set(entry['consumers']) <= set(BUDGETS)):
            raise ValueError('release_entry_invalid')
        expected = {'B': {'bob_news', 'bob_report'}, 'M': {'menzo_primary'}, 'A': {'alfred_quote'}}[ident[4]]
        if not set(entry['consumers']) <= expected:
            raise ValueError('agent_boundary_violation')
        if entry['trigger'] is not None:
            re.compile(entry['trigger'], re.I)
        ids.add(ident)
    return value


def select_context(consumer: str, blocks: list[dict[str, Any]]) -> Context:
    """Preserve ECM even when enrichment is disabled, corrupt or unapproved."""
    if consumer not in BUDGETS:
        return Context('', consumer, 'unavailable', 'unknown_consumer')
    legacy, legacy_ids = ecm.correction_context_with_ids(blocks) if consumer.startswith('bob_') else ('', ())
    if os.getenv('OWTV_EKB_ENABLED', '').strip().lower() not in {'1', 'true', 'yes'}:
        return Context(legacy, consumer, 'disabled', 'feature_disabled', ecm_ids=legacy_ids)
    try:
        release = _release()
        controls = None; control_hash = None
        if os.getenv('OWTV_EKB_CONTROL_ENABLED','').lower() in {'1','true','yes'}:
            from modules.editorial_knowledge_store import runtime_controls
            controls, control_hash = runtime_controls(RELEASE_SHA256)
        source = '\n'.join(str(b.get('text', '')) for b in blocks if isinstance(b, dict))
        # The source controls selection only; injected guidance always comes from
        # the pinned release. No source material is copied into guidance.
        lines = [legacy] if legacy else []
        selected = []; skipped = []; revoked = []
        for entry in release['entries']:
            if consumer not in entry['consumers']:
                continue
            if entry['trigger'] is not None and not re.search(entry['trigger'], source, re.I):
                continue
            if controls and any(key in controls['revoked'] for key in [RELEASE_SHA256+':*', RELEASE_SHA256+':'+entry['lesson_id']+'@'+str(entry['revision'])]):
                revoked.append(entry['lesson_id']); continue
            if set(entry['ecm_overlap_ids']) & set(legacy_ids):
                continue
            trial = lines + ([HEADER] if not selected else []) + [entry['guidance']]
            if len('\n'.join(trial).encode('utf-8')) > BUDGETS[consumer]:
                skipped.append(entry['lesson_id']); continue
            lines = trial; selected.append(entry['lesson_id'])
        auto=[]; auto_hash=None
        authority=os.getenv('OWTV_EKB_AUTOMATIC_AUTHORITY_REF','').strip()
        # The existing canonical release, control gate and byte cap remain
        # authoritative. An absent/invalid overlay cannot suppress pinned lessons.
        if consumer.startswith('bob_') and authority and controls and RELEASE_SHA256+':*' not in controls['revoked']:
            try:
                from modules.ekb_auto_policy import resolve_rule,matches,read_manifest
                from modules.editorial_knowledge_store import store_path
                manifest,auto_hash=read_manifest(store_path()/'safe_lessons.json',authority,fidelity_authority=os.getenv('OWTV_EKB_FIDELITY_AUTHORITY_REF','').strip(),discovery_authority=os.getenv('OWTV_EKB_DISCOVERY_AUTHORITY_REF','').strip())
                auto_lines=list(lines); auto_skipped=[]
                for ident in manifest['active']:
                    rule=resolve_rule(ident,manifest['assessment'][ident])
                    if not matches(rule,source):continue
                    trial=auto_lines+([HEADER] if not selected and not auto else [])+[rule['guidance']]
                    if len('\n'.join(trial).encode('utf-8'))>BUDGETS[consumer]:
                        auto_skipped.append(ident);continue
                    auto_lines=trial;auto.append(ident)
                lines=auto_lines;skipped.extend(auto_skipped)
            except Exception:
                # No partial automatic context on malformed receipt.
                auto_hash=None;auto=[]
        return Context('\n'.join(lines), consumer, 'selected' if selected or auto else ('revoked' if revoked else 'no_match'), 'bounded_selection',
                       tuple(selected), legacy_ids, RELEASE_SHA256, release['release_id'], tuple(skipped),
                       os.environ['OWTV_EKB_APPROVAL_REF'].strip(), control_hash, tuple(revoked), tuple(auto), auto_hash)
    except Exception as exc:
        # No fallback source, no invented zero and no new provider invocation.
        reason = str(exc) if isinstance(exc, ValueError) and str(exc) in {
            'release_not_approved', 'missing_approval_reference', 'release_outside_repository',
            'release_integrity_failed', 'release_schema_invalid', 'release_entry_invalid',
            'agent_boundary_violation'} else type(exc).__name__
        return Context(legacy, consumer, 'unavailable', reason, ecm_ids=legacy_ids)


def attach_context(prompt: str, context: Context, *, already_inserted: bool = False) -> PreparedPrompt:
    text = prompt if already_inserted or not context.text else prompt.rstrip() + '\n\n' + context.text + '\n'
    return PreparedPrompt(text, context)


def record_dispatch(prompt: str, *, request: Any = None, attempt: Any = None, logical_request_id: str | None = None,
                    attempt_id: str | None = None, item: dict[str, Any] | None = None,
                    report_key: str = '', legacy_operation_id: str = '',
                    legacy_attempt_index: int | None = None) -> None:
    """Attempt boundary, not proof of provider receipt, quality or paid usage.

    Never constructs a ledger, logical request or attempt identity. Metadata from
    a plain str is deliberately ignored, including marker-like source content.
    """
    try:
        if not isinstance(prompt, PreparedPrompt):
            return
        context = prompt.knowledge_context
        if request is not None:
            logical_request_id = getattr(request, "logical_request_id", None)
        if isinstance(attempt, dict):
            attempt_id = attempt.get("attempt_id")
        payload = {'schema_version': 'owtv_ekb_dispatch_v1', 'consumer': context.consumer,
                   'selection_status': context.status, 'reason': context.reason,
                   'release_id': context.release_id, 'release_sha256': context.release_hash,
                   'governance_sha256': context.governance_sha256, 'revoked_ids': list(context.revoked_ids),
                   'approval_ref': context.approval_ref, 'lesson_ids': list(context.lesson_ids),
                   'automatic_lesson_ids': list(context.automatic_ids), 'automatic_manifest_sha256': context.automatic_manifest_sha256,
                   'ecm_ids': list(context.ecm_ids), 'context_utf8_bytes': len(context.text.encode('utf-8')),
                   'context_sha256': hashlib.sha256(context.text.encode('utf-8')).hexdigest(),
                   'prompt_sha256': hashlib.sha256(prompt.encode('utf-8')).hexdigest(),
                   'budget_utf8_bytes': BUDGETS[context.consumer], 'context_tokens': None,
                   'skipped_budget': list(context.skipped_budget),
                   'legacy_operation_id': legacy_operation_id or None,
                   'legacy_attempt_index': legacy_attempt_index,
                   'meaning': 'provider_attempt_dispatch_started; not receipt, efficacy or cost evidence'}
        from agents.canonical_event_ledger import active_event, content_id
        if item is not None and not content_id(item):
            payload["content_identity_status"] = "unresolved; run/operation diagnostic only"
            item = None
        active_event('knowledge_prompt_dispatch', OWNERS[context.consumer], 'model', 'started',
                     item=item, logical_request_id=logical_request_id, attempt_id=attempt_id,
                     report_key=report_key, model_role=context.consumer,
                     result=json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':')))
    except Exception:
        pass

