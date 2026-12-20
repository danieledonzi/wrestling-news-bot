#!/usr/bin/env bash
# Run with the OWTV production lock already held by the release process.
set -euo pipefail

repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
ops_dir=$1
backup_dir=$2
activation=$3
state_dir="$repo/state/newsroom"
marker="$state_dir/event_calendar_activation.json"
mkdir -p "$backup_dir"
if [[ -e "$backup_dir/install.started" ]]; then
    echo "Use a fresh backup directory" >&2
    exit 1
fi
printf '%s\n' "$activation" | python3 -c 'import datetime, sys; datetime.date.fromisoformat(sys.stdin.read().strip())'
tools=(owtv_watchdog.py send_special_events_report.py)
for name in "${tools[@]}"; do
    cp -p -- "$ops_dir/$name" "$backup_dir/$name"
    python3 -c 'import ast, pathlib, sys; ast.parse(pathlib.Path(sys.argv[1]).read_text())' "$repo/tools/ops/$name"
done
if [[ -e "$marker" ]]; then
    cp -p -- "$marker" "$backup_dir/event_calendar_activation.json"
fi
touch "$backup_dir/install.started"
for name in "${tools[@]}"; do
    stage=$(mktemp "$ops_dir/.$name.XXXXXX")
    install -m "$(stat -c '%a' "$ops_dir/$name")" "$repo/tools/ops/$name" "$stage"
    mv -fT -- "$stage" "$ops_dir/$name"
done
if [[ ! -e "$marker" ]]; then
    stage=$(mktemp "$state_dir/.report-assurance.XXXXXX")
    printf '{"first_event_date":"%s"}\n' "$activation" > "$stage"
    mv -fT -- "$stage" "$marker"
fi
touch "$backup_dir/install.completed"
