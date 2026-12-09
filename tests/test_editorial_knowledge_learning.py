import copy
import hashlib
import json
from pathlib import Path

import pytest
from modules import editorial_knowledge as reader
from modules import editorial_knowledge_ingest as ingest
from modules import editorial_knowledge_lifecycle as life
from modules.editorial_knowledge_store import Store, digest, runtime_controls, atomic_json


@pytest.fixture(autouse=True)
def no_implicit_production_control(monkeypatch):
    monkeypatch.delenv('OWTV_EKB_INGEST_ENABLED',raising=False)
    monkeypatch.delenv('OWTV_EKB_CONTROL_ENABLED',raising=False)


def audit(post=1, **overrides):
    return {'post_id':post,'status':'verified','verified_exact_content':True,
            'changes':[{'field':'content','before':'un swinging neckbreaker','after':'uno swinging neckbreaker','reason':'agreement'}],**overrides}


def put(root,name,value):
    path=root/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(value));return path


def bootstrap(tmp_path):
    source=tmp_path/'reviews';output=tmp_path/'ekb'
    put(source,'run/1.audit.json',audit())
    ingest.ingest(source,output)
    return source,output


def proposal(observations, **overrides):
    return {'lesson_id':'EKB-B-0099','revision':1,'principle':'Context before substitution','scope':'local translation','risk':'blind substitutions',
            'evidence_refs':list(observations),'counterexamples':[{'kind':'synthetic','text':'football match','expected':'partita di calcio'}],**overrides}


def assessment(refs, **overrides):
    return {'authority':'work_offline_review','decision':'validated_offline','reviewer':'fixture-independent','method':'source and contract comparison',
            'reason':'bounded linguistic opportunity','policy_reference':'BT-02','evidence_refs':refs,'counterexamples_checked':True,**overrides}


def test_dedup_provenance_fields_and_no_automatic_validation(tmp_path):
    source=tmp_path/'reviews';output=tmp_path/'ekb'
    put(source,'one/1.audit.json',audit());put(source,'two/1.audit.json',audit())
    result=ingest.ingest(source,output)
    assert result['observations']==1 and result['new_observations']==1
    with Store(output).locked() as store:
        row=next(iter(store.state['observations'].values()))
        assert len(row['provenance'])==2 and row['semantic_validation']=='unreviewed'
        assert row['runtime_authority'] is False and not store.state['proposals'] and not store.state['releases']
    raw=(output/'journal.jsonl').read_bytes();projection=(output/'projection.json').read_bytes()
    second=ingest.ingest(source,output)
    assert second['files_processed']==0 and second['new_observations']==0
    assert raw==(output/'journal.jsonl').read_bytes() and projection==(output/'projection.json').read_bytes()


def test_batch_boundaries_and_mutated_source_version(tmp_path):
    source,output=bootstrap(tmp_path)
    for i in range(2,5):put(source,f'{i}.audit.json',audit(i))
    first=ingest.ingest(source,output,max_files=2)
    assert first['status']=='partial' and first['files_remaining']==1 and first['new_observations']==2
    second=ingest.ingest(source,output,max_files=2)
    assert second['status']=='complete' and second['observations']==4
    put(source,'run/1.audit.json',audit(changes=[{'before':'old','after':'new'}]))
    changed=ingest.ingest(source,output)
    assert changed['new_observations']==1 and changed['observations']==5


def test_missing_sources_retained_not_erased(tmp_path):
    source,output=bootstrap(tmp_path);(source/'run/1.audit.json').unlink()
    result=ingest.ingest(source,output)
    assert result['observations']==1 and result['missing_previous_sources']==['run/1.audit.json']


def test_pair_screening_and_case_grains(tmp_path):
    source=tmp_path/'r';output=tmp_path/'e'
    put(source,'pair.duplicate-audit.json',{'post_id':2,'pairs':[{'post_id':2,'prior_post_id':1,'outcome':'distinct','versions':{}}]})
    put(source,'screen.duplicate-audit.json',{'post_id':3,'outcome':'no_duplicate_identified','prior_post_ids':[1,2]})
    put(source,'case.audit.json',{'post_id':4,'cases':[{'status':'resolved_no_change','text':'in doubt'}]})
    ingest.ingest(source,output)
    with Store(output).locked() as store:
        kinds={o['kind'] for o in store.state['observations'].values()}
        assert kinds=={'pair_feedback','review_screening','review_case'}
        assert len(store.state['observations'])==3
        assert not next(o for o in store.state['observations'].values() if o['kind']=='pair_feedback')['detail']['endpoint_version_hashes_supplied']


def test_unknown_malformed_and_unsupported_are_censused(tmp_path):
    source=tmp_path/'r';output=tmp_path/'e'
    p=put(source,'bad.audit.json',{});p.write_text('{')
    put(source,'unknown.audit.json',{'new_schema':True})
    put(source,'mixed.audit.json',audit(changes=[{'before':'x','after':'y'},42,{'before':'same','after':'same'}]))
    result=ingest.ingest(source,output)
    assert result['sources_total']==3 and result['observations']==1
    with Store(output).locked() as store:
        assert sum(r['status']=='source_rejected' for r in store.state['sources'].values())==2
    assert ingest.ingest(source,output)['files_processed']==0


def test_title_and_nested_array_preserve_identity():
    rows,bad=ingest.normalize({'post_id':'12','edits':[['title','Old','New']]},'12.title.audit.json')
    assert rows[0]['identity']['field']=='title' and rows[0]['identity']['post_id']==12 and not bad
    rows,_=ingest.normalize({'post_id':True,'changes':[{'before':'x','after':'y'}]},'x.audit.json')
    assert not rows


def test_path_escape_no_source_store_overlap_or_source_writes(tmp_path):
    source=tmp_path/'r';source.mkdir();secret=put(tmp_path,'outside.json',audit())
    (source/'escape.audit.json').symlink_to(secret)
    before=secret.read_bytes();result=ingest.ingest(source,tmp_path/'e')
    assert result['status']=='partial' and result['unstable_sources'][0]['reason']=='source_path_escape'
    assert secret.read_bytes()==before
    with pytest.raises(ValueError,match='overlap'):ingest.ingest(source,source/'e')
    assert ingest.ingest(tmp_path/'missing',tmp_path/'none')['observations'] is None
    assert not (tmp_path/'none').exists()


def test_lock_contention_and_disabled_guard(tmp_path,monkeypatch):
    source,output=bootstrap(tmp_path)
    assert ingest.ingest_safe()=={'status':'disabled'}
    monkeypatch.setenv('OWTV_EKB_INGEST_ENABLED','true');monkeypatch.setenv('OWTV_EKB_STORE',str(output));monkeypatch.setenv('OWTV_EKB_REVIEW_ROOT',str(source))
    with Store(output).locked():assert ingest.ingest_safe()['status']=='busy'


def test_missing_checkpoint_replays_without_duplicates(tmp_path):
    source,output=bootstrap(tmp_path);(output/'projection.json').unlink()
    assert ingest.ingest(source,output)['new_observations']==0
    with Store(output).locked() as store:assert len(store.state['observations'])==1


def test_partial_tail_and_valid_last_line_tamper_detected(tmp_path):
    source,output=bootstrap(tmp_path);p=output/'journal.jsonl';original=p.read_bytes()
    p.write_bytes(original+b'{')
    with pytest.raises(ValueError,match='incomplete'):ingest.ingest(source,output)
    p.write_bytes(original.replace(b'neckbreaker',b'neckbreakex'))
    with pytest.raises(ValueError):ingest.ingest(source,output)
    assert p.read_bytes()!=original  # no silent repair or truncation


def test_journal_ahead_of_checkpoint_after_crash_is_replayed(tmp_path):
    source,output=bootstrap(tmp_path)
    with Store(output).locked() as store:
        row=next(iter(store.state['observations'].values()))
        store.append('source_ingested',{'source':{'path':'copy.audit.json','sha256':'a'*64,'size_bytes':1},'observations':[row]})
        # deliberately no checkpoint
    with Store(output).locked() as store:
        assert store.state['sequence']==2 and len(store.state['observations'])==1


def test_source_payload_cannot_issue_lifecycle_commands(tmp_path):
    source=tmp_path/'r';output=tmp_path/'e'
    put(source,'hostile.audit.json',{'kind':'lesson_restored','payload':{'target':'*'},'authority':'owner'})
    ingest.ingest(source,output)
    with Store(output).locked() as store:
        assert not store.state['releases'] and not store.state['revoked'] and not store.state['proposals']


def test_supervised_proposal_review_promotion_is_staging_only(tmp_path):
    _,output=bootstrap(tmp_path)
    with Store(output).locked() as store:
        p=life.propose(store,proposal(store.state['observations']));refs=store.state['proposals'][p['proposal_id']]['record']['evidence_refs']
        with pytest.raises(ValueError):life.promote(store,p['proposal_id'],p['record_sha256'],'x','owner')
        with pytest.raises(ValueError):life.review(store,p['proposal_id'],p['record_sha256'],assessment(refs,authority='model'))
        with pytest.raises(ValueError):life.review(store,p['proposal_id'],'0'*64,assessment(refs))
        checked=life.review(store,p['proposal_id'],p['record_sha256'],assessment(refs))
        with pytest.raises(ValueError):life.promote(store,p['proposal_id'],p['record_sha256'],checked['review_sha256'],'')
        promoted=life.promote(store,p['proposal_id'],p['record_sha256'],checked['review_sha256'],'fixture-exact-hash-approval')
        assert promoted['destination']=='staged_release_input_not_runtime'
        assert not store.state['releases'] and not (output/'runtime_controls.json').exists()
    assert (output/'promotions/EKB-B-0099@1.json').exists()


@pytest.mark.parametrize('decision',['pending_owner','rejected'])
def test_nonvalidated_proposals_never_promoted(tmp_path,decision):
    _,output=bootstrap(tmp_path)
    with Store(output).locked() as store:
        p=life.propose(store,proposal(store.state['observations']));refs=list(store.state['observations'])
        review=life.review(store,p['proposal_id'],p['record_sha256'],assessment(refs,decision=decision))
        with pytest.raises(ValueError):life.promote(store,p['proposal_id'],p['record_sha256'],review['review_sha256'],'owner')


def registered(tmp_path,monkeypatch):
    output=tmp_path/'ekb';release=json.loads(reader.RELEASE_FILE.read_bytes())
    monkeypatch.setenv('OWTV_EKB_STORE',str(output));monkeypatch.setenv('OWTV_EKB_CONTROL_ENABLED','true')
    monkeypatch.setenv('OWTV_EKB_ENABLED','true');monkeypatch.setenv('OWTV_EKB_APPROVED_RELEASE_SHA256',reader.RELEASE_SHA256)
    monkeypatch.setenv('OWTV_EKB_APPROVAL_REF','existing-fixture-approval')
    with Store(output).locked() as store:life.register_release(store,release,reader.RELEASE_SHA256,reader.RELEASE_SHA256,'owner-existing-release')
    return output,release


def test_revocation_exact_revision_restore_and_whole_release(tmp_path,monkeypatch):
    output,_=registered(tmp_path,monkeypatch)
    before=reader.select_context('bob_news',[{'text':'he was cleared'}]);assert 'EKB-B-0003' in before.lesson_ids
    with Store(output).locked() as store:
        life.revoke_or_restore(store,reader.RELEASE_SHA256,'EKB-B-0003@1','owner-exact-target','fixture')
    after=reader.select_context('bob_news',[{'text':'he was cleared'}])
    assert 'EKB-B-0003' not in after.lesson_ids and 'EKB-B-0007' in after.lesson_ids
    assert before.governance_sha256!=after.governance_sha256
    monkeypatch.setenv('OWTV_EKB_INGEST_ENABLED','false')
    assert reader.select_context('bob_news',[{'text':'he was cleared'}]).lesson_ids==after.lesson_ids
    with Store(output).locked() as store:
        life.revoke_or_restore(store,reader.RELEASE_SHA256,'EKB-B-0003@1','owner-explicit-restore','fixture',restore=True)
        life.revoke_or_restore(store,reader.RELEASE_SHA256,'*','owner-disable-release','fixture')
    final=reader.select_context('bob_news',[{'text':'apparently he was cleared'}])
    assert not final.lesson_ids and 'ECM-04' in final.ecm_ids


def test_interrupted_control_update_blocks_only_ekb_until_recover(tmp_path,monkeypatch):
    output,_=registered(tmp_path,monkeypatch)
    with Store(output).locked() as store:
        store.begin_control()
        store.append('lesson_revoked',{'release_sha256':reader.RELEASE_SHA256,'target':'EKB-B-0003@1','authority_ref':'owner','reason':'fixture'})
    missing=reader.select_context('bob_news',[{'text':'apparently he was cleared'}])
    assert missing.status=='unavailable' and 'ECM-04' in missing.ecm_ids
    with Store(output).locked() as store:life.recover(store)
    assert 'EKB-B-0003' not in reader.select_context('bob_news',[{'text':'he was cleared'}]).lesson_ids


def test_missing_corrupt_or_unregistered_controls_do_not_mean_no_revocations(tmp_path,monkeypatch):
    output,_=registered(tmp_path,monkeypatch);p=output/'runtime_controls.json';original=p.read_bytes()
    for data in [b'broken',b'{}']:
        p.write_bytes(data);result=reader.select_context('bob_news',[{'text':'apparently he was cleared'}])
        assert result.status=='unavailable' and 'ECM-04' in result.ecm_ids
    p.write_bytes(original);p.unlink()
    assert reader.select_context('alfred_quote',[]).status=='unavailable'


def test_admin_wrong_hash_unknown_target_or_implicit_restore_rejected(tmp_path,monkeypatch):
    output,release=registered(tmp_path,monkeypatch)
    with Store(output).locked() as store:
        with pytest.raises(ValueError):life.register_release(store,release,reader.RELEASE_SHA256,'bad','owner')
        with pytest.raises(ValueError):life.revoke_or_restore(store,reader.RELEASE_SHA256,'EKB-B-0099@1','owner','fixture')
        with pytest.raises(ValueError):life.revoke_or_restore(store,reader.RELEASE_SHA256,'EKB-B-0003@1','owner','fixture',restore=True)
        assert not (output/'controls.pending').exists()


def test_runner_hook_preserves_result_on_ingestion_failure(monkeypatch):
    import newsroom_runner as runner
    monkeypatch.setattr(runner,'_run_newsroom',lambda:17)
    monkeypatch.setattr(ingest,'ingest_safe',lambda:(_ for _ in ()).throw(RuntimeError('fixture')))
    assert runner.main()==17


def test_cli_bootstrap_and_verify(tmp_path,capsys):
    from scripts.editorial_knowledge import main
    source=tmp_path/'r';put(source,'1.audit.json',audit())
    assert main(['--store',str(tmp_path/'e'),'ingest','--source',str(source)])==0
    assert json.loads(capsys.readouterr().out)['new_observations']==1
    assert main(['--store',str(tmp_path/'e'),'verify'])==0
    assert json.loads(capsys.readouterr().out)['observations']==1


def test_legacy_nested_pair_aliases_and_tuple_feedback():
    rows,bad=ingest.normalize({'post_id':20,'audit':{'duplicate_checks':[[19,'distinct','new fact']]},
                              'details':[{'anchor_post_id':18,'decision':'ambiguous','anchor_versions':{'content_sha256':'a'*64},'versions':{'content_sha256':'b'*64}}]},'legacy.audit.json')
    pairs=[r for r in rows if r['kind']=='pair_feedback']
    assert len(pairs)==2 and not bad
    assert {r['identity']['first_post_id'] for r in pairs}=={18,19}
    assert sum(r['detail']['endpoint_version_hashes_supplied'] for r in pairs)==1


def test_crash_before_control_append_and_fresh_restore_authority(tmp_path,monkeypatch):
    output,_=registered(tmp_path,monkeypatch)
    with Store(output).locked() as store:store.begin_control()
    assert reader.select_context('alfred_quote',[]).status=='unavailable'
    with Store(output).locked() as store:
        life.recover(store)
        life.revoke_or_restore(store,reader.RELEASE_SHA256,'*','revoke-approval','fixture')
        with pytest.raises(ValueError,match='fresh_restore'):life.revoke_or_restore(store,reader.RELEASE_SHA256,'*','revoke-approval','fixture',restore=True)
        with pytest.raises(ValueError,match='fresh_restore'):life.revoke_or_restore(store,reader.RELEASE_SHA256,'*','owner-existing-release','fixture',restore=True)
        life.revoke_or_restore(store,reader.RELEASE_SHA256,'*','new-restore-approval','fixture',restore=True)
    assert reader.select_context('alfred_quote',[]).status=='selected'


def test_control_manifest_semantic_corruption_and_symlink_are_unavailable(tmp_path,monkeypatch):
    output,_=registered(tmp_path,monkeypatch);p=output/'runtime_controls.json';obj=json.loads(p.read_bytes())
    obj['body']['revoked']=['invalid target'];obj['sha256']=digest(obj['body']);p.write_text(json.dumps(obj))
    assert reader.select_context('alfred_quote',[]).status=='unavailable'
    p.unlink();p.symlink_to(tmp_path/'outside')
    assert reader.select_context('alfred_quote',[]).status=='unavailable'


def test_safe_ingest_fault_preserves_newsroom_exit_and_unknown_count(monkeypatch,tmp_path):
    monkeypatch.setenv('OWTV_EKB_INGEST_ENABLED','true')
    monkeypatch.setenv('OWTV_EKB_REVIEW_ROOT',str(tmp_path/'missing'))
    monkeypatch.setenv('OWTV_EKB_STORE',str(tmp_path/'store'))
    assert ingest.ingest_safe()['observations'] is None
    import newsroom_runner as runner
    monkeypatch.setattr(runner,'_run_newsroom',lambda:0)
    assert runner.main()==0
    assert not (tmp_path/'store').exists()


def test_taxonomy_hints_do_not_validate_lessons_or_accept_authority_fields(tmp_path):
    rows,_=ingest.normalize(audit(changes=[{'before':'a','after':'b','category':'grammar_article'}]),'one.audit.json')
    assert rows[0]['detail']['lesson_candidate_hints']==['EKB-B-0004']
    assert rows[0]['semantic_validation']=='unreviewed'
    _,output=bootstrap(tmp_path)
    with Store(output).locked() as store:
        with pytest.raises(ValueError,match='unknown_proposal_fields'):
            life.propose(store,proposal(store.state['observations'],runtime_authority=True))


@pytest.mark.parametrize('edit,field,role',[
    ({'old':'old object','new':'new object','owner_instruction':'explicit historical instruction'},'content','reported_replacement'),
    ({'field':'title','before':'old title','after_expected':'new title'},'title','intended')])
def test_root_owner_and_title_edits_are_candidates_not_auto_validated(edit,field,role):
    rows,bad=ingest.normalize({'post_id':17,**edit},'17.audit.json')
    assert len(rows)==1 and rows[0]['kind']=='correction' and not bad
    assert rows[0]['pointer']=='' and rows[0]['identity']['field']==field
    assert rows[0]['detail']['after_field_role']==role and rows[0]['semantic_validation']=='unreviewed'


def test_withdrawal_and_verified_empty_review_do_not_infer_agent_error():
    rows,bad=ingest.normalize({'post_id':2,'anchor_id':1,'authenticated_status_draft':True,'verified':True},'2.retraction.audit.json')
    assert rows[0]['kind']=='withdrawal_feedback' and rows[0]['detail']['no_duplicate_or_false_negative_inferred'] and not bad
    rows,bad=ingest.normalize({'post_id':3,'corrections':[],'verification_passed':True,'title_reviewed':True},'3.audit.json')
    assert rows[0]['kind']=='review_screening' and rows[0]['detail']['no_true_negative_inferred'] and not bad


def test_adapter_version_change_reconsiders_same_hash_without_duplicate_observations(tmp_path,monkeypatch):
    source,output=bootstrap(tmp_path)
    monkeypatch.setattr(ingest,'ADAPTER_VERSION','fixture-v2')
    result=ingest.ingest(source,output)
    assert result['files_processed']==1 and result['new_observations']==0
    assert ingest.ingest(source,output)['files_processed']==0
