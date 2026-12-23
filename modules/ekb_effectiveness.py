"""EKB-7T: observational, version-matched recurrence and exposure monitoring.
No provider calls, no publication effects, no inferred true negatives/causality.
"""
import collections
import datetime as dt
import json
import re
from pathlib import Path
from modules.ekb_auto_policy import resolve_rule, matches, delta
from modules.ekb_evidence_recovery import read, version_body, normalized, aligned_passage
from modules.editorial_knowledge_store import atomic_json

WINDOW=90
SCAN=64*1024*1024
MAX_ROWS=100000
def stamp(s):
    try:
        v=dt.datetime.fromisoformat(s.replace("Z","+00:00"))
        return v if v.tzinfo else None
    except (ValueError,TypeError,AttributeError):return None

def index_events(path,previous,now):
    """Incremental bounded tail cursor, no source/prompt/result prose retained."""
    if path.is_symlink():raise ValueError("event_ledger_symlink")
    cutoff=now-dt.timedelta(days=WINDOW)
    out={}
    with path.open("rb") as f:
        import os
        st=os.fstat(f.fileno()); identity=[st.st_dev,st.st_ino]
        same=previous.get("identity")==identity and 0<=previous.get("offset",-1)<=st.st_size
        start=previous["offset"] if same else max(0,st.st_size-SCAN)
        gap=(not same and (start>0 or bool(previous))) or (same and st.st_size-start>SCAN)
        if gap:start=max(0,st.st_size-SCAN)
        for x in previous.get("rows",[]):
            t=stamp(x.get("t"))
            if t and t>=cutoff:out[tuple(x["key"])]=x
        f.seek(start)
        if gap and start:f.readline()
        malformed=0
        while f.tell()<st.st_size:
            pos=f.tell();line=f.readline()
            if f.tell()>st.st_size or not line.endswith(b"\n"):f.seek(pos);break
            try:d=json.loads(line)
            except (ValueError, UnicodeError):malformed+=1;continue
            k=d.get("event_type");t=stamp(d.get("timestamp_utc"))
            if not t or t<cutoff:continue
            if k not in {"knowledge_prompt_dispatch","model_attempt_completed","publication_completed","report_published"}:continue
            run=d.get("run_id");cid=d.get("content_id");aid=d.get("attempt_id")
            if not isinstance(run,str):continue
            r={"t":d["timestamp_utc"],"run":run,"cid":cid,"aid":aid,"kind":k,"status":d.get("status"),"report":d.get("report_key")}
            if k=="knowledge_prompt_dispatch":
                try:p=json.loads(d["result"])
                except (ValueError,KeyError,TypeError):continue
                owners={"bob_news":"Bob","bob_report":"Bob","menzo_primary":"Menzo","alfred_quote":"Alfred"}
                if owners.get(p.get("consumer"))!=d.get("agent") or not isinstance(aid,str):continue
                ids=p.get("automatic_lesson_ids")
                if not isinstance(ids,list) or not all(isinstance(v,str) for v in ids):continue
                pinned=p.get("lesson_ids",[])
                if not isinstance(pinned,list) or not all(isinstance(v,str) for v in pinned):continue
                r.update(ids=ids,pinned=pinned,consumer=p["consumer"],manifest=p.get("automatic_manifest_sha256"),selection=p.get("selection_status"))
            elif k=="model_attempt_completed":
                if not isinstance(aid,str):continue
            elif not isinstance(cid,str):continue
            key=[k,run,aid if k in {"model_attempt_completed","knowledge_prompt_dispatch"} else cid,r["t"]]
            r["key"]=key;out[tuple(key)]=r
        offset=f.tell()
    rows=sorted(out.values(),key=lambda x:x["t"])
    return {"identity":identity,"offset":offset,"rows":rows[-MAX_ROWS:],"coverage_gap":bool(gap or previous.get("coverage_gap") or len(rows)>MAX_ROWS),"malformed_lines":previous.get("malformed_lines",0)+malformed}

def cohorts(events):
    completed={(r["run"],r["aid"]) for r in events if r["kind"]=="model_attempt_completed" and r["status"]=="success"}
    dispatch=collections.defaultdict(list);published=collections.defaultdict(list)
    exposure=collections.Counter();report=collections.Counter()
    grouped=collections.defaultdict(list)
    for r in events:
        if r["kind"]=="knowledge_prompt_dispatch" and (r["run"],r["aid"]) in completed:
            grouped[(r["run"],r["aid"])].append(r)
        elif r["kind"]=="publication_completed" and r["status"]=="success":published[r["cid"]].append(r)
    for rows in grouped.values():
        r=rows[0]
        if any((x["consumer"],x["cid"],x["selection"],x["ids"],x.get("manifest"))!=(r["consumer"],r["cid"],r["selection"],r["ids"],r.get("manifest")) for x in rows[1:]):
            # A conflicting receipt cannot qualify any subsequent publication.
            for x in rows:
                if x["consumer"]=="bob_news" and x["cid"]:dispatch[(x["run"],x["cid"])].append({**x,"selection":"ambiguous"})
            continue
        if r["consumer"].startswith("bob_"):exposure.update(set(r["ids"]))
        if r["consumer"]=="bob_report":report.update(set(r["ids"]))
        if r["consumer"]=="bob_news" and r["cid"]:dispatch[(r["run"],r["cid"])].append(r)
    return dispatch,published,exposure,report

def match_publication(trace,dispatch,published):
    from agents.canonical_event_ledger import content_id
    cid=content_id({"source_url":trace.get("source_url"),"url":trace.get("source_url")})
    t=stamp(trace.get("published_at"))
    if not cid or not t:return None
    pubs=[r for r in published.get(cid,[]) if abs((stamp(r["t"])-t).total_seconds())<=300]
    if len(pubs)!=1:return None
    p=pubs[0];ds=dispatch.get((p["run"],cid),[])
    # All successful Bob attempts must agree; provenance cannot be inferred
    # from the final publication if retries used differing lesson sets.
    if not ds or any(stamp(r["t"])>stamp(p["t"]) or r["selection"] not in {"selected","no_match","revoked"} for r in ds):return None
    sets={tuple(sorted(set(r["ids"]))) for r in ds}
    if len(sets)!=1:return None
    return set(next(iter(sets)))

def body_matches(raw,trace):
    published=normalized(trace.get("published_cleaned_full_text"))
    if not published:return False
    if normalized(raw)==published:return True
    # Publisher trace deliberately excludes its appended attribution footer.
    # Compare exactly the remaining article, only removing the known terminal
    # markup when its escaped href is the canonical source URL.
    import html
    footer=re.search(r'<p class="owtv-source-attribution">\s*<em>Fonte: <a href="([^"]+)" (?:target="_blank" rel="nofollow noopener"|rel="nofollow noopener" target="_blank")>[^<]*</a>\.</em>\s*</p>\s*$',raw)
    return bool(footer and html.unescape(footer.group(1))==trace.get("source_url") and normalized(raw[:footer.start()])==published)

def review(trace,paths,root):
    """Exact rendered-body normalization AND authenticated WP version hash.
    No-change label is a review observation, not proof of no semantic error."""
    post=trace["wp_post_id"];source_hash=trace["canonical_source_body"]["sha256"]
    published=normalized(trace.get("published_cleaned_full_text"))
    if not published:return None
    eligible=[]
    for f in paths:
        d,h=read(f,root)
        if not isinstance(d,dict) or str(d.get("post_id"))!=str(post) or d.get("body_reviewed") is not True:continue
        outcome=d.get("outcome",d.get("status"))
        if outcome not in {"reviewed_no_change","corrected_verified"}:continue
        if not (d.get("authenticated_verification") is True and d.get("verification_passed") is True or d.get("authenticated_verified") is True and d.get("public_verified") is True):continue
        if d.get("source_sha256")!=source_hash or d.get("source_url")!=trace.get("source_url"):continue
        if not stamp(d.get("at_utc")) or stamp(d["at_utc"])<stamp(trace["published_at"]):continue
        bh=(d.get("original_hashes") or {}).get("content_sha256") or d.get("before_sha256")
        ah=(d.get("result_hashes") or {}).get("content_sha256") or d.get("after_sha256")
        name=f.name.removesuffix(".audit.json")
        bd,_=read(f.with_name(name+(".before.json" if outcome=="corrected_verified" else ".review-snapshot.json")),root)
        b=version_body(bd,post,"content",bh)
        if b is None or not body_matches(b,trace):continue
        corrections=[]
        if outcome=="corrected_verified":
            ad,_=read(f.with_name(name+".after.json"),root);a=version_body(ad,post,"content",ah)
            if a is None or not isinstance(d.get("corrections"),list):continue
            complete=True
            for c in d["corrections"]:
                if not isinstance(c,dict):complete=False;break
                if c.get("field")=="title":continue
                if c.get("field")!="content" or not aligned_passage(b,a,c.get("before",""),c.get("after","")):complete=False;break
                corrections.append((c["before"],c["after"]))
            if not complete or (bh!=ah and not corrections):continue
        elif bh!=ah:continue
        eligible.append((stamp(d["at_utc"]),corrections))
    # Earliest exact review of original rendered version; contradictory same-time
    # artifacts are not resolved by file ordering.
    if not eligible:return None
    eligible.sort(key=lambda x:x[0]);first=eligible[0]
    if any(x[0]==first[0] and x[1]!=first[1] for x in eligible):return None
    return first[1]

def signature(rid,rule,b,a):
    if rid.startswith("EKB-F-D"):
        from modules.ekb_discovery import pair
        p=pair({"before":b,"after":a},allow_single=bool(rule.get("anchor")))
        if rule.get("anchor"):return bool(p and rule["anchor"] in set(p[1].split())-set(p[0].split()))
        return p==rule["spec_pair"]
    if rid.startswith("EKB-F-"):
        from modules.ekb_fidelity_policy import signature as f
        return f(rule,b,a)
    return delta(rule,b,a)

def measure(assessment,trace_root,audit_root,event_index,now):
    from modules.ekb_auto_policy import valid_trace
    events=[r for r in event_index["rows"] if stamp(r.get("t")) and stamp(r["t"])<=now]
    dispatch,published,exposure,report=cohorts(events)
    rules={}
    for rid,a in sorted(assessment.items()):
        try:r=dict(resolve_rule(rid,a))
        except (ValueError,KeyError,TypeError):continue
        if rid.startswith("EKB-F-D"):r["spec_pair"]=(a["spec"]["before"],a["spec"]["after"]);r["anchor"]=a["spec"].get("anchor")
        rules[rid]=r
    first={}
    pinned=collections.defaultdict(collections.Counter);pinned_seen=set()
    successful={(r["run"],r["aid"]) for r in events if r["kind"]=="model_attempt_completed" and r["status"]=="success"}
    for row in events:
        key=(row["run"],row["aid"])
        if row["kind"]=="knowledge_prompt_dispatch" and key in successful and key not in pinned_seen:
            pinned_seen.add(key)
            for rid in set(row.get("pinned",[])):pinned[rid][row["consumer"]]+=1
        if row["kind"]=="knowledge_prompt_dispatch" and row.get("consumer")=="bob_news" and (row["run"],row["aid"]) in successful:
            for rid in row["ids"]:
                t=stamp(row["t"]);first[rid]=min(first.get(rid,t),t)
    counts={rid:{"successful_attempts":exposure[rid],"successful_report_attempts":report[rid],
                 "before_observed_exposure":collections.Counter(),"exposed":collections.Counter(),"unexposed_after":collections.Counter(),"no_observed_exposure":collections.Counter(),"unknown_exposure":0} for rid in rules}
    # Keep only paths with matching post identities; no broad audit data export.
    paths=collections.defaultdict(list)
    for f in audit_root.glob("run-*/*.audit.json"):
        if re.fullmatch(r"\d+\.audit\.json",f.name):paths[int(f.name.split(".")[0])].append(f)
    seen={};ambiguous=set();changed=0
    cutoff=now-dt.timedelta(days=WINDOW)
    # First pass keeps only compact paths and artifact hashes; no full corpus
    # bodies in RAM. Second pass rechecks the exact same version before use.
    for f in trace_root.glob("*.published_trace.json") if rules else ():
        t,h=read(f,trace_root)
        if not isinstance(t,dict):continue
        post=t.get("wp_post_id");time=stamp(t.get("published_at"))
        if type(post) is not int or not time or not cutoff<=time<=now:continue
        if post in seen:ambiguous.add(post)
        seen[post]=(f,h,valid_trace(t,post))
    for post,(f,h,eligible) in seen.items():
        if post in ambiguous or not eligible:continue
        t,current=read(f,trace_root)
        if h!=current or not isinstance(t,dict) or not valid_trace(t,post):
            changed+=1;continue
        matching=[rid for rid,r in rules.items() if matches(r,t["source_cleaned_full_text"])]
        if not matching:continue
        ids=match_publication(t,dispatch,published)
        if ids is None:
            for rid in matching:counts[rid]["unknown_exposure"]+=1
            continue
        corrections=review(t,paths.get(post,[]),audit_root)
        for rid in matching:
            when=stamp(t["published_at"]);cohort="exposed" if rid in ids else "before_observed_exposure" if rid in first and when<first[rid] else "unexposed_after" if rid in first else "no_observed_exposure"
            c=counts[rid][cohort];c["opportunities"]+=1
            if corrections is None:continue
            c["version_matched_reviews"]+=1
            if corrections:c["any_body_correction"]+=1
            if any(signature(rid,rules[rid],b,a) for b,a in corrections):c["matching_correction"]+=1
    for rid,c in counts.items():
        for k in ("before_observed_exposure","exposed","unexposed_after","no_observed_exposure"):
            q=c[k]
            for field in ("opportunities","version_matched_reviews","any_body_correction","matching_correction"):q.setdefault(field,0)
            q["observed_recurrence_rate"]=q["matching_correction"]/q["version_matched_reviews"] if q["version_matched_reviews"] else None
        a,b=c["before_observed_exposure"],c["exposed"]
        c["comparison_ready"]=a["version_matched_reviews"]>=10 and b["version_matched_reviews"]>=10
        c["review_priority"]="repeated_observed_error" if b["matching_correction"]>=3 else "collect_evidence"
    return {"version":"ekb7t-observational-v1","window_days":WINDOW,"generated_at":now.isoformat(),
       "coverage_gap":event_index["coverage_gap"],"malformed_lines":event_index["malformed_lines"],
       "trace_candidates":len(seen),"ambiguous_traces":len(ambiguous),"changed_traces":changed,"lessons":counts,"pinned_lesson_successful_attempts":pinned,
       "limitations":["successful provider attempt is not causal exposure proof","reviewed_no_change is not independently proven absence of error","reports and pinned non-automatic lessons: attempts only, no version-matched outcome join","before is relative to first observed dispatch in retained index","matching correction signature is conservative observational proxy, not a causal effect"]}

def update(root,assessment,trace_root,audit_root,event_path,now=None):
    now=now or dt.datetime.now(dt.timezone.utc)
    p=root/"effectiveness_index.json"
    if p.is_symlink():raise ValueError("effectiveness_symlink")
    prev=json.loads(p.read_text()) if p.exists() else {}
    index=index_events(event_path,prev,now)
    registry=prev.get("rule_registry",{})
    for rid,a in assessment.items():
        registry[rid]={k:a[k] for k in ("spec","terms") if k in a}
    # Bounded monitoring registry of known patterns, never runtime authority.
    index["rule_registry"]=dict(list(registry.items())[-512:])
    result=measure(index["rule_registry"],trace_root,audit_root,index,now)
    atomic_json(p,index);atomic_json(root/"effectiveness.json",result)
    return result
