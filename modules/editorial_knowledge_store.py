"""EKB-owned append-only evidence/lifecycle journal; never a newsroom state writer."""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path

MAX_JOURNAL = 256 * 1024 * 1024


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')


def digest(value):
    return hashlib.sha256(encoded(value)).hexdigest()


def atomic_json(path, value):
    fd, name = tempfile.mkstemp(prefix='.' + path.name, dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as out:
            out.write(encoded(value) + b'\n'); out.flush(); os.fsync(out.fileno())
        os.replace(name, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try: os.fsync(directory)
        finally: os.close(directory)
    finally:
        if os.path.exists(name): os.unlink(name)


def empty_state():
    return {'version': 1, 'sequence': 0, 'tail_sha256': None, 'sources': {},
            'observations': {}, 'proposals': {}, 'releases': {}, 'revoked': {}}


class Store:
    def __init__(self, root):
        self.root = Path(root)
        self.state = empty_state()

    @contextlib.contextmanager
    def locked(self):
        import fcntl
        if self.root.is_symlink(): raise ValueError('store_symlink')
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        for name in ['journal.jsonl', 'projection.json', 'runtime_controls.json', 'controls.pending', '.lock']:
            if (self.root / name).is_symlink(): raise ValueError('store_file_symlink')
        fd = os.open(self.root / '.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.load()
            yield self
        finally:
            os.close(fd)

    def load(self):
        state = empty_state(); anchors = {}; path = self.root / 'journal.jsonl'
        if path.exists():
            if path.stat().st_size > MAX_JOURNAL: raise ValueError('journal_size_limit')
            with path.open('rb') as src:
                for raw in src:
                    if not raw.endswith(b'\n'): raise ValueError('incomplete_journal_tail')
                    row = json.loads(raw)
                    if not isinstance(row,dict):raise ValueError('journal_row_must_be_object')
                    if (row.get('version') != 1 or row.get('sequence') != state['sequence'] + 1
                            or row.get('previous_sha256') != state['tail_sha256']
                            or raw != encoded(row) + b'\n'):
                        raise ValueError('invalid_journal_chain')
                    self.apply(state, row)
                    state['sequence'] = row['sequence']; state['tail_sha256'] = hashlib.sha256(raw[:-1]).hexdigest()
                    anchors[state['sequence']] = state['tail_sha256']
        checkpoint = self.root / 'projection.json'
        if checkpoint.exists():
            try: cached = json.loads(checkpoint.read_bytes())
            except (ValueError, OSError): cached = {}  # discard an unreadable derived view
            n = cached.get('sequence')
            if type(n) is int and n > 0 and anchors.get(n) != cached.get('tail_sha256'):
                raise ValueError('checkpoint_journal_integrity_mismatch')
        self.state = state

    @staticmethod
    def apply(state, row):
        kind, data = row['kind'], row['payload']
        if kind in {'source_ingested', 'source_rejected'}:
            key = data['source']['path']
            state['sources'][key] = {**data['source'], 'status': kind, 'reason': data.get('reason')}
            for obs in data.get('observations', []):
                ident = obs['observation_id']
                if ident != 'EKB-O-' + digest(obs['identity']): raise ValueError('invalid_observation_digest')
                prior = state['observations'].setdefault(ident, {**obs, 'provenance': []})
                if prior['identity'] != obs['identity']: raise ValueError('observation_identity_collision')
                provenance = {**data['source'], 'pointer': obs['pointer'], 'feedback_claims': obs['feedback_claims'], 'detail_sha256': digest(obs['detail'])}
                if provenance not in prior['provenance']: prior['provenance'].append(provenance)
        elif kind == 'proposal_created':
            key = data['proposal_id']; record = data['record']
            if key in state['proposals']: raise ValueError('proposal_revision_exists')
            state['proposals'][key] = {'record': record, 'record_sha256': digest(record), 'status': 'proposed'}
        elif kind == 'proposal_reviewed':
            proposal = state['proposals'][data['proposal_id']]
            if data['record_sha256'] != proposal['record_sha256']: raise ValueError('stale_assessment')
            proposal.update(status=data['review']['decision'], review=data['review'], review_sha256=digest(data['review']))
        elif kind == 'proposal_promoted':
            proposal = state['proposals'][data['proposal_id']]
            if (proposal['status'] != 'validated_offline' or data['record_sha256'] != proposal['record_sha256']
                    or data['review_sha256'] != proposal['review_sha256']): raise ValueError('promotion_not_validated')
            proposal['promotion'] = data
        elif kind == 'release_registered':
            old = state['releases'].get(data['release_sha256'])
            if old and old['entries'] != data['entries']: raise ValueError('release_identity_changed')
            state['releases'][data['release_sha256']] = data
        elif kind in {'lesson_revoked', 'lesson_restored'}:
            release = state['releases'][data['release_sha256']]
            target = data['target']
            if target != '*' and target not in {e['lesson_id'] + '@' + str(e['revision']) for e in release['entries']}:
                raise ValueError('unknown_release_lesson')
            key = data['release_sha256'] + ':' + target
            if kind == 'lesson_revoked': state['revoked'][key] = data
            elif key in state['revoked']: del state['revoked'][key]
            else: raise ValueError('target_not_revoked')
        else: raise ValueError('unknown_journal_event')

    def append(self, kind, payload):
        import copy
        row = {'version': 1, 'sequence': self.state['sequence'] + 1,
               'previous_sha256': self.state['tail_sha256'], 'kind': kind,
               'timestamp_utc': datetime.now(timezone.utc).isoformat(), 'payload': payload}
        prospective = copy.deepcopy(self.state)
        self.apply(prospective, row)  # validate before appending anything
        raw = encoded(row)
        path = self.root / 'journal.jsonl'
        if path.exists() and path.stat().st_size + len(raw) + 1 > MAX_JOURNAL: raise ValueError('journal_size_limit')
        fd = os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'ab') as out:
            out.write(raw + b'\n'); out.flush(); os.fsync(out.fileno())
        prospective['sequence'] = row['sequence']; prospective['tail_sha256'] = hashlib.sha256(raw).hexdigest()
        self.state = prospective
        return self.state['tail_sha256']

    def checkpoint(self):
        atomic_json(self.root / 'projection.json', self.state)

    def controls(self):
        body = {'version': 1, 'journal_sequence': self.state['sequence'],
                'journal_sha256': self.state['tail_sha256'],
                'registered_releases': sorted(self.state['releases']), 'revoked': sorted(self.state['revoked'])}
        atomic_json(self.root / 'runtime_controls.json', {'body': body, 'sha256': digest(body)})

    def begin_control(self):
        fd = os.open(self.root / 'controls.pending', os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'w') as out: out.write('control update in progress'); out.flush(); os.fsync(out.fileno())

    def finish_control(self):
        self.checkpoint(); self.controls(); (self.root / 'controls.pending').unlink()


def store_path():
    return Path(os.getenv('OWTV_EKB_STORE', str(Path(__file__).resolve().parents[1] / 'state/editorial_knowledge')))


def runtime_controls(release_sha256):
    """Small snapshot reader; missing/corrupt/in-progress means unavailable, never empty revocations."""
    root = store_path()
    if root.is_symlink() or (root / 'controls.pending').exists(): raise ValueError('controls_pending_or_symlink')
    path = root / 'runtime_controls.json'
    if path.is_symlink(): raise ValueError('controls_symlink')
    with path.open('rb') as f: raw = f.read(65537)
    if len(raw) > 65536: raise ValueError('controls_size_limit')
    data = json.loads(raw); body = data['body']
    if (body.get('version') != 1 or data.get('sha256') != digest(body)
            or not isinstance(body.get('revoked'), list) or not isinstance(body.get('registered_releases'), list)
            or release_sha256 not in body['registered_releases']
            or any(not isinstance(x,str) or not re.fullmatch(r'[0-9a-f]{64}',x) for x in body['registered_releases'])
            or any(not isinstance(x,str) or not re.fullmatch(r'[0-9a-f]{64}:(?:\*|EKB-[BMAS]-\d{4}@\d+)',x) for x in body['revoked'])): raise ValueError('controls_invalid_or_unknown_release')
    if root.joinpath('controls.pending').exists(): raise ValueError('controls_update_started')
    return body, data['sha256']
