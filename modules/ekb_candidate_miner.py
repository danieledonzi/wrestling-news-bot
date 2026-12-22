"""Read-only EKB research miner. Candidate hypotheses, never runtime lessons."""
import argparse
import collections
import difflib
import hashlib
import html
import json
import os
import re
import tempfile
import unicodedata
from pathlib import Path

VERSION = "ekb7r-miner-v1"
def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()
def tokens(text):
    return re.findall(r"[\w]+(?:['\u2019][\w]+)?|[^\s\w]",
        html.unescape(re.sub(r"<[^>]*>", " ", unicodedata.normalize("NFKC", text))).casefold())
def edits(before, after):
    if not isinstance(before,str) or not isinstance(after,str) or not before or not after:
        return None
    a,b=tokens(before),tokens(after)
    if max(len(a),len(b))>150:
        return None
    result=[(a[i:j],b[k:m]) for tag,i,j,k,m in
            difflib.SequenceMatcher(a=a,b=b,autojunk=False).get_opcodes() if tag!="equal"]
    return result if 0<len(result)<=3 else None
def verified(obs):
    c=obs.get("feedback_claims",{})
    return c.get("verified") is True or c.get("verification_passed") is True or c.get("authenticated_verified") is True
def mine(projection, ledger):
    obs=projection["observations"]
    if len({x["id"] for x in ledger})!=len(ledger):
        raise ValueError("duplicate advisory IDs")
    advisory={x["id"]:x for x in ledger}
    if not set(advisory)<=set(obs):
        raise ValueError("advisory references missing observation")
    groups=collections.defaultdict(list)
    disposition={}
    for oid,o in sorted(obs.items()):
        r=advisory.get(oid,{})
        i=o.get("identity",{})
        base={"id":oid,"kind":o["kind"],"advisory_status":r.get("status","not_reviewed"),
              "advisory_family":r.get("family"),"historical_verification_claim":verified(o),
              "runtime_authority":False}
        disposition[oid]=base
        if o["kind"]!="correction":
            base["miner_status"]="non_correction_retained"
            continue
        if r.get("status") in {"rejected","style","mixed","insufficient_source"}:
            base["miner_status"]="separate_review_required"
            continue
        if o.get("detail",{}).get("excerpt_truncated"):
            base["miner_status"]="truncated"
            continue
        delta=edits(i.get("before"),i.get("after"))
        if delta is None:
            base["miner_status"]="no_bounded_token_delta"
            continue
        key={"field":i.get("field"),"edits":delta}
        cid="EKBR-"+digest(key)
        base.update(miner_status="grouped",candidate_id=cid)
        groups[cid].append((key,base,i.get("post_id")))
    candidates=[]
    for cid,members in sorted(groups.items()):
        posts={post for _,_,post in members if type(post) is int and post>0}
        if len(posts)<2:
            continue
        evidence=[{**entry,"post_id":post} for _,entry,post in members]
        candidates.append({"candidate_id":cid,"signature":members[0][0],
            "distinct_posts":len(posts),"observations":len(evidence),
            "model_confirmed":sum(x["advisory_status"]=="confirmed" for x in evidence),
            "historical_verification_claims":sum(x["historical_verification_claim"] for x in evidence),
            "families":dict(collections.Counter(x["advisory_family"] or "unclassified" for x in evidence)),
            "evidence":evidence,"status":"hypothesis_needs_context_and_counterexamples",
            "runtime_authority":False})
    ids={c["candidate_id"] for c in candidates}
    for v in disposition.values():
        if v.get("candidate_id") in ids:
            v["miner_status"]="recurring_candidate"
        elif v["miner_status"]=="grouped":
            v["miner_status"]="single_post_retained"
    return {"version":VERSION,"projection_sequence":projection["sequence"],
        "projection_tail":projection["tail_sha256"],"advisory_digest":digest(ledger),
        "summary":{"observations":len(obs),"historical_advisory":len(advisory),
                   "new_since_advisory":len(set(obs)-set(advisory)),
                   "candidate_groups":len(candidates),"dispositions":dict(collections.Counter(x["miner_status"] for x in disposition.values())),
                   "runtime_authority":False},
        "candidates":sorted(candidates,key=lambda x:(-x["distinct_posts"],x["candidate_id"])),
        "dispositions":list(disposition.values())}
def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--projection",type=Path,required=True)
    parser.add_argument("--ledger",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    a=parser.parse_args()
    if a.output.resolve() in (a.projection.resolve(),a.ledger.resolve()):
        raise ValueError("cannot overwrite inputs")
    p=json.loads(a.projection.read_text()); l=json.loads(a.ledger.read_text())
    result=mine(p,l)
    a.output.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(dir=a.output.parent)
    try:
        with os.fdopen(fd,"w") as stream:
            stream.write(canonical(result)+"\n");stream.flush();os.fsync(stream.fileno())
        os.replace(tmp,a.output)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)
    print(json.dumps(result["summary"],indent=2))
if __name__=="__main__":main()
