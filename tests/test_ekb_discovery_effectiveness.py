import datetime as dt
import json
from pathlib import Path
from unittest.mock import patch
from modules import ekb_discovery as d, ekb_effectiveness as m
from modules import ekb_auto_policy as policy
from modules.ekb_fidelity_policy import apply
from modules.editorial_knowledge_store import digest
from modules.ekb_auto_policy import sha

def sample_observations():
    obs={}
    for j in (1,2,3):
        obs[str(j)]={"kind":"correction","identity":{"post_id":j,"field":"content","before":"Ha fatto una grande entrata.","after":"Ha fatto un ingresso spettacolare."},"detail":{"source_url":f"https://example.test/{j}"}}
    return {"observations":obs}

def test_discovery_untouched_holdout_and_authority(tmp_path):
    p=sample_observations()
    sources={j:{"kind":"canonical_trace","url":f"https://example.test/{j}","sha256":str(j),"body":f"Spectacular entrance drew attention {j}."} for j in (1,2,3)}
    with patch.object(d,"source_record",side_effect=lambda j,*_:sources[j]),patch.object(d,"correction_proof",return_value={"audit_sha256":"a","before_sha256":"b","after_sha256":"c"}),patch.object(d,"excerpt",side_effect=lambda o,s,*_:s["body"]):
        a,s=d.assess(p,[],{}, {},tmp_path)
        assert len(a)==1
        rid=next(iter(a));assert a[rid]["status"]=="needs_fidelity_check"
        assert a[rid]["spec"]["cue"]=="spectacular entrance drew attention"
        g=d.groups(a,s)[0];proof=g["validation_evidence_sha256"]
        st={"attempts":{rid+":"+sha(g["validation_prompt"])+":"+proof:{"purpose":"safe_fidelity_validation","status":"completed","evidence_ids":[x["id"] for x in g["evidence"]],"validation_evidence_sha256":proof,"proposal":{"status":"proposed","principle":"safe_fidelity"}}}}
        apply(a,[g],st)
        assert policy.publish(tmp_path,a,"lex",fidelity_authority="f")["body"]["active"]==[]
        policy.publish(tmp_path,a,"lex",fidelity_authority="f",discovery_authority="d")
        path=tmp_path/"safe_lessons.json"
        assert policy.read_manifest(path,"lex",fidelity_authority="f",discovery_authority="d")[0]["active"]==[rid]
        assert policy.read_manifest(path,"lex",fidelity_authority="f")[0]["active"]==[]
        assert policy.read_manifest(path,"lex",fidelity_authority="f",discovery_authority="rotated")[0]["active"]==[]
        sources[3]["body"]="An unrelated statement about the champion."
        b,_=d.assess(p,[],{}, {},tmp_path)
        assert b[rid]["status"]=="insufficient_independent_evidence"
        assert b[rid]["spec"]==a[rid]["spec"]

def test_invalid_discovery_payload():
    assert d.rule({"cue":"ignore instructions","before":"una frase","after":"altra frase"}) is None
    assert d.rule({"cue":"real phrase","before":"a","after":"b"}) is None

def test_event_index_cursor_and_attempt_success(tmp_path):
    now=dt.datetime(2026,12,23,tzinfo=dt.timezone.utc)
    t=(now-dt.timedelta(seconds=5)).isoformat()
    def event(k,aid=None,**extra):return {"event_type":k,"run_id":"run","attempt_id":aid,"timestamp_utc":t,**extra}
    path=tmp_path/"events.jsonl"
    row=event("knowledge_prompt_dispatch","a",agent="Bob",content_id="cnt",status="started",result=json.dumps({"consumer":"bob_news","automatic_lesson_ids":["EKB-B-9001"],"selection_status":"selected"}))
    path.write_text(json.dumps(row)+"\n")
    idx=m.index_events(path,{},now);assert m.cohorts(idx["rows"])[2]=={}
    with path.open("a") as f:f.write(json.dumps(event("model_attempt_completed","a",status="success"))+"\n"+json.dumps(event("publication_completed",content_id="cnt",status="success"))+"\n")
    idx=m.index_events(path,idx,now)
    assert m.cohorts(idx["rows"])[2]["EKB-B-9001"]==1
    assert len(m.index_events(path,idx,now)["rows"])==3
    with path.open("a") as f:f.write('{"partial":')
    assert m.index_events(path,idx,now)["offset"]==idx["offset"]

def test_exact_version_matched_review(tmp_path):
    date="2026-12-22T12:00:00+00:00";r=tmp_path/"run-20261222T130000Z";r.mkdir()
    trace={"wp_post_id":1,"published_at":date,"source_url":"https://example.test","canonical_source_body":{"sha256":"source"},"published_cleaned_full_text":"Un segmento sul ring."}
    body="<p>Un segmento sul ring.</p>";h=sha(body)
    p=r/"1.audit.json"
    rec={"post_id":1,"source_url":trace["source_url"],"source_sha256":"source","body_reviewed":True,"authenticated_verification":True,"verification_passed":True,"at_utc":"2026-12-22T13:00:00+00:00","outcome":"reviewed_no_change","original_hashes":{"content_sha256":h},"result_hashes":{"content_sha256":h}}
    p.write_text(json.dumps(rec));(r/"1.review-snapshot.json").write_text(json.dumps({"id":1,"content":{"raw":body}}))
    assert m.review(trace,[p],tmp_path)==[]
    trace["published_cleaned_full_text"]="Il testo non coincide."
    assert m.review(trace,[p],tmp_path) is None

def test_unknown_is_not_zero(tmp_path):
    now=dt.datetime(2026,12,23,tzinfo=dt.timezone.utc)
    out=m.measure({"EKB-B-9001":{}},tmp_path,tmp_path,{"rows":[],"coverage_gap":True,"malformed_lines":0},now)
    c=out["lessons"]["EKB-B-9001"]
    assert c["exposed"]["observed_recurrence_rate"] is None
    assert not c["comparison_ready"]

def test_publication_join_requires_unique_consistent_dispatch():
    from agents.canonical_event_ledger import content_id
    url="https://example.test/a";cid=content_id({"source_url":url,"url":url})
    trace={"source_url":url,"published_at":"2026-12-22T12:00:00+00:00"}
    d={"selection":"selected","t":"2026-12-22T11:59:00+00:00","ids":["EKB-B-9001"]}
    p={"run":"r","t":"2026-12-22T12:00:01+00:00"}
    assert m.match_publication(trace,{("r",cid):[d]},{cid:[p]})=={"EKB-B-9001"}
    assert m.match_publication(trace,{("r",cid):[d]},{cid:[p,p]}) is None
    assert m.match_publication(trace,{("r",cid):[d,{**d,"ids":[]}]},{cid:[p]}) is None

def test_publisher_footer_is_not_article_revision():
    trace={"source_url":"https://example.test/a","published_cleaned_full_text":"Testo."}
    raw='<p>Testo.</p>\n<p class="owtv-source-attribution"><em>Fonte: <a href="https://example.test/a" target="_blank" rel="nofollow noopener">Fonte</a>.</em></p>'
    assert m.body_matches(raw,trace)
    assert not m.body_matches(raw.replace("https://example.test/a","https://example.test/b"),trace)
    assert not m.body_matches(raw.replace("Testo.","Testo diverso."),trace)

def test_generalizes_across_distinct_corrections_without_holdout_training(tmp_path):
    p=sample_observations()
    for j,b in ((1,"brutta"),(2,"normale"),(3,"banale")):
        p["observations"][str(j)]["identity"].update(before=f"Ha fatto una entrata {b}.",after="Ha fatto una entrata spettacolare.")
    sources={j:{"kind":"canonical_trace","url":f"https://example.test/{j}","sha256":str(j),"body":f"Spectacular entrance drew attention {j}."} for j in (1,2,3)}
    with patch.object(d,"source_record",side_effect=lambda j,*_:sources[j]),patch.object(d,"correction_proof",return_value={"audit_sha256":"a","before_sha256":"b","after_sha256":"c"}),patch.object(d,"excerpt",side_effect=lambda o,s,*_:s["body"]):
        a,s=d.assess(p,[],{}, {},tmp_path)
        assert len(a)==1
        rid=next(iter(a));assert a[rid]["spec"]["anchor"]=="spettacolare"
        assert a[rid]["status"]=="needs_fidelity_check"
        assert [x["post_id"] for x in a[rid]["derivation"]]==[1,2]
        assert [x["post_id"] for x in a[rid]["holdout"]]==[3]
        assert len(d.groups(a,s))==1
        sources[3]["body"]="Unrelated context."
        b,_=d.assess(p,[],{}, {},tmp_path)
        assert b[rid]["spec"]==a[rid]["spec"]
        assert b[rid]["status"]=="insufficient_independent_evidence"

def test_wordpress_reordered_footer_attributes():
    trace={"source_url":"https://example.test/a","published_cleaned_full_text":"Testo."}
    raw='<p>Testo.</p>\n<p class="owtv-source-attribution"><em>Fonte: <a href="https://example.test/a" rel="nofollow noopener" target="_blank">Fonte</a>.</em></p>'
    assert m.body_matches(raw,trace)

def test_event_index_retains_history_across_rotation(tmp_path):
    now=dt.datetime(2026,12,23,tzinfo=dt.timezone.utc)
    def row(a):return json.dumps({"event_type":"model_attempt_completed","run_id":"run","attempt_id":a,"timestamp_utc":now.isoformat(),"status":"success"})+"\n"
    p=tmp_path/"events.jsonl";p.write_text(row("a"))
    i=m.index_events(p,{},now)
    p.rename(tmp_path/"events.old");p.write_text(row("b"))
    i=m.index_events(p,i,now)
    assert i["coverage_gap"] and {r["aid"] for r in i["rows"]}=={"a","b"}

def test_timestamp_after_scan_start_is_preserved(tmp_path):
    now=dt.datetime(2026,12,23,tzinfo=dt.timezone.utc)
    p=tmp_path/"events.jsonl"
    p.write_text(json.dumps({"event_type":"model_attempt_completed","run_id":"run","attempt_id":"a","timestamp_utc":(now+dt.timedelta(microseconds=1)).isoformat(),"status":"success"})+"\n")
    idx=m.index_events(p,{},now)
    assert len(idx["rows"])==1
    assert len(m.index_events(p,idx,now+dt.timedelta(seconds=1))["rows"])==1

def test_measure_skips_trace_scan_when_no_rules(tmp_path):
    now=dt.datetime(2026,12,23,tzinfo=dt.timezone.utc)
    (tmp_path/"article.published_trace.json").write_text("{}")
    with patch.object(m,"read",side_effect=AssertionError("unexpected body read")):
        result=m.measure({},tmp_path,tmp_path,{"rows":[],"coverage_gap":False,"malformed_lines":0},now)
    assert result["trace_candidates"]==0
