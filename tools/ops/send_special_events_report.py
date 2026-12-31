#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import sys
import smtplib
import subprocess
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path

REPO_DIR = Path("/opt/owtv/wrestling-news-bot")
REPORT_DIR = Path("/opt/owtv/reports")
EMAIL_ENV = Path("/opt/owtv/report_email.env")
SCRIPT_PATH = Path(__file__).resolve()
CODE_ROOT = SCRIPT_PATH.parents[2] if SCRIPT_PATH.parent.name == "ops" else REPO_DIR
if str(CODE_ROOT) not in sys.path:
    sys.path.insert(0, str(CODE_ROOT))
from modules.report_assurance import calendar_report_lines


def coverage_summary():
    state = REPO_DIR / "state" / "newsroom"
    try:
        calendar = json.loads((state / "special_events_effective.json").read_text(encoding="utf-8"))
        snapshot = json.loads((state / "simone_expected_events_latest.json").read_text(encoding="utf-8"))
        lines = calendar_report_lines(calendar, snapshot)
        try:
            watchdog = json.loads((REPO_DIR.parent / "watchdog_state.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            watchdog = {}
        weekly = watchdog.get("weekly_coverage") or {}
        if weekly:
            lines += ["", "== Copertura eventi ECA (solo obblighi osservati) ==",
                      f"Periodo {weekly.get('window_start')} – {weekly.get('window_end_exclusive')} escluso",
                      f"Scaduti {weekly.get('due')} | Verificati {weekly.get('verified')} | "
                      f"Parziali/mancanti {weekly.get('missing_or_partial')} | "
                      f"Identità pubblica senza attestazione completezza {weekly.get('public_identity_only')} | "
                      f"Non verificati {weekly.get('unverified')} | Ritardi {weekly.get('late')}"]
        return lines
    except (OSError, ValueError):
        return ["Copertura newsroom temporaneamente non disponibile."]


def load_env(path: Path) -> dict[str, str]:
    env = {}
    if path.exists():
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    for k in ["SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASSWORD", "MAIL_FROM", "MAIL_TO"]:
        if os.environ.get(k):
            env[k] = os.environ[k]
    return env


def run_cmd(cmd: list[str]) -> str:
    p = subprocess.run(
        cmd,
        cwd=str(REPO_DIR),
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    out = p.stdout or ""
    if p.returncode != 0:
        raise RuntimeError("Command failed: " + " ".join(cmd) + "\n" + out)
    return out


def latest_report() -> Path:
    files = sorted(
        REPORT_DIR.glob("special_events_wikipedia_schedule_layer_*.md"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not files:
        raise FileNotFoundError("Nessun report calendario eventi trovato")
    return files[0]


def send_mail(subject: str, body: str) -> None:
    env = load_env(EMAIL_ENV)
    required = ["SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASSWORD", "MAIL_FROM", "MAIL_TO"]
    missing = [k for k in required if not env.get(k)]
    if missing:
        raise RuntimeError("Mancano variabili email: " + ", ".join(missing))

    msg = EmailMessage()
    msg["From"] = env["MAIL_FROM"]
    msg["To"] = env["MAIL_TO"]
    msg["Subject"] = subject
    msg.set_content(body)

    with smtplib.SMTP_SSL(env["SMTP_HOST"], int(env["SMTP_PORT"]), timeout=30) as smtp:
        smtp.login(env["SMTP_USER"], env["SMTP_PASSWORD"])
        smtp.send_message(msg)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Special event calendar diagnostic report")
    parser.add_argument("--collect-only", action="store_true", help="Run schedule and registry dry-run without sending email")
    args = parser.parse_args(argv)
    REPORT_DIR.mkdir(parents=True, exist_ok=True)

    schedule_out = run_cmd([
        "python3",
        "tools/special_events_wikipedia_schedule_layer.py",
        "--report-dir",
        str(REPORT_DIR),
    ])

    dry_run_out = run_cmd([
        "python3",
        "tools/special_events_registry_apply.py",
        "--report-dir",
        str(REPORT_DIR),
    ])

    report_path = latest_report()
    report_text = report_path.read_text(encoding="utf-8")

    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    subject = f"OpenWrestlingTV - calendario eventi speciali ({stamp})"

    body = "\n".join([
        "OpenWrestlingTV - Special Events Registry Report",
        f"Generated: {stamp}",
        f"Report file: {report_path}",
        "",
        "== Schedule layer output ==",
        schedule_out.strip(),
        "",
        "== Registry dry-run ==",
        dry_run_out.strip(),
        "",
        "== Wikipedia schedule report ==",
        report_text.strip(),
        "",
        *coverage_summary(),
        "",
        "Nota: questa mail NON modifica il registry e NON fa push su GitHub.",
    ])

    print(body)
    if args.collect_only:
        print("[SPECIAL EVENTS] Collected without email")
    else:
        send_mail(subject, body)
        print("[SPECIAL EVENTS MAIL] sent")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
