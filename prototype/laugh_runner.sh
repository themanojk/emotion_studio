#!/usr/bin/env bash
# Runner for scripts/build_laugh_dataset.py — sets up, starts in the background,
# reports progress, and stops the Hindi laughing-speech dataset build (YODAS2 hi000).
#
#   scripts/laugh_runner.sh preview [args...]  stream a few Hindi videos and build a listen page (no full download)
#   scripts/laugh_runner.sh scan [args...]     count laugh markers in subtitles of all shards (no audio download)
#   scripts/laugh_runner.sh folder PATH [args] find laughs + speakers in an audio file or folder (background)
#   scripts/laugh_runner.sh app                open Laugh Clip Studio in the browser (upload, mark, build, export)
#   scripts/laugh_runner.sh app-stop           stop Laugh Clip Studio
#   scripts/laugh_runner.sh setup              create .venv-laugh and install dependencies
#   scripts/laugh_runner.sh start [args...]    start in the background (runs setup first if needed)
#   scripts/laugh_runner.sh status             running or not, shards done, clips, size, last log lines
#   scripts/laugh_runner.sh review             open a page to listen and mark clips Keep / Reject
#   scripts/laugh_runner.sh review --apply F   keep only the clips marked Keep (F = exported decisions file)
#   scripts/laugh_runner.sh logs               follow the log
#   scripts/laugh_runner.sh stop               stop the run (resume later with start)
#
# With no args, start uses: --shards-file data/laugh-scan/top_shards.txt --num-shards 10 --delete-tars
# Any args you pass go straight to build_laugh_dataset.py, e.g.
#   scripts/laugh_runner.sh start --num-shards 2 -v
#
# Hugging Face token (optional, avoids rate limits): HF_TOKEN=hf_xxx in .env or
# workspace/.env (gitignored), an exported HF_TOKEN, or `hf auth login`.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
VENV="${LAUGH_VENV:-$ROOT/.venv-laugh}"
PY="$VENV/bin/python"
SCRIPT="${LAUGH_SCRIPT:-scripts/build_laugh_dataset.py}"
LAST_OUT_FILE="$ROOT/data/.laugh_last_out"
OUT="${LAUGH_OUT:-$( [ -f "$LAST_OUT_FILE" ] && cat "$LAST_OUT_FILE" || echo data/laugh-dataset )}"
RUN_DIR="$OUT/_runner"
LOG="$RUN_DIR/runner.log"
PID_FILE="$RUN_DIR/runner.pid"
DEFAULT_ARGS=(--shards-file data/laugh-scan/top_shards.txt --num-shards 10 --delete-tars)

say() { printf '[runner] %s\n' "$*"; }

is_running() {
  [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null
}

load_token() {
  local f t
  for f in .env workspace/.env; do
    [ -n "${HF_TOKEN:-}" ] && break
    [ -f "$f" ] || continue
    t="$(sed -nE 's/^[[:space:]]*(export[[:space:]]+)?HF_TOKEN[[:space:]]*=[[:space:]]*//p' "$f" | tail -1 | tr -d "\"' \r")"
    if [ -n "$t" ]; then export HF_TOKEN="$t"; say "Using HF_TOKEN from $f"; fi
  done
  if [ -z "${HF_TOKEN:-}" ] && [ ! -f "$HOME/.cache/huggingface/token" ]; then
    say "No Hugging Face token found - continuing without one (YODAS2 is public; downloads may be rate-limited)."
  fi
}

cmd_setup() {
  command -v python3 >/dev/null || { say "python3 not found — install Python 3.10+ first"; exit 1; }
  if [ ! -x "$PY" ]; then
    say "Creating virtualenv at $VENV"
    python3 -m venv "$VENV"
  fi
  say "Installing dependencies (first time takes a few minutes)"
  "$PY" -m pip install -q -U pip
  "$PY" -m pip install -q -r scripts/requirements-laugh.txt
  say "Setup done"
}

cmd_start() {
  if is_running; then
    say "Already running (pid $(cat "$PID_FILE")). Use: $0 status"
    exit 0
  fi
  [ -x "$PY" ] || cmd_setup
  load_token
  mkdir -p "$RUN_DIR"
  local args=("$@")
  [ ${#args[@]} -eq 0 ] && args=("${DEFAULT_ARGS[@]}")

  # Keep the Mac awake while the job runs (macOS only).
  local keep_awake=()
  command -v caffeinate >/dev/null && keep_awake=(caffeinate -i)

  {
    echo
    echo "================================================================"
    echo "[runner] started $(date) with: ${args[*]}"
  } >> "$LOG"
  printf '%s\n' "${args[*]}" > "$RUN_DIR/args.txt"
  mkdir -p "$(dirname "$LAST_OUT_FILE")" && printf '%s\n' "$OUT" > "$LAST_OUT_FILE"
  date > "$RUN_DIR/started_at.txt"
  rm -f "$RUN_DIR/finished.txt"

  nohup bash -c '
    finished_file="$1"; shift
    "$@"
    code=$?
    echo "[runner] exited with code $code at $(date)"
    echo "exit=$code $(date)" > "$finished_file"
    exit $code
  ' runner "$RUN_DIR/finished.txt" ${keep_awake[@]+"${keep_awake[@]}"} \
    "$PY" -u "$SCRIPT" --out "$OUT" "${args[@]}" >> "$LOG" 2>&1 &
  echo $! > "$PID_FILE"
  sleep 1
  if is_running; then
    say "Started (pid $(cat "$PID_FILE")). Log: $LOG"
    say "Check progress with: $0 status"
  elif grep -q '^exit=0' "$RUN_DIR/finished.txt" 2>/dev/null; then
    say "Finished already (nothing left to do?) — last log lines:"
    tail -n 8 "$LOG"
  else
    say "It stopped straight away — last log lines:"
    tail -n 20 "$LOG"
    exit 1
  fi
}

cmd_status() {
  if is_running; then
    say "RUNNING (pid $(cat "$PID_FILE"), started $(cat "$RUN_DIR/started_at.txt" 2>/dev/null))"
  elif [ -f "$RUN_DIR/finished.txt" ]; then
    say "FINISHED: $(cat "$RUN_DIR/finished.txt")"
  else
    say "NOT RUNNING"
  fi
  [ -f "$RUN_DIR/args.txt" ] && say "args: $(cat "$RUN_DIR/args.txt")"
  python3 - "$OUT" <<'PYEOF'
import json, os, sys
out = sys.argv[1]
done = 0
p = os.path.join(out, "progress.json")
if os.path.exists(p):
    prog = json.load(open(p))
    done = len(prog.get("done_shards", [])) or len(prog.get("files", {}))
laugh = neutral = laughs = 0
secs = 0.0
m = os.path.join(out, "metadata.jsonl")
if os.path.exists(m):
    for line in open(m, encoding="utf-8"):
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        secs += float(r.get("duration") or 0)
        if r.get("laugh_count"):
            laugh += 1
            laughs += int(r["laugh_count"])
        else:
            neutral += 1
print(f"[runner] shards/files done: {done} | laughing clips: {laugh} ({laughs} laughs) | "
      f"neutral clips: {neutral} | audio: {secs/3600:.2f} h")
PYEOF
  [ -d "$OUT" ] && say "dataset size: $(du -sh "$OUT" 2>/dev/null | cut -f1)"
  if [ -f "$LOG" ]; then
    echo "---- last log lines ----"
    tail -n 12 "$LOG"
  fi
}

cmd_review() {
  # review                 -> build data/laugh-dataset/review.html and open it
  # review --apply FILE    -> keep only the clips you marked Keep (writes metadata_reviewed.*)
  python3 scripts/laugh_review.py --out "$OUT" "$@"
  if [ "${1:-}" != "--apply" ] && [ -f "$OUT/review.html" ] && command -v open >/dev/null; then
    open "$OUT/review.html"
  fi
}

cmd_stop() {
  if ! is_running; then say "Not running"; return 0; fi
  local pid; pid="$(cat "$PID_FILE")"
  pkill -TERM -P "$pid" 2>/dev/null || true
  kill -TERM "$pid" 2>/dev/null || true
  sleep 2
  pkill -KILL -P "$pid" 2>/dev/null || true
  kill -KILL "$pid" 2>/dev/null || true
  echo "[runner] stopped by user at $(date)" >> "$LOG"
  say "Stopped. Run '$0 start' again to resume where it left off."
}

cmd_preview() {
  [ -x "$PY" ] || cmd_setup
  load_token
  "$PY" -u scripts/preview_yodas_hindi.py "$@"
  local page="data/laugh-preview/index.html"
  if [ -f "$page" ] && command -v open >/dev/null; then open "$page"; fi
}

cmd_scan() {
  [ -x "$PY" ] || cmd_setup
  load_token
  "$PY" -u scripts/scan_yodas_captions.py "$@"
}

cmd_folder() {
  local dir="${1:-}"
  if [ -z "$dir" ]; then
    say "Usage: $0 folder /path/to/audio [extra args]"
    exit 1
  fi
  dir="${dir/#\~/$HOME}"
  if [ -f "$dir" ]; then
    say "Using one file: $dir"
    shift
    SCRIPT="scripts/laugh_speakers.py"
    OUT="${LAUGH_OUT:-data/laugh-speakers}"
    RUN_DIR="$OUT/_runner"; LOG="$RUN_DIR/runner.log"; PID_FILE="$RUN_DIR/runner.pid"
    cmd_start --input "$dir" "$@"
    return
  fi
  if [ ! -d "$dir" ]; then
    say "Not found: $dir"
    say "Give the full path to an audio file or a folder, e.g. $0 folder \"$HOME/Downloads/my audio\"  (quote paths with spaces)"
    exit 1
  fi
  dir="$(cd "$dir" && pwd)"
  local n
  n="$(find "$dir" -type f \( -iname '*.wav' -o -iname '*.mp3' -o -iname '*.m4a' -o -iname '*.flac' -o -iname '*.ogg' -o -iname '*.opus' -o -iname '*.webm' -o -iname '*.mp4' -o -iname '*.aac' \) | wc -l | tr -d ' ')"
  say "Found $n audio file(s) in $dir"
  if [ "$n" = "0" ]; then exit 1; fi
  shift
  SCRIPT="scripts/laugh_speakers.py"
  OUT="${LAUGH_OUT:-data/laugh-speakers}"
  RUN_DIR="$OUT/_runner"; LOG="$RUN_DIR/runner.log"; PID_FILE="$RUN_DIR/runner.pid"
  cmd_start --input "$dir" "$@"
}

APP_DIR="$ROOT/data/laugh-app"
APP_PID="$APP_DIR/app.pid"
APP_LOG="$APP_DIR/app.log"

cmd_app() {
  [ -x "$PY" ] || cmd_setup
  "$PY" -c "import flask" 2>/dev/null || { say "Installing flask"; "$PY" -m pip install -q flask; }
  load_token
  local port="${LAUGH_APP_PORT:-8765}"
  local url="http://127.0.0.1:$port"
  mkdir -p "$APP_DIR"
  if [ -f "$APP_PID" ] && kill -0 "$(cat "$APP_PID")" 2>/dev/null; then
    say "Laugh Clip Studio is already running: $url"
  else
    local keep_awake=()
    command -v caffeinate >/dev/null && keep_awake=(caffeinate -i)
    nohup ${keep_awake[@]+"${keep_awake[@]}"} "$PY" -u scripts/laugh_app.py --port "$port" >> "$APP_LOG" 2>&1 &
    echo $! > "$APP_PID"
    local i=0
    until curl -s -o /dev/null "$url/api/jobs"; do
      i=$((i + 1))
      if [ $i -gt 60 ] || ! kill -0 "$(cat "$APP_PID")" 2>/dev/null; then
        say "It didn't start — last log lines:"; tail -n 20 "$APP_LOG"; exit 1
      fi
      sleep 0.5
    done
    say "Laugh Clip Studio is running: $url   (stop it with: $0 app-stop)"
  fi
  command -v open >/dev/null && open "$url"
}

cmd_app_stop() {
  if [ -f "$APP_PID" ] && kill -0 "$(cat "$APP_PID")" 2>/dev/null; then
    local pid; pid="$(cat "$APP_PID")"
    pkill -TERM -P "$pid" 2>/dev/null || true
    kill -TERM "$pid" 2>/dev/null || true
    rm -f "$APP_PID"
    say "Laugh Clip Studio stopped"
  else
    say "Laugh Clip Studio is not running"
  fi
}

case "${1:-}" in
  app)      cmd_app ;;
  app-stop) cmd_app_stop ;;
  folder)  shift; cmd_folder "$@" ;;
  scan)    shift; cmd_scan "$@" ;;
  preview) shift; cmd_preview "$@" ;;
  setup)  cmd_setup ;;
  start)  shift; cmd_start "$@" ;;
  status) cmd_status ;;
  review) shift; cmd_review "$@" ;;
  logs)   touch "$LOG" 2>/dev/null || true; tail -n 50 -f "$LOG" ;;
  stop)   cmd_stop ;;
  *)      sed -n '2,25p' "$0" | sed 's/^# \{0,1\}//'; exit 1 ;;
esac
