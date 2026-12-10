#!/usr/bin/env bash
# Emotion Clip Studio runner.
#
#   scripts/run.sh setup              create .venv and install everything (first time: a few minutes)
#   scripts/run.sh db-up              start Postgres in Docker and create / migrate the database
#   scripts/run.sh db-down            stop the Postgres container (data is kept in its volume)
#   scripts/run.sh sources add PATH   register recordings in the database (file or folder)
#   scripts/run.sh stats              clips and minutes per emotion and speaker
#   scripts/run.sh app                start the web app in the background and open it (http://127.0.0.1:8765)
#   scripts/run.sh app-stop           stop the web app
#   scripts/run.sh build PATH [args]  find laughs + speakers in a file or folder and cut clips (foreground)
#                                     e.g. scripts/run.sh build ~/audio/learn.mp3 --at 17:09,41:39 --num-speakers 1 -v
#   scripts/run.sh diagnose FILE      what the laughter detector hears, with a page to listen and mark
#   scripts/run.sh test               run the unit tests
#
# Optional: HF_TOKEN=hf_xxx in .env for pyannote speaker diarization (see .env.example).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
VENV="${EMOTION_CLIPS_VENV:-$ROOT/.venv}"
PY="$VENV/bin/python"
APP_DIR="$ROOT/data/app"
APP_PID="$APP_DIR/app.pid"
APP_LOG="$APP_DIR/app.log"

say() { printf '[emotion-clips] %s\n' "$*"; }

load_token() {
  [ -n "${HF_TOKEN:-}" ] && return
  [ -f .env ] || return 0
  local t
  t="$(sed -nE 's/^[[:space:]]*(export[[:space:]]+)?HF_TOKEN[[:space:]]*=[[:space:]]*//p' .env | tail -1 | tr -d "\"' \r")"
  if [ -n "$t" ]; then export HF_TOKEN="$t"; fi
}

keep_awake() { command -v caffeinate >/dev/null && echo "caffeinate -i" || true; }

cmd_setup() {
  command -v python3 >/dev/null || { say "python3 not found - install Python 3.10+ first"; exit 1; }
  command -v ffmpeg >/dev/null || say "Note: ffmpeg not found; MP3/M4A reading needs it (brew install ffmpeg)"
  if [ ! -x "$PY" ]; then
    say "Creating virtualenv at $VENV"
    python3 -m venv "$VENV"
  fi
  say "Installing dependencies (first time takes a few minutes)"
  "$PY" -m pip install -q -U pip
  "$PY" -m pip install -q -r requirements.txt -r requirements-dev.txt
  "$PY" -m pip install -q -e .
  say "Setup done. Models (PANNs, Vosk Hindi, ECAPA) download on first use."
}

need_venv() { [ -x "$PY" ] || cmd_setup; }

cmd_app() {
  need_venv
  load_token
  local port="${EMOTION_CLIPS_PORT:-8765}" url
  url="http://127.0.0.1:$port"
  mkdir -p "$APP_DIR"
  if [ -f "$APP_PID" ] && kill -0 "$(cat "$APP_PID")" 2>/dev/null; then
    say "Emotion Clip Studio is already running: $url"
  else
    # shellcheck disable=SC2046
    nohup $(keep_awake) "$PY" -u -m emotion_clips app --port "$port" >> "$APP_LOG" 2>&1 &
    echo $! > "$APP_PID"
    local i=0
    until curl -s -o /dev/null "$url/api/jobs"; do
      i=$((i + 1))
      if [ $i -gt 60 ] || ! kill -0 "$(cat "$APP_PID")" 2>/dev/null; then
        say "It didn't start - last log lines:"; tail -n 20 "$APP_LOG"; exit 1
      fi
      sleep 0.5
    done
    say "Emotion Clip Studio is running: $url   (stop it with: $0 app-stop)"
  fi
  command -v open >/dev/null && open "$url" || true
}

cmd_app_stop() {
  if [ -f "$APP_PID" ] && kill -0 "$(cat "$APP_PID")" 2>/dev/null; then
    local pid; pid="$(cat "$APP_PID")"
    pkill -TERM -P "$pid" 2>/dev/null || true
    kill -TERM "$pid" 2>/dev/null || true
    rm -f "$APP_PID"
    say "Emotion Clip Studio stopped"
  else
    say "Emotion Clip Studio is not running"
  fi
}

cmd_build() {
  local src="${1:-}"
  [ -n "$src" ] || { say "Usage: $0 build /path/to/audio [args]"; exit 1; }
  shift
  src="${src/#\~/$HOME}"
  [ -e "$src" ] || { say "Not found: $src (quote paths with spaces)"; exit 1; }
  need_venv
  load_token
  # shellcheck disable=SC2046
  $(keep_awake) "$PY" -u -m emotion_clips build --input "$src" "$@"
}

cmd_diagnose() {
  [ -n "${1:-}" ] || { say "Usage: $0 diagnose /path/to/file.mp3"; exit 1; }
  need_venv
  "$PY" -u -m emotion_clips diagnose "$@"
}

cmd_db_up() {
  command -v docker >/dev/null || { say "Docker not found - install Docker Desktop first"; exit 1; }
  say "Starting Postgres (docker compose)"
  docker compose up -d --wait db
  need_venv
  "$PY" -m emotion_clips db upgrade
}

cmd_db_down() { docker compose stop db; }

cmd_py() { need_venv; load_token; "$PY" -m emotion_clips "$@"; }

cmd_test() {
  need_venv
  "$PY" -m pytest -q "$@"
}

case "${1:-}" in
  setup)    cmd_setup ;;
  app)      cmd_app ;;
  app-stop) cmd_app_stop ;;
  build)    shift; cmd_build "$@" ;;
  diagnose) shift; cmd_diagnose "$@" ;;
  test)     shift; cmd_test "$@" ;;
  db-up)    cmd_db_up ;;
  db-down)  cmd_db_down ;;
  sources|stats|db) cmd_py "$@" ;;
  *)        sed -n '2,17p' "$0" | sed 's/^# \{0,1\}//'; exit 1 ;;
esac
