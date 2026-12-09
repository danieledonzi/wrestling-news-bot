"""Supervised competence lifecycle. Promotion stages a proposal; it never activates a prompt."""
from __future__ import annotations
import re
from modules.editorial_knowledge_store import Store, digest, atomic_json


def authority(reference):
    if not isinstance(reference,str) or not reference.strip() or len(reference)>300:raise ValueError('authority_reference_required')
    return reference.strip()


def propose(store, record):
    allowed={'lesson_id','revision','principle','scope','risk','evidence_refs','counterexamples','status','agents','domain','trigger_candidates','guidance','exceptions','severity','priority','depends_on'}
    if set(record)-allowed:raise ValueError('unknown_proposal_fields')
    ident=record.get('lesson_id'); revision=record.get('revision')
    if (not isinstance(ident,str) or not re.fullmatch(r'EKB-[BMAS]-\d{4}',ident)
            or type(revision) is not int or revision<1):raise ValueError('invalid_lesson_revision')
    for key in ['principle','scope','risk']:
        if not isinstance(record.get(key),str) or not record[key].strip():raise ValueError('proposal_missing_'+key)
    evidence=record.get('evidence_refs');counter=record.get('counterexamples')
    if (not isinstance(evidence,list) or not evidence or not all(i in store.state['observations'] for i in evidence)
            or not isinstance(counter,list) or not counter):raise ValueError('evidence_and_counterexamples_required')
    for case in counter:
        if (not isinstance(case,dict) or case.get('kind') not in {'synthetic','historical'}
                or not isinstance(case.get('expected'),str) or not case['expected']):raise ValueError('invalid_counterexample')
        if case['kind']=='historical' and case.get('observation_id') not in store.state['observations']:raise ValueError('missing_counterexample_evidence')
        if case['kind']=='synthetic' and not isinstance(case.get('text'),str):raise ValueError('synthetic_text_required')
    revisions=[p['record']['revision'] for p in store.state['proposals'].values() if p['record']['lesson_id']==ident]
    revisions += [e['revision'] for r in store.state['releases'].values() for e in r['entries'] if e['lesson_id']==ident]
    if revision!=(max(revisions,default=0)+1):raise ValueError('revision_must_advance')
    if record.get('status') not in {None,'proposed'}:raise ValueError('proposal_not_validated_on_ingest')
    canonical={**record,'status':'proposed'};pid=ident+'@'+str(revision)
    store.append('proposal_created',{'proposal_id':pid,'record':canonical});store.checkpoint()
    return {'proposal_id':pid,'record_sha256':digest(canonical),'status':'proposed'}


def review(store, proposal_id, expected_hash, assessment):
    proposal=store.state['proposals'][proposal_id]
    if proposal.get('promotion'):raise ValueError('promoted_revision_frozen')
    if proposal['record_sha256']!=expected_hash:raise ValueError('stale_assessment')
    if (assessment.get('authority') not in {'work_offline_review','owner_review'}
            or assessment.get('decision') not in {'validated_offline','rejected','pending_owner'}):raise ValueError('independent_review_required')
    for field in ['reviewer','method','reason','policy_reference']:
        if not isinstance(assessment.get(field),str) or not assessment[field].strip():raise ValueError('assessment_missing_'+field)
    if (assessment.get('evidence_refs')!=proposal['record']['evidence_refs']
            or assessment.get('counterexamples_checked') is not True):raise ValueError('assessment_coverage_required')
    store.append('proposal_reviewed',{'proposal_id':proposal_id,'record_sha256':expected_hash,'review':assessment});store.checkpoint()
    return {'proposal_id':proposal_id,'review_sha256':digest(assessment),'status':assessment['decision']}


def promote(store, proposal_id, expected_record, expected_review, approval_ref):
    approval_ref=authority(approval_ref);proposal=store.state['proposals'][proposal_id]
    if (proposal['status']!='validated_offline' or proposal['record_sha256']!=expected_record
            or proposal.get('review_sha256')!=expected_review):raise ValueError('promotion_not_validated_or_stale')
    if proposal.get('promotion'):raise ValueError('proposal_already_promoted')
    data={'proposal_id':proposal_id,'record_sha256':expected_record,'review_sha256':expected_review,
          'authority_ref':approval_ref,'destination':'staged_release_input_not_runtime'}
    store.append('proposal_promoted',data);store.checkpoint()
    directory=store.root/'promotions';directory.mkdir(exist_ok=True,mode=0o700)
    if directory.is_symlink():raise ValueError('promotion_directory_symlink')
    # The immutable journal is authoritative; this view is reproducible on recover.
    atomic_json(directory/(proposal_id+'.json'),{'promotion':data,'record':proposal['record']})
    return data


def register_release(store, release, actual_hash, expected_hash, approval_ref):
    authority(approval_ref)
    if not re.fullmatch(r'[0-9a-f]{64}',actual_hash) or actual_hash!=expected_hash:raise ValueError('release_hash_not_approved')
    entries=release.get('entries')
    if not isinstance(entries,list) or not entries or any(e.get('validation_status')!='validated_offline' for e in entries):
        raise ValueError('release_not_validated')
    records=[{'lesson_id':e['lesson_id'],'revision':e['revision'],'source_record_sha256':e['source_record_sha256']} for e in entries]
    if any(not re.fullmatch(r'EKB-[BMAS]-\d{4}',e['lesson_id']) or type(e['revision']) is not int or e['revision']<1
           or not re.fullmatch(r'[0-9a-f]{64}',e['source_record_sha256']) for e in records):raise ValueError('release_entry_invalid')
    if actual_hash in store.state['releases']:
        if store.state['releases'][actual_hash]['entries']!=records:raise ValueError('release_identity_changed')
        return {'status':'already_registered','release_sha256':actual_hash}
    store.begin_control()
    store.append('release_registered',{'release_sha256':actual_hash,'entries':records,'authority_ref':approval_ref})
    store.finish_control()
    return {'status':'registered','release_sha256':actual_hash}


def revoke_or_restore(store, release_hash, target, approval_ref, reason, *, restore=False):
    authority(approval_ref)
    if not isinstance(reason,str) or not reason.strip():raise ValueError('reason_required')
    if release_hash not in store.state['releases']:raise ValueError('unknown_release')
    allowed={e['lesson_id']+'@'+str(e['revision']) for e in store.state['releases'][release_hash]['entries']}|{'*'}
    if target not in allowed:raise ValueError('unknown_release_lesson')
    key=release_hash+':'+target
    if restore and key not in store.state['revoked']:raise ValueError('target_not_revoked')
    if restore and approval_ref in {store.state['revoked'][key]['authority_ref'],store.state['releases'][release_hash]['authority_ref']}:
        raise ValueError('fresh_restore_authority_required')
    if not restore and key in store.state['revoked']:raise ValueError('target_already_revoked')
    store.begin_control()
    kind='lesson_restored' if restore else 'lesson_revoked'
    data={'release_sha256':release_hash,'target':target,'authority_ref':approval_ref,'reason':reason}
    store.append(kind,data);store.finish_control()
    return {'status':kind,**data}


def recover(store):
    """Rebuild views from a fully verified journal; never infer or remove a revocation."""
    if not (store.root/'controls.pending').exists():store.begin_control()
    store.finish_control()
    directory=store.root/'promotions'
    if directory.is_symlink():raise ValueError('promotion_directory_symlink')
    for pid,p in store.state['proposals'].items():
        if p.get('promotion'):
            directory.mkdir(exist_ok=True,mode=0o700)
            atomic_json(directory/(pid+'.json'),{'promotion':p['promotion'],'record':p['record']})
    return {'status':'recovered','sequence':store.state['sequence']}
