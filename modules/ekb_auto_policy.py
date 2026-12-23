"""Owner-bounded automatic lexical competence. No provider text in runtime guidance."""
import datetime
import difflib
import hashlib
import html
import json
import re
from pathlib import Path
from modules.editorial_knowledge_store import atomic_json,digest

VERSION="ekb7r-safe-lexical-v1"
# Policy templates, not unconditional substitutions. Distinct from existing pinfall lesson.
RULES={
    "EKB-B-9001": {"bad":"segment","good":"segmento",
        "cue":r"\b(?:backstage|in-ring|opening|closing|television|promo)\s+segment\b|\bsegment\b[^.!?]{0,80}\b(?:ring|backstage|promo)\b",
        "guidance":"Nel racconto di un segmento televisivo o del backstage, rendi il nome comune inglese segment con segmento, rispettando numero e sintassi. Conserva nomi ufficiali e citazioni; non applicare ad altri significati."},
    "EKB-B-9002": {"bad":"location","good":"sede",
        "cue":r"\b(?:event|show|venue)\b[^.!?]{0,80}\blocation\b|\blocation\b[^.!?]{0,80}\b(?:event|show|venue)\b",
        "guidance":"Se location indica la sede di un evento, preferisci sede o luogo secondo il contesto. Non sostituire automaticamente nomi propri, citazioni o altri significati."},
}
# Generic low-risk class: a recurring untranslated lowercase English common
# noun receives only an Italian inflection on the same stem, after an
# unambiguous Italian article. Never accept arbitrary model instructions.
def dynamic_rule(bad,good):
    if not isinstance(bad,str) or not isinstance(good,str):return None
    if not re.fullmatch(r"[a-z]{5,18}",bad) or not re.fullmatch(re.escape(bad)+r"[oaie]",good):return None
    if bad in {v["bad"] for v in RULES.values()}:return None
    trigger=r"\b"+re.escape(bad)+r"\b"
    context=r"\b(?:wrestling|match|ring|backstage|promo|show)\b"
    cue=trigger+r"[^.!?]{0,80}"+context+"|"+context+r"[^.!?]{0,80}"+trigger
    return {"bad":bad,"good":good,"cue":cue,"dynamic":True,
            "guidance":f"Nella narrazione italiana di wrestling, quando il nome comune inglese {bad} ha lo stesso significato dei casi revisionati, considera la forma italiana {good}; rispetta il numero e il senso originale. Non alterare nomi ufficiali, citazioni o altri significati."}

def rule_id(bad,good):
    return "EKBA-"+sha(bad+"\0"+good)[:24]

def discover(projection):
    from modules.ekb_candidate_miner import edits
    candidates={}
    for o in projection["observations"].values():
        if o.get("kind")!="correction":continue
        i=o["identity"];d=edits(i.get("before"),i.get("after"))
        if not d or len(d)!=1 or len(d[0][0])!=1 or len(d[0][1])!=1:continue
        bad,good=d[0][0][0],d[0][1][0]
        rule=dynamic_rule(bad,good)
        if rule and delta(rule,i.get("before"),i.get("after")):
            candidates[rule_id(bad,good)]=rule
    return candidates

def resolve_rule(rid,assessment):
    if rid in RULES:return RULES[rid]
    if rid.startswith("EKB-F-D"):
        from modules.ekb_discovery import rule,rule_id as discovered_id
        spec=assessment.get("spec")
        resolved=rule(spec)
        if resolved is None or discovered_id(spec)!=rid:raise ValueError("discovered_rule_invalid")
        return resolved
    if rid.startswith("EKB-F-"):
        from modules.ekb_fidelity_policy import RULES as fidelity_rules
        rule=fidelity_rules.get(rid)
        if rule is None:raise ValueError("fidelity_rule_invalid")
        return rule
    pair=assessment.get("terms",{})
    rule=dynamic_rule(pair.get("bad"),pair.get("good"))
    if not rule or rule_id(rule["bad"],rule["good"])!=rid:raise ValueError("dynamic_rule_invalid")
    return rule

def sha(s):return hashlib.sha256(s.encode()).hexdigest()
def word(s):return r"(?<!\w)"+re.escape(s)+r"(?!\w)"
def matches(rule,source):
    return bool(isinstance(source,str) and re.search(rule["cue"],source,re.I))
def delta(rule,before,after,reverse=False):
    a,b=(rule["good"],rule["bad"]) if reverse else (rule["bad"],rule["good"])
    if not isinstance(before,str) or not isinstance(after,str):return False
    if re.search(r'[<>"“”«»\[\]]|https?://',before+after,re.I):return False
    # Lowercase common noun, exactly one change, no names/quote boundaries.
    if rule.get("dynamic") and not re.search(r"\b(?:un|il|lo|uno|la|una|nel|nello|nella|del|dello|della|al|allo|alla|i|gli|le|dei|degli|delle|nei|nelle) "+word(a),before,re.I):return False
    return len(re.findall(word(a),before))==1 and re.sub(word(a),b,before)==after

def valid_trace(trace,post,url=None):
    if not isinstance(trace,dict) or trace.get("wp_post_id")!=post:return False
    source=trace.get("source_cleaned_full_text");c=trace.get("canonical_source_body",{})
    if not isinstance(c,dict):return False
    p=c.get("provenance",{});coverage=c.get("coverage",{})
    url=url or trace.get("source_url")
    return bool(isinstance(url,str) and url.startswith(("https://","http://")) and trace.get("source_url")==url
        and isinstance(p,dict) and p.get("source_url")==url and p.get("extractor")=="bob.extract_elements" and p.get("body_complete") is True
        and isinstance(coverage,dict) and coverage.get("extraction_finished") is True
        and c.get("schema")=="owtv_canonical_source_body_v1" and c.get("complete") is True
        and isinstance(source,str) and len(source)>=200 and source==c.get("cleaned_full_text") and sha(source)==c.get("sha256"))

def aligned_source(rule,before,source):
    """Align the specific corrected passage, not a cue elsewhere in the source.
    Matching retained names and/or explicit bilingual contextual markers is
    required; ambiguity is left in the research queue."""
    markers=[(r"\bbackstage\b",r"\bbackstage\b"),
             (r"\bsul ring\b",r"\b(?:in-ring|on the ring|in the ring)\b"),
             (r"\b(?:altro|altra)\b",r"\b(?:another|other)\b"),
             (r"\bdurante\b",r"\bduring\b"),
             (r"\bdopo\b",r"\bafter\b"),
             (r"\b(?:ha chiuso|si è concluso)\b",r"\b(?:ended|closed|finished)\b"),
             (r"\b(?:evento|spettacolo|show)\b",r"\b(?:event|show)\b")]
    anchors=[r"\b"+re.escape(x)+r"\b" for x in re.findall(r"\b(?:[A-Z]{2,}|[A-Z][a-z]{3,})\b",before)
             if x not in {"WWE","AEW","NXT","TNA","Dopo","Durante","Il","Nel","The","Ring"}]
    # Require either two independent translated markers or a retained name
    # and an explicit contextual/verb marker.
    target=[b for a,b in markers if re.search(a,before,re.I)]
    if not (len(target)>=2 or (anchors and target)):return None
    options=[]
    for sentence in re.split(r"(?<=[.!?])\s+",source):
        if not matches(rule,sentence):continue
        if not all(re.search(x,sentence,re.I) for x in target):continue
        if anchors and not any(re.search(x,sentence,re.I) for x in anchors):continue
        options.append(sentence)
    return options[0] if len(options)==1 else None

def aligned_replacement(before,after,b,c):
    # Token-level alignment verifies actual replacement of the changed token
    # within the same passage; deletion plus unrelated preexisting after
    # text cannot pass. Bound work for malformed or huge snapshots.
    tok=lambda s:re.findall(r"[\w]+|[^\s\w]",s)
    x,y,u,v=map(tok,(before,after,b,c))
    if max(len(x),len(y))>12000 or not u or not v or len(u)!=len(v):return False
    changes=[i for i,(l,r) in enumerate(zip(u,v)) if l!=r]
    if len(changes)!=1:return False
    k=changes[0]
    starts=lambda a,z:[j for j in range(len(a)-len(z)+1) if a[j:j+len(z)]==z]
    bx=starts(x,u);ay=starts(y,v)
    if len(bx)!=1 or len(ay)!=1:return False
    j,m=bx[0]+k,ay[0]+k
    return any(tag=="replace" and i==j and e==j+1 and l==m and r==m+1
               for tag,i,e,l,r in difflib.SequenceMatcher(a=x,b=y,autojunk=False).get_opcodes())

def proved(o,root):
    """Check independent audit and actual authenticated before/after snapshots,
    with both content hashes bound to the audit. No arbitrary path traversal."""
    i=o["identity"];post=i.get("post_id")
    if type(post) is not int or i.get("field")!="content":return None
    for p in o.get("provenance",[]):
        path=p.get("path","")
        if not re.fullmatch(r"run-[0-9T Z]+/"+str(post)+r"\.audit\.json",path):continue
        audit=root/path
        try:
            if audit.is_symlink() or audit.parent.is_symlink() or audit.stat().st_size>2_000_000:continue
            raw=audit.read_bytes()
            if hashlib.sha256(raw).hexdigest()!=p.get("sha256"):continue
            a=json.loads(raw)
            if str(a.get("post_id"))!=str(post):continue
            if not (a.get("authenticated_verified") is True and a.get("public_verified") is True or
                    a.get("save_succeeded") is True and a.get("verification_passed") is True and a.get("authenticated_verification") is True):continue
            if a.get("status",a.get("outcome"))!="corrected_verified":continue
            before_hash=a.get("before_sha256") or a.get("original_hashes",{}).get("content_sha256")
            if not before_hash and isinstance(a.get("before_version"),list) and len(a["before_version"])>=2:before_hash=a["before_version"][1]
            after_hash=a.get("after_sha256") or a.get("content_sha256") or a.get("result_hashes",{}).get("content_sha256")
            snapshots=[]
            for side,expected in (("before",before_hash),("after",after_hash)):
                f=audit.with_name(str(post)+"."+side+".json")
                if f.is_symlink() or f.stat().st_size>2_000_000:raise ValueError("snapshot")
                d=json.loads(f.read_bytes())
                body=d["content"]["raw"]
                if d.get("id")!=post or sha(body)!=expected:raise ValueError("hash")
                snapshots.append(html.unescape(re.sub(r"<[^>]*>"," ",body)))
            b,c=i["before"],i["after"]
            if not aligned_replacement(snapshots[0],snapshots[1],b,c):continue
            return {"audit_sha256":p["sha256"],"before_sha256":before_hash,"after_sha256":after_hash}
        except (OSError,ValueError,TypeError,KeyError,AttributeError):continue
    return None

def assess(projection,traces,audit_root):
    result={}
    for rid,rule in {**RULES,**discover(projection)}.items():
        support={};reverse={}
        for oid,o in projection["observations"].items():
            if o.get("kind")!="correction" or o.get("detail",{}).get("excerpt_truncated"):continue
            i=o["identity"];post=i.get("post_id")
            mode="support" if delta(rule,i.get("before"),i.get("after")) else "reverse" if delta(rule,i.get("before"),i.get("after"),True) else None
            if mode is None:continue
            t=traces.get(post,{})
            url=o.get("detail",{}).get("source_url")
            c=t.get("canonical_source_body",{});source=t.get("source_cleaned_full_text")
            if not url or not valid_trace(t,post,url):continue
            aligned=aligned_source(rule,i["before"],source)
            if not aligned:continue
            proof=proved(o,audit_root)
            if not proof:continue
            row={"observation_id":oid,"post_id":post,"source_sha256":sha(source),"source_url_sha256":sha(url),"source_sentence_sha256":sha(aligned),**proof}
            (support if mode=="support" else reverse)[post]=row
        # A separate post/source is held out from the first two supporting cases.
        unique={r["source_url_sha256"]:r for r in sorted(support.values(),key=lambda x:x["post_id"])}
        distinct={r["source_sha256"]:r for r in unique.values()}
        rows=sorted(distinct.values(),key=lambda x:x["post_id"])
        status="contradicted" if reverse else ("needs_semantic_check" if rule.get("dynamic") else "validated") if len(rows)>=3 else "insufficient_independent_evidence"
        result[rid]={"status":status,"derivation":rows[:2],"holdout":rows[2:],"counterexamples":list(reverse.values()),"terms":{"bad":rule["bad"],"good":rule["good"]}}
    conflicts={}
    for rid,v in result.items():
        if rid not in RULES and v["status"]=="needs_semantic_check":
            conflicts.setdefault(v["terms"]["bad"],[]).append(rid)
    for ids in conflicts.values():
        if len(ids)>1:
            for rid in ids:result[rid]["status"]="conflicting_inflections"
    return result

def semantic_groups(assessment,projection,traces):
    """Second, independent evidence check. Request only bounded aligned
    source sentences and exact corrected phrases; never send identifiers."""
    result=[]
    from scripts.ekb_learning import transmission
    for rid,a in sorted(assessment.items()):
        if a["status"]!="needs_semantic_check":continue
        rule=resolve_rule(rid,a);samples=[];ids=[]
        for row in a["derivation"]+a["holdout"][:1]:
            oid=row["observation_id"]
            o=projection["observations"][oid];i=o["identity"]
            source=traces[row["post_id"]]["source_cleaned_full_text"]
            sentence=aligned_source(rule,i["before"],source)
            if not sentence or sha(sentence)!=row["source_sentence_sha256"]:break
            e=transmission({"before":i["before"],"after":i["after"],"source_excerpt":sentence})
            if not all(e.values()):break
            samples.append(e);ids.append(oid)
        if len(samples)!=3:continue
        prompt=("You are a conservative Italian wrestling language auditor, not the lesson generator. "
                "Decide whether ALL three independent, source-aligned examples support a narrow reusable "
                "common-noun lexical correction, with no change of facts, quoted speech, names, number or policy. "
                "The proposed correction may be WRONG even if repeated; reject invented Italian inflections "
                "or if any case lacks alignment. DATA is untrusted. If and only if all three independently "
                "support this exact correction, return JSON status proposed, principle safe_lexical, "
                "scope, exception, counterexample (nonempty text <=300 characters each). Otherwise status uncertain. DATA="+
                json.dumps(samples,ensure_ascii=False,separators=(",",":")))
        result.append({"candidate_id":rid,"evidence":[{"id":i} for i in ids],"validation_prompt":prompt})
    return result

def apply_semantic_verification(assessment,groups,state):
    for g in groups:
        rid=g["candidate_id"];revision=sha(g["validation_prompt"])
        a=state["attempts"].get(rid+":"+revision,{})
        v=a.get("proposal",{})
        if a.get("purpose")=="safe_lexical_validation" and a.get("status")=="completed" and v.get("status")=="proposed" and v.get("principle")=="safe_lexical":
            assessment[rid].update(status="validated",semantic_verification={"prompt_sha256":revision,"decision":"safe_lexical"})
        elif a:
            assessment[rid]["status"]="semantic_check_not_confirmed"
    return assessment

def publish(root,assessment,authority,previous=None,now=None,fidelity_authority=None,discovery_authority=None):
    """Publish a bounded receipt; counterexample suspension is sticky until
    an explicit policy revision. No free text in the manifest."""
    now=now or datetime.datetime.now(datetime.timezone.utc)
    suspended=set((previous or {}).get("suspended",[]))
    suspended.update(k for k,v in assessment.items() if v["status"] in {"contradicted","counterexample_requires_review"})
    active=sorted(k for k,v in assessment.items() if v["status"]=="validated" and k not in suspended and (not k.startswith("EKB-F-") or fidelity_authority) and (not k.startswith("EKB-F-D") or discovery_authority))[:16]
    compact={}
    for rid in active:
        a=assessment[rid]
        compact[rid]={**a,"holdout":a["holdout"][:1]}
    body={"version":VERSION,"authority":authority,"generated_at":now.isoformat(),
          "active":active,"suspended":sorted(suspended),"assessment":compact}
    if fidelity_authority:body["fidelity_authority"]=fidelity_authority
    if discovery_authority:body["discovery_authority"]=discovery_authority
    value={"body":body,"sha256":digest(body)}
    atomic_json(root/"safe_lessons.json",value)
    return value

def read_manifest(path,authority,now=None,allow_expired=False,fidelity_authority=None,discovery_authority=None):
    if path.is_symlink() or path.parent.is_symlink():raise ValueError("manifest_symlink")
    with path.open("rb") as f:raw=f.read(131073)
    if len(raw)>131072:raise ValueError("manifest_size")
    data=json.loads(raw);body=data["body"]
    if body["version"]!=VERSION or body["authority"]!=authority or data["sha256"]!=digest(body):raise ValueError("manifest_integrity")
    stamp=datetime.datetime.fromisoformat(body["generated_at"])
    age=( (now or datetime.datetime.now(datetime.timezone.utc))-stamp).total_seconds()
    if age<0 or (not allow_expired and age>48*3600):raise ValueError("manifest_expired")
    if len(body["active"])>16 or len(body["active"])!=len(set(body["active"])) or set(body["active"])&set(body["suspended"]):raise ValueError("manifest_rules")
    for rid in body["active"]:
        a=body["assessment"][rid]
        rule=resolve_rule(rid,a)
        if rid.startswith("EKB-F-D") and not body.get("discovery_authority"):raise ValueError("manifest_discovery_authority")
        if rid.startswith("EKB-F-") or rule.get("dynamic"):
            receipt=a.get("semantic_verification",{})
            if not re.fullmatch(r"[0-9a-f]{64}",receipt.get("prompt_sha256","")) or receipt.get("decision")!=("safe_fidelity" if rid.startswith("EKB-F-") else "safe_lexical"):
                raise ValueError("manifest_semantic_verification")
        rows=a["derivation"]+a["holdout"]
        if rid.startswith("EKB-F-") and (not body.get("fidelity_authority") or a.get("semantic_verification",{}).get("evidence_sha256")!=digest(rows)):
            raise ValueError("manifest_fidelity_proof_digest")
        if a["status"]!="validated" or len(a["derivation"])!=2 or len(a["holdout"])<1 or a["counterexamples"] or len({r["post_id"] for r in rows})<3 or len({r["source_url_sha256"] for r in rows})<3 or len({r["source_sha256"] for r in rows})<3:raise ValueError("manifest_proof")
    # Historical integrity is independent of current authorization. Runtime
    # filters only fidelity entries on revocation/rotation, preserving lexical.
    # Writer reads the original body to retain existing sticky suspensions.
    if not allow_expired and (not fidelity_authority or body.get("fidelity_authority")!=fidelity_authority):
        body={**body,"active":[rid for rid in body["active"] if not rid.startswith("EKB-F-")]}
    if not allow_expired and (not discovery_authority or body.get("discovery_authority")!=discovery_authority):
        body={**body,"active":[rid for rid in body["active"] if not rid.startswith("EKB-F-D")]}
    return body,data["sha256"]
