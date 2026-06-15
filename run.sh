#!/bin/sh
# hoopclips one-command launcher — bootstrap + dependency check + serve the web UI.
#
# Idempotent: the first run creates a .venv and editable-installs the package; every later
# run just re-checks deps and (re)starts the local web app. Runtime is stdlib-only — the
# editable install only provides the `hoopclips` console script. ffmpeg/ffprobe are the one
# hard external dependency; `hoopclips doctor` is the gate.
#
# Usage:
#   ./run.sh                         # serve workdir ./out on http://127.0.0.1:8765/, open a browser
#   ./run.sh game1                   # serve ./game1 instead of ./out
#   ./run.sh --port 9000             # any flags pass straight through to `hoopclips serve`
#   ./run.sh game1 --port 9000 --no-browser
#   ./run.sh --help                  # this help, then `hoopclips serve --help`
#
# It never pushes, uploads, or deploys anything: just a local venv + a localhost http.server.
set -eu

# Resolve the repo root (this script's directory) so it works from any cwd.
REPO_ROOT=$(cd "$(dirname "$0")" && pwd)
cd "$REPO_ROOT"

VENV_DIR="$REPO_ROOT/.venv"

log() { printf '==> %s\n' "$1"; }
die() { printf 'error: %s\n' "$1" >&2; exit 1; }

# --help: explain this wrapper, then defer to the underlying serve --help (if installed).
for arg in "$@"; do
    case "$arg" in
        -h|--help)
            sed -n '2,16p' "$0" | sed 's/^# \{0,1\}//'
            if [ -x "$VENV_DIR/bin/hoopclips" ]; then
                printf '\n--- hoopclips serve --help ---\n'
                "$VENV_DIR/bin/hoopclips" serve --help || true
            fi
            exit 0
            ;;
    esac
done

# 1. venv — create it once, then reuse. We invoke the venv's binaries by absolute path
#    rather than relying on `source activate`, so this stays POSIX-sh portable.
PYTHON_BIN="$VENV_DIR/bin/python"
PIP_BIN="$VENV_DIR/bin/pip"
HOOPCLIPS_BIN="$VENV_DIR/bin/hoopclips"

if [ ! -x "$PYTHON_BIN" ]; then
    command -v python3 >/dev/null 2>&1 || die "python3 not found on PATH — install Python 3.10+ first"
    log "creating virtualenv at .venv"
    python3 -m venv "$VENV_DIR" || die "could not create the .venv virtualenv"
fi

# 2. install — only when the console script is missing or not importable. The editable
#    install (-e .) gives us the `hoopclips` entrypoint; requirements.txt is test-only but
#    cheap to install and keeps `pytest` available for development.
if [ ! -x "$HOOPCLIPS_BIN" ] || ! "$PYTHON_BIN" -c "import hoopclips" >/dev/null 2>&1; then
    log "installing hoopclips (editable) into .venv"
    "$PIP_BIN" install --quiet --upgrade pip >/dev/null 2>&1 || true
    "$PIP_BIN" install --quiet -e . || die "pip install -e . failed"
    if [ -f "$REPO_ROOT/requirements.txt" ]; then
        "$PIP_BIN" install --quiet -r requirements.txt || die "pip install -r requirements.txt failed"
    fi
fi

# `make setup` (and CI bootstrap) sets HOOPCLIPS_SETUP_ONLY=1 to stop here, once the venv
# and editable install exist — no dependency gate, no server.
if [ "${HOOPCLIPS_SETUP_ONLY:-}" = "1" ]; then
    log "setup complete (.venv ready) — run ./run.sh to serve"
    exit 0
fi

# Separate the optional leading workdir (first non-flag arg) from flags passed to serve.
# Default workdir is `out`. Everything from the first flag onward goes straight to serve.
WORKDIR="out"
if [ "$#" -gt 0 ]; then
    case "$1" in
        -*) ;;                 # first arg is a flag → keep the default workdir
        *) WORKDIR="$1"; shift ;;
    esac
fi

# 3. dependency check — `hoopclips doctor` gates ffmpeg/ffprobe + free disk (and now also
#    reports the OPTIONAL Ollama VLM / GEMINI_API_KEY detectors, which never fail the gate).
#    A non-zero exit here means a hard dependency is missing; doctor already printed the
#    actionable line (e.g. `brew install ffmpeg`), so just stop.
log "checking your setup (hoopclips doctor)"
if ! "$HOOPCLIPS_BIN" doctor --workdir "$WORKDIR"; then
    die "dependency check failed — fix the FAIL line(s) above (e.g. 'brew install ffmpeg'), then re-run ./run.sh"
fi

# 4. launch the local web UI. Remaining args ($@) are flags like --port / --no-browser /
#    --host and pass through verbatim. Opens a browser by default.
log "starting the web UI for workdir '$WORKDIR' (Ctrl-C to stop)"
exec "$HOOPCLIPS_BIN" serve --workdir "$WORKDIR" "$@"
