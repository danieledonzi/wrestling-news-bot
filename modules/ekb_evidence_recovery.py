"""Read-only historical evidence recovery. Never equate archive evidence with gold."""
import collections
import hashlib
import html
import json
import re
from pathlib import Path
from modules.ekb_auto_policy import valid_trace,sha

MAX_FILE=8*1024*1024

def read(path,root):
    try:
        if path.is_symlink() or root.is_symlink() or not path.resolve().is_relative_to(root.resolve()) or any(x.is_symlink() for x in path.parents if x.is_relative_to(root)) or path.stat().st_size>MAX_FILE:return None,None
        raw=path.read_bytes()
        return json.loads(raw),hashlib.sha256(raw).hexdigest()
    except (OSError,ValueError,TypeError):return None,None

def text(html_text):
    if not isinstance(html_text,str):return ""
    return html.unescape(re.sub(r"<[^>]*>"," ",html_text))

def normalized(s):
    return " ".join(text(s).split())

def audits(o,root):
    for p in o.get("provenance",[]):
        rel=p.get("path","")
        if not re.fullmatch(r"(?:run-[0-9T Z]+(?:/localized-grammar)?|owner-decisions-[0-9TZ]+|[0-9]{4}-[0-9]{2}-[0-9]{2}-pilot)/\d+(?:\.[a-z-]+)*\.(?:audit|duplicate-audit|duplicate-review)\.json",rel):continue
        f=root/rel;d,h=read(f,root)
        if isinstance(d,dict) and h==p.get("sha256"):yield f,d,h

def version_body(d,post,field,expected):
    if not isinstance(d,dict) or str(d.get("id"))!=str(post) or not isinstance(d.get(field),dict):return None
    raw=d[field].get("raw")
    return raw if isinstance(raw,str) and expected and sha(raw)==expected else None

def aligned_passage(before,after,b,c):
    """Prove the old/new phrases occupy the same local passage, with shared context."""
    import difflib
    tok=lambda s:re.findall(r"[\w]+|[^\s\w]",text(s))
    x,y,u,v=map(tok,(before,after,b,c))
    if not u or not v or u==v or max(len(x),len(y))>12000:return False
    def starts(a,z):return [j for j in range(len(a)-len(z)+1) if a[j:j+len(z)]==z]
    bx,ay=starts(x,u),starts(y,v)
    if len(bx)!=1 or len(ay)!=1:return False
    j,m=bx[0],ay[0]
    # All edits within the phrase must align with its counterpart, not a
    # deletion in one place and unrelated preexisting replacement elsewhere.
    ops=difflib.SequenceMatcher(a=x,b=y,autojunk=False).get_opcodes()
    changed=False
    for tag,i,e,l,r in ops:
        if tag=="equal":continue
        if i<j+len(u) and e>j or l<m+len(v) and r>m:
            if not (j<=i<=e<=j+len(u) and m<=l<=r<=m+len(v)):return False
            changed=True
    if not changed:return False
    # Test equal context on at least one side; article title may be whole text.
    if j==m==0 and len(u)==len(x) and len(v)==len(y):return True
    left=x[max(0,j-4):j];right=x[j+len(u):j+len(u)+4]
    return bool(left and left==y[max(0,m-len(left)):m] or right and right==y[m+len(v):m+len(v)+len(right)])

def correction_proof(o,root):
    i=o["identity"];post=i.get("post_id");field=i.get("field")
    if type(post) is not int or field not in {"title","content"}:return None
    for f,a,h in audits(o,root):
        if str(a.get("post_id"))!=str(post):continue
        if not (a.get("authenticated_verified") is True and a.get("public_verified") is True or a.get("save_succeeded") is True and a.get("verification_passed") is True and a.get("authenticated_verification") is True):continue
        if a.get("status",a.get("outcome"))!="corrected_verified":continue
        bh=a.get("before_title_sha256" if field=="title" else "before_sha256") or (a.get("original_hashes") or {}).get(field+"_sha256")
        ah=a.get("after_title_sha256" if field=="title" else "after_sha256") or a.get(field+"_sha256") or (a.get("result_hashes") or {}).get(field+"_sha256")
        if not bh and isinstance(a.get("before_version"),list) and len(a["before_version"])>=2:bh=a["before_version"][0 if field=="title" else 1]
        prefix=f.name.removesuffix(".audit.json")
        bd,_=read(f.with_name(prefix+".before.json"),root);ad,_=read(f.with_name(prefix+".after.json"),root)
        before,after=version_body(bd,post,field,bh),version_body(ad,post,field,ah)
        if before is None or after is None:continue
        if aligned_passage(before,after,i.get("before",""),i.get("after","")):
            return {"audit_sha256":h,"before_sha256":bh,"after_sha256":ah,"before_body":before,"after_body":after}
    return None

def report_index(root):
    """Recovered ordered original report blocks; no canonical Bob trace forgery."""
    rows=collections.defaultdict(list)
    if not root.is_dir():return {}
    for f in root.glob("*.json"):
        d,h=read(f,root)
        if not isinstance(d,dict) or d.get("content_contract") not in {None,"simone_full_ordered_report_v1","owner_authorized_original_factual_report_v1"}:continue
        post=d.get("post",{}).get("id");url=d.get("job",{}).get("source_url")
        blocks=d.get("blocks");ix=d.get("translated_indexes")
        if type(post) is not int or not isinstance(url,str) or not url.startswith(("https://","http://")) or not isinstance(blocks,list):continue
        if isinstance(ix,list) and ix and all(type(j) is int and 0<=j<len(blocks) for j in ix) and ix==sorted(set(ix)):
            chunks=[blocks[j].get("text") if isinstance(blocks[j],dict) else None for j in ix]
        else:
            chunks=[b.get("text") for b in blocks if isinstance(b,dict) and b.get("type") in {"paragraph","heading","text","quote"}]
        if not chunks or any(not isinstance(s,str) or not s.strip() for s in chunks):continue
        source="\n".join(chunks)
        rows[post].append({"post_id":post,"url":url,"body":source,"sha256":sha(source),"artifact_sha256":h,"kind":"ordered_report_archive","content_contract":d.get("content_contract")})
    return {k:v[0] for k,v in rows.items() if len({(r["url"],r["sha256"]) for r in v})==1}

def source_record(post,traces,reports):
    t=traces.get(post)
    if valid_trace(t,post):
        return {"post_id":post,"url":t["source_url"],"body":t["source_cleaned_full_text"],"sha256":t["canonical_source_body"]["sha256"],"kind":"canonical_trace"}
    return reports.get(post)

def bounded(s):
    from scripts.ekb_learning import transmission
    return transmission({"source_excerpt":s})["source_excerpt"]

def lead(s):
    # Bound to complete sentences/paragraphs.
    parts=re.split(r"(?<=[.!?])\s+|\n+",s);chosen=[]
    for part in parts:
        if len(" ".join(chosen+[part]).encode())>2200:break
        chosen.append(part)
    return bounded(" ".join(chosen))

def excerpt(o,source,advisory,proof):
    body=source["body"];i=o["identity"]
    # Prefer literal source quote from prior review, never trust the model's
    # paraphrase as source. Whole short article is a bounded advisory input.
    if len(body.encode())<=2200:return bounded(body)
    clues=[o.get("detail",{}).get("source_excerpt"),advisory.get("evidence")]
    for item in list(clues):
        if isinstance(item,str):clues.extend(re.findall(r'["“«]([^"”»\n]{8,260})["”»]',item))
    sentences=re.split(r"(?<=[.!?])\s+|\n+",body)
    for cue in clues:
        if isinstance(cue,str) and len(cue.strip())>=8:
            hits=[idx for idx,s in enumerate(sentences) if cue.casefold() in s.casefold()]
            if len(hits)==1:
                idx=hits[0];return bounded(" ".join(sentences[max(0,idx-1):idx+2]))
    target=" ".join(str(i.get(k,"")) for k in ("before","after"))
    if proof:
        for paragraph in re.split(r"</(?:p|h[1-6])>",proof["before_body"],flags=re.I):
            if normalized(i.get("before","")) in normalized(paragraph):
                target+=" "+normalized(paragraph);break
    anchors={x.casefold() for x in re.findall(r"\b(?:[A-Z]{2,}|[A-Z][a-z]{3,}|[0-9]+(?:[.,][0-9]+)?)\b",target)}
    anchors-={"the","and","il","la","un","wwe","aew","tna","nxt","raw","come","dopo","durante"}
    scores=[(len(anchors & {w.casefold() for w in re.findall(r"\b[\w]+\b",s)}),idx) for idx,s in enumerate(sentences)]
    if not scores:return None
    top,idx=max(scores)
    if not top or sum(x==top for x,_ in scores)!=1:return None
    return bounded(" ".join(sentences[max(0,idx-1):idx+2]))

def pair_snapshots(projection,root):
    expected=collections.defaultdict(set)
    for o in projection["observations"].values():
        if o.get("kind")!="pair_feedback":continue
        i=o["identity"]
        for label in ("first","second"):
            v=i.get(label+"_version")
            if isinstance(v,dict) and v.get("content_sha256") and v.get("title_sha256"):
                expected[i.get(label+"_post_id")].add((v["content_sha256"],v["title_sha256"]))
    found={}
    for run in root.glob("run-*"):
        if run.is_symlink() or not run.is_dir():continue
        for f in run.glob("*.json"):
            if not re.fullmatch(r"\d+(?:\.[a-z-]+)*\.(?:before|after|material)\.json",f.name):continue
            post=int(f.name.split(".")[0])
            if post not in expected:continue
            d,_=read(f,root)
            if not isinstance(d,dict):continue
            if isinstance(d.get("post"),dict):d=d["post"]
            for ch,th in expected[post]:
                c=version_body(d,post,"content",ch);t=version_body(d,post,"title",th)
                if c is not None and t is not None:
                    e=lead(normalized(t)+". "+normalized(c))
                    if e:found[(post,ch,th)]=e
    return found

def recover(projection,ledger,traces,reports,audit_root):
    """All non-gold cases retain explicit tier; no model call or source fetch."""
    from scripts.ekb_learning import evidence,pair_prompt,transmission
    advisory={x["id"]:x for x in ledger};result={}
    snapshots=None
    for oid,o in projection["observations"].items():
        i=o["identity"];kind=o["kind"]
        if kind=="pair_feedback":
            if pair_prompt(o,traces):continue
            sources=[source_record(i.get(k),traces,reports) for k in ("first_post_id","second_post_id")]
            if all(sources):
                excerpts=[lead(s["body"]) for s in sources]
                if all(excerpts) and excerpts[0]!=excerpts[1]:
                    result[oid]={"tier":"archive_pair_source","source_a":excerpts[0],"source_b":excerpts[1],"hashes":[s["sha256"] for s in sources]};continue
            if snapshots is None:snapshots=pair_snapshots(projection,audit_root)
            versions=[i.get(k+"_version") for k in ("first","second")]
            if all(isinstance(v,dict) for v in versions):
                keys=[(i.get(label+"_post_id"),v.get("content_sha256"),v.get("title_sha256")) for label,v in zip(("first","second"),versions)]
                if all(k in snapshots for k in keys) and snapshots[keys[0]]!=snapshots[keys[1]]:
                    result[oid]={"tier":"versioned_pair_snapshots","source_a":snapshots[keys[0]],"source_b":snapshots[keys[1]],"hashes":[k[1] for k in keys]};continue
            # Retain exact audit rationale as unverified feedback, not pair truth;
            # never infer a duplicate decision from it.
            if any(audits(o,audit_root)):
                reason=bounded(o.get("detail",{}).get("reason",""))
                if reason:result[oid]={"tier":"audit_pair_claim","reason":reason}
            continue
        if kind!="correction" or o.get("detail",{}).get("excerpt_truncated"):continue
        if evidence(o,traces.get(i.get("post_id"))):continue
        r=advisory.get(oid,{})
        if r.get("status") in {"rejected","style","mixed"}:continue
        proof=correction_proof(o,audit_root)
        s=source_record(i.get("post_id"),traces,reports)
        ex=None
        if s and s["url"]==o.get("detail",{}).get("source_url"):
            ex=excerpt(o,s,r,proof)
        data=transmission({"before":i.get("before"),"after":i.get("after"),"source_excerpt":ex})
        if not data["before"] or not data["after"]:
            # Remove only link attributes, never transmit destinations. Preserve
            # text, markup boundary and spacing relevant to the correction.
            def strip_links(s):
                if not isinstance(s,str):return None
                return re.sub(r"<a\s+[^>]*>","<a>",s,flags=re.I)
            data=transmission({"before":strip_links(i.get("before")),"after":strip_links(i.get("after")),"source_excerpt":ex})
        if not data["before"] or not data["after"] or data["before"]==data["after"]:continue
        if ex:
            result[oid]={"tier":"archive_source","data":data,"source_sha256":s["sha256"],"proof":bool(proof)}
        elif proof:
            result[oid]={"tier":"verified_correction_only","data":data,"proof":True}
        elif any(audits(o,audit_root)):
            result[oid]={"tier":"audit_correction_claim","data":data,"proof":False}
    return result
