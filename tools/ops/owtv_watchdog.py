#!/usr/bin/env python3
"""Independent OWTV operational watchdog; no AI calls, no production writes."""
import argparse, collections, datetime as dt, json, os, pathlib, shutil, smtplib, ssl, subprocess, sys, tempfile, urllib.request, urllib.error
from email.message import EmailMessage
ROOT=pathlib.Path("/opt/owtv/wrestling-news-bot")
STATE=pathlib.Path("/opt/owtv/watchdog_state.json")
CONFIG=pathlib.Path("/opt/owtv/report_email.env")
UTC=dt.timezone.utc
code_root=pathlib.Path(__file__).resolve()
code_root=code_root.parents[2] if code_root.parent.name == "ops" else ROOT
if str(code_root) not in sys.path:
    sys.path.insert(0, str(code_root))
from modules.report_assurance import (
    PREFIX, alert_text, closed_report_keys, coverage, notification_delta, retained_report_issues,
    verify_public_coverage, apply_public_checks, update_coverage_ledger, weekly_coverage_summary,
)
def now(): return dt.datetime.now(UTC)
def stamp(v):
    try:return dt.datetime.fromisoformat(str(v).replace("Z","+00:00")).astimezone(UTC)
    except (ValueError,TypeError):return None
def read_json(p):
    return json.loads(p.read_text(encoding="utf-8"))
def recent_rows(path,t):
    # Bound reads, but never silently accept truncated coverage.
    with path.open("rb") as f:
        size=f.seek(0,2); f.seek(max(0,size-8*1024*1024))
        if size>8*1024*1024:f.readline()
        rows=[]
        for line in f:
            try:r=json.loads(line)
            except ValueError:continue
            ts=stamp(r.get("timestamp"))
            if ts and t-dt.timedelta(minutes=75)<=ts<=t+dt.timedelta(minutes=2): rows.append(r)
        return rows
def detect(rows,summary,t):
    issues={}
    groups=collections.defaultdict(list)
    for r in rows:
        if r.get("status") in ("called","failed"):
            groups[(r.get("agent"),r.get("phase"))].append(r)
    for (agent,phase),rr in groups.items():
        rr.sort(key=lambda r:r.get("timestamp",""))
        failures=[]
        for r in reversed(rr):
            if r.get("status")!="failed":break
            failures.append(r)
        if len(failures)>=3:
            issues[f"gemini:{agent}:{phase}"]=f"{agent}/{phase}: {len(failures)} errori consecutivi; ultimo modello {failures[0].get('model_requested')}; errore {str(failures[0].get('result') or failures[0].get('reason') or 'provider failure')[:240]}"
    end=stamp(summary.get("ended_at"))
    if not end or t-end>dt.timedelta(minutes=75):
        issues["stale_cycle"]="Nessun ciclo completato negli ultimi 75 minuti"
    if end and t-end<=dt.timedelta(minutes=75):
        d=summary.get("editorial_director_active") or {}
        m=summary.get("massy_handoff") or {}
        if m.get("to_menzo",0)>0 and d.get("status") not in (None,"VALIDATED"):
            issues["menzo"]=f"Director non validato: {d.get('status')}; {d.get('fallback_reason')}"
        for key in ("publisher_handoff","simone_publish_handoff"):
            h=summary.get(key) or {}
            if h.get("errors",0) or h.get("wp_not_ready",0):
                issues[key]=f"{key}: errors={h.get('errors',0)}, wp_not_ready={h.get('wp_not_ready',0)}"
        b=summary.get("bob_handoff") or {}
        if not b.get("ready_for_alfred",0) and (b.get("errors",0) or b.get("translation_validation_failed",0) or b.get("translation_pending",0)):
            issues["bob"]="Bob non ha prodotto articoli validi: "+str({k:b.get(k) for k in ("errors","translation_validation_failed","translation_pending")})
        if summary.get("runtime_exit_code",0)!=0:issues["runtime"]="Runtime exit non zero"
    return issues
def report_issues(pending,history,latest,t, *, assurance_active=False):
    issues={}
    published={k for k,r in history.items() if isinstance(r,dict) and r.get("wp_post_id")}
    for row in pending.get("reports",[]):
        if not isinstance(row,dict):continue
        key=str(row.get("report_key") or "")
        if not key or key in published or row.get("status") in ("published","already_published","retired_owner_no_recovery") or (assurance_active and key.startswith("special_event_")):continue
        status=row.get("status")
        if status=="deferred_model_contract":
            issues["report_contract:"+key]="Report bloccato dal contratto di generazione: "+key
    for row in latest.get("results",[]):
        key=str(row.get("report_key") or "")
        if not key or key in published or (assurance_active and key.startswith("special_event_")):continue
        if row.get("status")=="identity_collision":
            issues["report_identity:"+key]="Collisione di identita della fonte: "+key
        if row.get("status")=="deferred_model_contract":
            issues["report_contract:"+key]="Report bloccato dal contratto di generazione: "+key
    return issues

def systemctl(*args):
    return subprocess.run(["systemctl",*args],capture_output=True,text=True,timeout=10).stdout.strip()
def probe(url):
    try:
        req=urllib.request.Request(url,headers={"User-Agent":"OWTV-Operational-Watchdog/1.0"})
        with urllib.request.urlopen(req,timeout=12) as res:
            return 200<=res.status<400
    except Exception:return False
def public_report_post(post_id):
    # Fixed trusted host: never fetch a URL supplied by an article/registry.
    url=f"https://news.openwrestlingtv.com/wp-json/wp/v2/posts/{int(post_id)}?_fields=id,status,title,content"
    try:
        req=urllib.request.Request(url,headers={"User-Agent":"OWTV-Report-Assurance/2.0"})
        with urllib.request.urlopen(req,timeout=5) as res:
            data=json.loads(res.read(2*1024*1024))
            return ("ok",data) if data.get("id")==int(post_id) else ("unavailable",{})
    except urllib.error.HTTPError as exc:
        return ("missing",{}) if exc.code in (404,410) else ("unavailable",{})
    except (OSError,ValueError,TypeError):
        return "unavailable",{}

def config():
    result={}
    for line in CONFIG.read_text().splitlines():
        if line.strip() and not line.lstrip().startswith("#") and "=" in line:
            k,v=line.split("=",1);result[k.strip()]=v.strip().strip('"').strip("'")
    return result
def send(subject,body):
    c=config()
    msg=EmailMessage();msg["From"]=c.get("MAIL_FROM") or c["SMTP_USER"];msg["To"]=c["MAIL_TO"];msg["Subject"]=subject;msg.set_content(body)
    port=int(c.get("SMTP_PORT","465"));ctx=ssl.create_default_context()
    client=smtplib.SMTP_SSL(c["SMTP_HOST"],port,context=ctx,timeout=30) if port==465 else smtplib.SMTP(c["SMTP_HOST"],port,timeout=30)
    with client:
        if port!=465:client.starttls(context=ctx)
        client.login(c["SMTP_USER"],c["SMTP_PASSWORD"])
        refused=client.send_message(msg)
        if refused:raise RuntimeError("SMTP recipient refused")
def save(data):
    fd,name=tempfile.mkstemp(prefix=".watchdog-",dir=STATE.parent)
    try:
        with os.fdopen(fd,"w") as f:json.dump(data,f,indent=2)
        os.replace(name,STATE)
    finally:
        if os.path.exists(name):os.unlink(name)
# Reporting-only severity gate. The underlying detectors and report assurance
# remain authoritative; all observed conditions are retained for the weekly audit.
def critical_issues(issues, old, t):
    immediate={"stale_cycle","timer","wordpress","disk"}
    pending=old.get("first_seen") or {}
    seen={}
    critical={}
    for key,value in issues.items():
        first=stamp(pending.get(key))
        if not first or first>t:
            first=t
        seen[key]=first.isoformat()
        # Existing report-assurance thresholds are already policy decisions:
        # never delay or suppress their alerts/collision/contract failures.
        if (key in immediate or key.startswith((PREFIX,"report_contract:","report_identity:"))
                or t-first>=dt.timedelta(minutes=75)):
            critical[key]=value
    return critical,seen

def selftest():
    t=now(); s={"ended_at":t.isoformat(),"massy_handoff":{"to_menzo":5},"editorial_director_active":{"status":"VALIDATED"}}
    r={"timestamp":t.isoformat(),"agent":"Bob","phase":"report","status":"failed","result":"Request has empty input."}
    assert "gemini:Bob:report" in detect([r]*3,s,t)
    assert not detect([r]*3+[{**r,"status":"called"}],s,t)
    assert not detect([],s,t)
    assert "menzo" in detect([], {**s,"editorial_director_active":{"status":"PROVIDER_FAILED"}},t)
    assert "stale_cycle" in detect([],{},t)
    assert "publisher_handoff" in detect([],{**s,"publisher_handoff":{"errors":1}},t)
    print("6 offline assertions passed")
def main():
    a=argparse.ArgumentParser();a.add_argument("--selftest",action="store_true");a.add_argument("--test-email",action="store_true");a.add_argument("--preview",action="store_true");args=a.parse_args()
    if args.selftest:selftest();return
    if args.test_email:
        send("OWTV - TEST watchdog operativo","Test di consegna del nuovo watchdog OWTV. Nessun incidente simulato e nessuna chiamata AI.");print("TEST SMTP accepted");return
    t=now()
    try:old=read_json(STATE)
    except FileNotFoundError:old={}
    except Exception:old={}
    issues={}
    try:issues.update(detect(recent_rows(ROOT/"state/newsroom/gemini_call_ledger.jsonl",t),read_json(ROOT/"artifacts/newsroom/run_summary.json"),t))
    except Exception as e:issues["telemetry"]="Telemetria non leggibile: "+type(e).__name__
    if systemctl("is-active","owtv-bot.timer")!="active":issues["timer"]="Timer newsroom inattivo"
    status=systemctl("show","owtv-bot.service","-p","Result","--value")
    if status not in ("success",""):issues["service"]="Servizio newsroom: "+status
    d=shutil.disk_usage(ROOT)
    if d.used/d.total>=.9:issues["disk"]=f"Disco occupato al {100*d.used/d.total:.1f}%"
    wp_ok=all(probe(u) for u in ("https://news.openwrestlingtv.com/","https://news.openwrestlingtv.com/wp-json/"))
    wp_fail=0 if wp_ok else int(old.get("wp_fail",0))+1
    if wp_fail>=2:issues["wordpress"]="Homepage o REST API non raggiungibili per due controlli consecutivi"
    try:
        b=read_json(ROOT/"state/newsroom/massy_board_latest.json")
        if b.get("feeds") and len(b.get("feed_errors") or [])>=len(b["feeds"]):issues["feeds"]="Tutti i feed RSS risultano in errore"
    except Exception:issues["massy_telemetry"]="Board Massy non leggibile"
    previous=old.get("notified",{})
    report_coverage={}
    public_checks={}
    source_events=dict(old.get("report_source_events") or {})
    try:
        newsroom=ROOT/"state/newsroom"
        pending=read_json(newsroom/"simone_pending_reports.json")
        history=read_json(newsroom/"simone_report_history.json")
        latest=read_json(newsroom/"simone_report_publish_latest.json")
        expected=read_json(newsroom/"simone_expected_events_latest.json")
        reconciliation=expected.setdefault("calendar_reconciliation",{})
        try:
            marker=read_json(newsroom/"event_calendar_activation.json")
        except FileNotFoundError:
            marker={}
        if marker.get("first_event_date"):
            reconciliation["activation_date"]=marker["first_event_date"]
        active=bool(reconciliation.get("activation_date"))
        issues.update(report_issues(pending,history,latest,t,assurance_active=active))
        publications=read_json(newsroom/"report_publication_registry.json") if active else {}
        calendar=read_json(newsroom/"special_events_effective.json") if active else {}
        if active:
            report_coverage=coverage(expected,pending,history,publications,latest,calendar,t,
                infrastructure=bool(issues.keys() & {"stale_cycle","service","wordpress","feeds","timer"}))
            public_checks=verify_public_coverage(report_coverage,history,publications,public_report_post,old.get("report_public_checks"))
            report_coverage=apply_public_checks(report_coverage,public_checks,t)
            issues.update({PREFIX+key:alert_text(key,row)
                           for key,row in report_coverage.items() if row["alert"]})
        # A report dropping out of a bounded snapshot is not a resolution.
        source_events.update({key:row["event_key"] for key,row in report_coverage.items()
                              if key.startswith("source:") and row["alert"] and row.get("event_key")})
        closed=closed_report_keys(history,publications,expected,pending,calendar,source_events)
        closed.difference_update(key for key, check in public_checks.items() if check.get("status") != "verified")
        issues.update(retained_report_issues(previous,report_coverage,closed))
        for key,row in report_coverage.items():
            prior_issue=previous.get(PREFIX+key)
            check=public_checks.get(key)
            if (prior_issue and "report pubblico non verificato" in prior_issue
                    and row.get("status") != "evento escluso o cancellato"
                    and (not check or check.get("status") not in {"verified","public_identity_only"})):
                issues.setdefault(PREFIX+key,prior_issue)
    except Exception as e:
        issues["report_telemetry"]="Telemetria report non leggibile: "+type(e).__name__
        issues.update({key:value for key,value in previous.items() if key.startswith(PREFIX)})
    coverage_ledger=update_coverage_ledger(old.get("report_coverage_ledger"),report_coverage,t)
    weekly_coverage=weekly_coverage_summary(coverage_ledger,t)
    critical,first_seen=critical_issues(issues,old,t)
    new,recovered,repeat=notification_delta(critical,previous,stamp(old.get("last_sent")),t)
    print(json.dumps({"utc":t.isoformat(),"issues":issues,"critical":critical,"new":sorted(new),"recovered":sorted(recovered),
                      "wp_fail":wp_fail,"report_coverage":report_coverage,
                      "report_public_checks":public_checks,"weekly_coverage":weekly_coverage,
                      "report_alerts_new":sum(key.startswith(PREFIX) for key in new),
                      "report_alerts_resolved":sum(key.startswith(PREFIX) for key in recovered)},
                     ensure_ascii=False),flush=True)
    if args.preview:return
    source_events={key:event for key,event in source_events.items() if PREFIX+key in issues or PREFIX+key in previous}
    data={**old,"wp_fail":wp_fail,"checked_at":t.isoformat(),"observed":issues,
          "critical":critical,"first_seen":first_seen,"report_source_events":source_events,
          "report_public_checks":public_checks,"report_coverage":report_coverage,
          "report_coverage_ledger":coverage_ledger,"weekly_coverage":weekly_coverage,
          "notified":{key:value for key,value in previous.items() if key in critical}}
    if new or repeat:
        subject="OWTV - ALERT operativo"
        body="Controllo watchdog "+t.isoformat()+"\n\n"
        shown={key:value for key,value in critical.items() if key in new or not key.startswith(PREFIX)}
        if shown:body+="Condizioni attive:\n"+"\n".join(f"- {k}: {v}" for k,v in sorted(shown.items()))+"\n"
        if recovered:body+="\nCondizioni rientrate: "+", ".join(sorted(recovered))+"\n"
        body+="\nVerificare VPS, ledger Gemini e log newsroom. Nessuna chiamata AI eseguita dal watchdog."
        save(data) # preserve probe state even if SMTP fails; notified only on success
        send(subject,body)
        data.update(notified=critical,last_sent=t.isoformat(),
                    report_source_events={key:event for key,event in source_events.items() if PREFIX+key in issues})
    save(data)
if __name__=="__main__":main()
