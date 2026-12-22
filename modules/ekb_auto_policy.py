"""Owner-bounded automatic lexical competence. No provider text in runtime guidance."""
import datetime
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
def sha(s):return hashlib.sha256(s.encode()).hexdigest()
def word(s):return r"(?<!\w)"+re.escape(s)+r"(?!\w)"
def matches(rule,source):
    return bool(isinstance(source,str) and re.search(rule["cue"],source,re.I))
def delta(rule,before,after,reverse=False):
    a,b=(rule["good"],rule["bad"]) if reverse else (rule["bad"],rule["good"])
    if not isinstance(before,str) or not isinstance(after,str):return False
    if re.search(r'[<>"“”«»\[\]]|https?://',before+after,re.I):return False
    # Lowercase common noun, exactly one change, no names/quote boundaries.
    return len(re.findall(word(a),before))==1 and re.sub(word(a),b,before)==after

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
            if b not in snapshots[0] or c not in snapshots[1] or b in snapshots[1]:continue
            return {"audit_sha256":p["sha256"],"before_sha256":before_hash,"after_sha256":after_hash}
        except (OSError,ValueError,TypeError,KeyError,AttributeError):continue
    return None

def assess(projection,traces,audit_root):
    result={}
    for rid,rule in RULES.items():
        support={};reverse={}
        for oid,o in projection["observations"].items():
            if o.get("kind")!="correction" or o.get("detail",{}).get("excerpt_truncated"):continue
            i=o["identity"];post=i.get("post_id")
            mode="support" if delta(rule,i.get("before"),i.get("after")) else "reverse" if delta(rule,i.get("before"),i.get("after"),True) else None
            if mode is None:continue
            t=traces.get(post,{})
            url=o.get("detail",{}).get("source_url")
            c=t.get("canonical_source_body",{});source=t.get("source_cleaned_full_text")
            if not (url and t.get("source_url")==url and t.get("wp_post_id")==post and c.get("complete") is True and isinstance(source,str) and c.get("cleaned_full_text")==source and sha(source)==c.get("sha256")):continue
            if not matches(rule,source):continue
            proof=proved(o,audit_root)
            if not proof:continue
            row={"observation_id":oid,"post_id":post,"source_sha256":sha(source),"source_url_sha256":sha(url),**proof}
            (support if mode=="support" else reverse)[post]=row
        # A separate post/source is held out from the first two supporting cases.
        unique={r["source_url_sha256"]:r for r in sorted(support.values(),key=lambda x:x["post_id"])}
        distinct={r["source_sha256"]:r for r in unique.values()}
        rows=sorted(distinct.values(),key=lambda x:x["post_id"])
        status="contradicted" if reverse else "validated" if len(rows)>=3 else "insufficient_independent_evidence"
        result[rid]={"status":status,"derivation":rows[:2],"holdout":rows[2:],"counterexamples":list(reverse.values())}
    return result

def publish(root,assessment,authority,previous=None,now=None):
    """Publish a bounded receipt; counterexample suspension is sticky until
    an explicit policy revision. No free text in the manifest."""
    now=now or datetime.datetime.now(datetime.timezone.utc)
    suspended=set((previous or {}).get("suspended",[]))
    suspended.update(k for k,v in assessment.items() if v["status"]=="contradicted")
    body={"version":VERSION,"authority":authority,"generated_at":now.isoformat(),
          "active":sorted(k for k,v in assessment.items() if v["status"]=="validated" and k not in suspended),
          "suspended":sorted(suspended),"assessment":assessment}
    value={"body":body,"sha256":digest(body)}
    atomic_json(root/"safe_lessons.json",value)
    return value

def read_manifest(path,authority,now=None,allow_expired=False):
    if path.is_symlink() or path.parent.is_symlink():raise ValueError("manifest_symlink")
    with path.open("rb") as f:raw=f.read(131073)
    if len(raw)>131072:raise ValueError("manifest_size")
    data=json.loads(raw);body=data["body"]
    if body["version"]!=VERSION or body["authority"]!=authority or data["sha256"]!=digest(body):raise ValueError("manifest_integrity")
    stamp=datetime.datetime.fromisoformat(body["generated_at"])
    age=( (now or datetime.datetime.now(datetime.timezone.utc))-stamp).total_seconds()
    if age<0 or (not allow_expired and age>48*3600):raise ValueError("manifest_expired")
    if not set(body["active"]+body["suspended"])<=set(RULES) or set(body["active"])&set(body["suspended"]):raise ValueError("manifest_rules")
    for rid in body["active"]:
        a=body["assessment"][rid]
        rows=a["derivation"]+a["holdout"]
        if a["status"]!="validated" or len(a["derivation"])!=2 or len(a["holdout"])<1 or a["counterexamples"] or len({r["post_id"] for r in rows})<3 or len({r["source_url_sha256"] for r in rows})<3 or len({r["source_sha256"] for r in rows})<3:raise ValueError("manifest_proof")
    return body,data["sha256"]
