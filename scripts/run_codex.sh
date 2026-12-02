#!/usr/bin/env bash
# run_codex.sh - Run Codex CLI with automatic fallback to Claude on quota errors.

set -euo pipefail

PYTHON_JSON_BIN="${PYTHON_BIN:-}"
if [[ -z "$PYTHON_JSON_BIN" ]]; then
    if command -v python3 >/dev/null 2>&1; then
        PYTHON_JSON_BIN="python3"
    elif command -v python >/dev/null 2>&1; then
        PYTHON_JSON_BIN="python"
    else
        echo "Error: python3 or python is required for JSON escaping" >&2
        exit 1
    fi
fi

json_escape() {
    "$PYTHON_JSON_BIN" -c 'import json,sys; print(json.dumps(sys.stdin.read()))'
}

# Snapshot dirty paths and their content identity. Porcelain status alone
# misses additional edits to already-dirty files. NUL records preserve names.
# Resolve --show-toplevel so --repo <subdir> joins porcelain paths accurately.
git_status_snapshot() {
    "$PYTHON_JSON_BIN" -c '
import hashlib, json, os, subprocess, sys
root = sys.argv[1]
snapshot = {}
try:
    top = subprocess.run(["git", "-C", root, "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=True)
    toplevel = top.stdout.rstrip("\r\n") or root
    result = subprocess.run(["git", "-C", root, "status", "--porcelain=v1", "-z", "--untracked-files=all"], capture_output=True, check=True)
    records = iter(result.stdout.split(b"\0"))
    for record in records:
        if not record:
            continue
        status, relative = record[:2].decode("ascii"), os.fsdecode(record[3:])
        if "R" in status or "C" in status:
            original = os.fsdecode(next(records, b""))
            if "R" in status and original:
                snapshot[original] = [status, "renamed-source"]
        full = os.path.join(toplevel, relative)
        try:
            if os.path.islink(full):
                identity = "link:" + os.readlink(full)
            elif os.path.isfile(full):
                digest = hashlib.sha256()
                with open(full, "rb") as source:
                    for chunk in iter(lambda: source.read(1024 * 1024), b""):
                        digest.update(chunk)
                identity = "sha256:" + digest.hexdigest()
            else:
                identity = "directory" if os.path.isdir(full) else "missing"
        except OSError:
            identity = "unreadable"
        snapshot[relative] = [status, identity]
except (OSError, subprocess.CalledProcessError):
    pass
print(json.dumps(snapshot))
' "$1"
}

# Compare both directions: content edits, deletions, and restoring a dirty
# path to clean are changes even if Git status stays identical or disappears.
compute_files_changed_json() {
    printf "%s\n%s\n" "$1" "$2" | "$PYTHON_JSON_BIN" -c '
import json, sys
before = json.loads(sys.stdin.readline())
after = json.loads(sys.stdin.readline())
print(json.dumps(sorted(path for path in before.keys() | after.keys() if before.get(path) != after.get(path))))
' 2>/dev/null || printf '[]'
}

write_result_json() {
    local status="$1"
    local model="$2"
    local summary="$3"
    local files_changed_json="${4:-[]}"
    local scope_check_json="${5:-}"
    local timestamp
    timestamp="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

    printf '%s\0%s\0%s\0%s\0%s\0%s\0%s\0%s\0%s\0%s\0' \
        "$status" "$model" "$EFFORT_LABEL" "$SERVICE_TIER_LABEL" \
        "$LOG_PATH" "$OUTPUT_FILE" "$summary" "$files_changed_json" \
        "$scope_check_json" "$timestamp" | "$PYTHON_JSON_BIN" -c '
import json, sys
parts = sys.stdin.buffer.read().split(b"\0")
vals = [p.decode("utf-8", errors="replace") for p in parts[:10]]
status, model, effort, tier, log_file, output_file, summary, files_json, scope_json, ts = vals
files_out = files_json or "[]"
lines = [
    "{",
    "  \"status\": " + json.dumps(status) + ",",
    "  \"delegate\": \"codex\",",
    "  \"model\": " + json.dumps(model) + ",",
    "  \"reasoning_effort\": " + json.dumps(effort) + ",",
    "  \"service_tier\": " + json.dumps(tier) + ",",
    "  \"log_file\": " + json.dumps(log_file) + ",",
    "  \"output_file\": " + json.dumps(output_file) + ",",
    "  \"summary\": " + json.dumps(summary) + ",",
    "  \"risks\": [],",
    "  \"files_changed\": " + files_out + ",",
    "  \"tests_run\": [],",
]
if scope_json:
    lines.append("  \"scope_check\": " + scope_json + ",")
lines.append("  \"timestamp_utc\": " + json.dumps(ts))
lines.append("}")
print("\n".join(lines))
' > "$RESULT_PATH"
}

PROMPT=""
# Default --repo to the caller's working directory for portable installs.
REPO="${PWD}"
# Empty = no -m flag, so codex uses its own configured default model.
MODEL=""
# Empty = no -c override, so codex uses its configured model_reasoning_effort.
EFFORT=""
# Empty = no -c override, so codex uses its configured service_tier.
SERVICE_TIER=""
SANDBOX="workspace-write"
OUTPUT_FILE=""
LOG_FILE=""
BRIEF_FILE=""
STDIN_PROMPT=0
TIMEOUT="0"
STRICT_EXIT=0
SCOPE_CHECK=0
ALLOWED=()
EXPECTED=()

while [[ $# -gt 0 ]]; do
    case "$1" in
        --prompt)       [[ $# -lt 2 ]] && { echo "Error: --prompt requires a value" >&2; exit 2; };       PROMPT="$2";       shift 2 ;;
        --repo)         [[ $# -lt 2 ]] && { echo "Error: --repo requires a value" >&2; exit 2; };         REPO="$2";         shift 2 ;;
        --model)        [[ $# -lt 2 ]] && { echo "Error: --model requires a value" >&2; exit 2; };        MODEL="$2";        shift 2 ;;
        --effort)       [[ $# -lt 2 ]] && { echo "Error: --effort requires a value" >&2; exit 2; };       EFFORT="$2";       shift 2 ;;
        --service-tier) [[ $# -lt 2 ]] && { echo "Error: --service-tier requires a value" >&2; exit 2; }; SERVICE_TIER="$2"; shift 2 ;;
        --sandbox)      [[ $# -lt 2 ]] && { echo "Error: --sandbox requires a value" >&2; exit 2; };      SANDBOX="$2";      shift 2 ;;
        --output-file)  [[ $# -lt 2 ]] && { echo "Error: --output-file requires a value" >&2; exit 2; };  OUTPUT_FILE="$2";  shift 2 ;;
        --log-file)     [[ $# -lt 2 ]] && { echo "Error: --log-file requires a value" >&2; exit 2; };     LOG_FILE="$2";     shift 2 ;;
        --brief-file)   [[ $# -lt 2 ]] && { echo "Error: --brief-file requires a value" >&2; exit 2; };   BRIEF_FILE="$2";   shift 2 ;;
        --synchronous)  shift ;;
        --stdin-prompt) STDIN_PROMPT=1; shift ;;
        --timeout)      [[ $# -lt 2 ]] && { echo "Error: --timeout requires a value" >&2; exit 2; };      TIMEOUT="$2";      shift 2 ;;
        --strict-exit)  STRICT_EXIT=1;  shift ;;
        --scope-check)  SCOPE_CHECK=1;  shift ;;
        --allowed)
            shift
            while [[ $# -gt 0 && "$1" != --* ]]; do
                [[ -n "$1" ]] && ALLOWED+=("$1")
                shift
            done
            ;;
        --expected)
            shift
            while [[ $# -gt 0 && "$1" != --* ]]; do
                [[ -n "$1" ]] && EXPECTED+=("$1")
                shift
            done
            ;;
        *) echo "Unknown argument: $1" >&2; exit 1 ;;
    esac
done

case "$SANDBOX" in
    read-only|workspace-write) ;;
    *) echo "Error: --sandbox must be read-only or workspace-write" >&2; exit 2 ;;
esac

if ! [[ "$TIMEOUT" =~ ^[0-9]+$ ]]; then
    echo "Error: --timeout must be a non-negative integer (seconds); got '$TIMEOUT'" >&2
    exit 2
fi
TIMEOUT="$((10#$TIMEOUT))"

# --effort wins over CODEX_DELEGATE_EFFORT, which lets delegation default to a
# cheaper effort without touching the interactive ~/.codex/config.toml.
# "default" (or neither set) passes no override. Supported levels vary by
# model and CLI (Codex answers an unsupported one with HTTP 400, reported as
# status "error"), so only the shape is checked here: one lowercase word.
EFFORT="${EFFORT:-${CODEX_DELEGATE_EFFORT:-}}"
# Reject newlines before $(...) strips trailing ones (PowerShell parity).
case "$EFFORT" in
    *$'\n'*) echo "Error: --effort (or CODEX_DELEGATE_EFFORT) must be one word such as low, medium, high or xhigh, or default" >&2; exit 2 ;;
esac
EFFORT="$(printf '%s' "$EFFORT" | tr '[:upper:]' '[:lower:]')"
case "$EFFORT" in
    ""|default) EFFORT="" ;;
    *[!abcdefghijklmnopqrstuvwxyz]*)
        echo "Error: --effort (or CODEX_DELEGATE_EFFORT) must be one word such as low, medium, high or xhigh, or default; got '$EFFORT'" >&2
        exit 2 ;;
esac
EFFORT_LABEL="${EFFORT:-default}"

# --service-tier wins over CODEX_DELEGATE_SERVICE_TIER; "default" (or neither
# set) passes no override. Only the shape is checked here: one lowercase word.
SERVICE_TIER="${SERVICE_TIER:-${CODEX_DELEGATE_SERVICE_TIER:-}}"
case "$SERVICE_TIER" in
    *$'\n'*) echo "Error: --service-tier (or CODEX_DELEGATE_SERVICE_TIER) must be one word such as fast or flex, or default" >&2; exit 2 ;;
esac
SERVICE_TIER="$(printf '%s' "$SERVICE_TIER" | tr '[:upper:]' '[:lower:]')"
case "$SERVICE_TIER" in
    ""|default) SERVICE_TIER="" ;;
    *[!abcdefghijklmnopqrstuvwxyz]*)
        echo "Error: --service-tier (or CODEX_DELEGATE_SERVICE_TIER) must be one word such as fast or flex, or default; got '$SERVICE_TIER'" >&2
        exit 2 ;;
esac
SERVICE_TIER_LABEL="${SERVICE_TIER:-default}"

# Brief discipline: refuse inline prompts > 500 chars unless a brief is on disk.
# Auditability gap fix (research-hub v0.89.1 post-release audit, 2026-05-15):
# inline --prompt with no on-disk brief leaves orphan results and breaks
# post-hoc traceability. Escape hatch: CODEX_DELEGATE_ALLOW_INLINE=1.
if [[ "${CODEX_DELEGATE_ALLOW_INLINE:-0}" != "1" ]]; then
    if [[ -n "$BRIEF_FILE" ]]; then
        if [[ ! -f "$BRIEF_FILE" ]]; then
            if [[ -f "$REPO/$BRIEF_FILE" ]]; then
                BRIEF_FILE="$REPO/$BRIEF_FILE"
            else
                echo "codex-delegate: --brief-file '$BRIEF_FILE' does not exist on disk." >&2
                echo "Write the brief first; the wrapper requires it on disk for audit traceability." >&2
                exit 2
            fi
        fi
        # Codex -C changes its working root, not the wrapper's cwd. Resolve
        # the already-validated brief before deriving prompt and log paths;
        # otherwise a caller-relative brief can disappear (or hit a decoy)
        # after Codex changes directory. Preserve caller-first/repo fallback.
        BRIEF_FILE="$(cd -- "$(dirname -- "$BRIEF_FILE")" && pwd)/$(basename -- "$BRIEF_FILE")"
        if [[ -z "$LOG_FILE" ]]; then
            _brief_dir=$(dirname "$BRIEF_FILE")
            _brief_stem=$(basename "$BRIEF_FILE" .md)
            LOG_FILE="$_brief_dir/$_brief_stem.txt"
        fi
        case "$(uname -s 2>/dev/null || true)" in
            MINGW*|MSYS*|CYGWIN*)
                if command -v cygpath >/dev/null 2>&1; then
                    BRIEF_FILE="$(cygpath -m "$BRIEF_FILE")"
                fi
                ;;
        esac
        if [[ -z "$PROMPT" ]]; then
            PROMPT="Read $BRIEF_FILE and execute all instructions inside."
        fi
    elif [[ -n "$PROMPT" && ${#PROMPT} -gt 500 ]]; then
        _referenced_brief=$(printf '%s' "$PROMPT" | grep -oE '[^[:space:]]*codex_task_[^[:space:]]+\.md' | head -1 || true)
        if [[ -z "$_referenced_brief" ]]; then
            echo "codex-delegate: brief must be on disk for audit traceability." >&2
            echo "  Inline prompt is ${#PROMPT} chars (> 500) and no --brief-file passed." >&2
            echo "  Write .ai/codex_task_<slug>.md first, then either:" >&2
            echo "    bash run_codex.sh --brief-file .ai/codex_task_<slug>.md ..." >&2
            echo "  or" >&2
            echo "    bash run_codex.sh --prompt \"Read .ai/codex_task_<slug>.md and execute\" ..." >&2
            echo "  Escape hatch (one-off shell debugging): CODEX_DELEGATE_ALLOW_INLINE=1" >&2
            exit 2
        fi
        _check_path="$_referenced_brief"
        if [[ ! -f "$_check_path" && -f "$REPO/$_check_path" ]]; then
            _check_path="$REPO/$_check_path"
        fi
        if [[ ! -f "$_check_path" ]]; then
            echo "codex-delegate: prompt references '$_referenced_brief' but it does not exist on disk." >&2
            echo "Write the brief first; the wrapper requires it on disk for audit traceability." >&2
            echo "Escape hatch (one-off shell debugging): CODEX_DELEGATE_ALLOW_INLINE=1" >&2
            exit 2
        fi
    fi
fi

if [[ -z "$PROMPT" ]]; then
    echo "Error: --prompt is required (or pass --brief-file)" >&2
    exit 1
fi

RH_CMD=()
SCOPE_SNAP_DIR=""
SCOPE_SNAP_FILE=""
SCOPE_SNAP_FILE_CLI=""
SNAP_REPO_CLI=""
BASELINE_COMMIT=""
SCOPE_CHECK_JSON=""
PROMPT_FILE=""

cleanup_tmp() {
    if [[ -n "${PROMPT_FILE:-}" && -f "$PROMPT_FILE" ]]; then
        rm -f "$PROMPT_FILE"
    fi
    if [[ -n "${SCOPE_SNAP_DIR:-}" && -d "$SCOPE_SNAP_DIR" ]]; then
        rm -rf "$SCOPE_SNAP_DIR"
    fi
}
trap cleanup_tmp EXIT

resolve_research_hub_cmd() {
    local custom="${RESEARCH_HUB_BIN:-}"
    if [[ -n "$custom" ]]; then
        if [[ -f "$custom" ]]; then
            if [[ "$custom" == *.py ]]; then
                RH_CMD=("$PYTHON_JSON_BIN" "$custom")
            elif [[ -x "$custom" ]]; then
                RH_CMD=("$custom")
            elif [[ "$custom" == *.sh ]]; then
                RH_CMD=("bash" "$custom")
            else
                return 1
            fi
            return 0
        elif command -v "$custom" >/dev/null 2>&1; then
            RH_CMD=("$custom")
            return 0
        elif [[ "$custom" == *" "* ]]; then
            read -r -a RH_CMD <<< "$custom"
            if [[ ${#RH_CMD[@]} -gt 0 ]] && command -v "${RH_CMD[0]}" >/dev/null 2>&1; then
                return 0
            fi
            RH_CMD=()
        fi
        return 1
    fi
    if command -v research-hub >/dev/null 2>&1; then
        RH_CMD=("research-hub")
        return 0
    fi
    if "$PYTHON_JSON_BIN" -c "import research_hub" >/dev/null 2>&1; then
        RH_CMD=("$PYTHON_JSON_BIN" "-m" "research_hub")
        return 0
    fi
    return 1
}

if [[ "$SCOPE_CHECK" -eq 1 ]]; then
    if [[ ${#ALLOWED[@]} -eq 0 ]]; then
        echo "Error: --scope-check requires at least one --allowed path" >&2
        exit 2
    fi
    if ! resolve_research_hub_cmd; then
        echo "Error: --scope-check requires research-hub CLI (or RESEARCH_HUB_BIN / python -m research_hub)" >&2
        exit 2
    fi
    _repo_abs="$(cd -- "$REPO" 2>/dev/null && pwd -P || printf '%s' "$REPO")"
    _tmp_base="${TMPDIR:-/tmp}"
    _tmp_abs="$(cd -- "$_tmp_base" 2>/dev/null && pwd -P || printf '%s' "$_tmp_base")"
    if [[ "$_tmp_abs/" == "$_repo_abs/"* || "$_tmp_abs" == "$_repo_abs" ]]; then
        _tmp_base="/tmp"
    fi
    SCOPE_SNAP_DIR="$(mktemp -d "${_tmp_base%/}/codex_scope_XXXXXX")"
    SCOPE_SNAP_FILE="$SCOPE_SNAP_DIR/before_snapshot.json"
    SNAP_REPO_CLI="$REPO"
    SCOPE_SNAP_FILE_CLI="$SCOPE_SNAP_FILE"
    case "$(uname -s 2>/dev/null || true)" in
        MINGW*|MSYS*|CYGWIN*)
            if command -v cygpath >/dev/null 2>&1; then
                SNAP_REPO_CLI="$(cygpath -m "$REPO")"
                SCOPE_SNAP_FILE_CLI="$(cygpath -m "$SCOPE_SNAP_FILE")"
            fi
            ;;
    esac
    _pre_snap_out=""
    _pre_snap_rc=0
    _pre_snap_out=$("${RH_CMD[@]}" context check-scope --vault "$SNAP_REPO_CLI" --write-snapshot "$SCOPE_SNAP_FILE_CLI" 2>&1) || _pre_snap_rc=$?
    if [[ "$_pre_snap_rc" -ne 0 || ! -f "$SCOPE_SNAP_FILE" ]]; then
        echo "Error: pre-run scope snapshot failed for '$REPO' (exit $_pre_snap_rc): $_pre_snap_out" >&2
        exit 2
    fi
    BASELINE_COMMIT="$(git -C "$REPO" rev-parse --verify HEAD 2>/dev/null || true)"
fi

AI_DIR="$REPO/.ai"
LOG_PATH="${LOG_FILE:-$AI_DIR/codex_output.txt}"
DONE_PATH="$LOG_PATH.done"
ERROR_PATH="$LOG_PATH.error"
FALLBACK_PATH="$LOG_PATH.fallback_claude"
RESULT_PATH="$LOG_PATH.result.json"

mkdir -p "$AI_DIR"
rm -f "$LOG_PATH" "$FALLBACK_PATH" "$DONE_PATH" "$ERROR_PATH" "$RESULT_PATH"

is_quota_error() {
    local output="$1"
    local exit_code="$2"

    [[ "$exit_code" -eq 429 ]] && return 0
    # A successful run is never a quota failure: without this gate, a
    # legitimate exit-0 transcript that merely mentions a quota-like
    # phrase (e.g. building a "purchase more credits" store page) would
    # be reclassified as fallback and its good diff discarded.
    [[ "$exit_code" -eq 0 ]] && return 1

    local patterns=(
        "quota exceeded"
        "rate limit"
        "rate_limit"
        "quota_exceeded"
        "insufficient_quota"
        "too many requests"
        "RateLimitError"
        "exceeded your current quota"
        # codex-cli 0.144.x wording (observed live 2026-07-21): keep these
        # SPECIFIC - a match turns a hard error into fallback, so a loose
        # pattern would mislabel real failures as quota and send the
        # operator waiting on a reset instead of debugging.
        "hit your usage limit"
        "purchase more credits"
    )
    for p in "${patterns[@]}"; do
        if echo "$output" | grep -qi "$p"; then
            return 0
        fi
    done
    # A bare number can be a line number, port, or task content. Require an
    # HTTP/status context rather than converting unrelated failures to exit 0.
    if printf '%s' "$output" | grep -Eqi '(^|[^[:alnum:]_])(HTTP([/][0-9.]+)?[[:space:]:=-]*429|status([[:space:]_-]*code)?[[:space:]:=-]*429)([^0-9]|$)'; then
        return 0
    fi
    return 1
}

PROMPT_FILE="$(mktemp "${TMPDIR:-/tmp}/codex_prompt_XXXXXX.txt")"
printf '%s' "$PROMPT" > "$PROMPT_FILE"

CODEX_ARGS=("exec" "--sandbox" "$SANDBOX" "-C" "$REPO")
[[ -n "$MODEL" ]] && CODEX_ARGS+=("-m" "$MODEL")
[[ -n "$EFFORT" ]] && CODEX_ARGS+=("-c" "model_reasoning_effort=$EFFORT")
[[ -n "$SERVICE_TIER" ]] && CODEX_ARGS+=("-c" "service_tier=\"$SERVICE_TIER\"")
[[ -n "$OUTPUT_FILE" ]] && CODEX_ARGS+=("-o" "$OUTPUT_FILE")
MODEL_LABEL="codex/${MODEL:-default}"
if [[ "$STDIN_PROMPT" -eq 1 ]]; then
    CODEX_ARGS+=("-")
else
    CODEX_ARGS+=("$(cat "$PROMPT_FILE")")
fi

CODEX_BIN="${CODEX_PATH:-codex}"
OUTPUT=""
EXIT_CODE=0
TIMED_OUT=0

# Snapshot the repo before the run so files_changed observes its path/content
# delta, including concurrent writers. Taken before the codex call; log / sentinel /
# result files are written after the after-snapshot, so they never leak in.
CHANGED_BEFORE="$(git_status_snapshot "$REPO")"

if [[ "$TIMEOUT" -gt 0 ]]; then
    _runner_out_file="$(mktemp "${TMPDIR:-/tmp}/codex_timeout_out_XXXXXX.txt")"
    _runner_meta_file="$(mktemp "${TMPDIR:-/tmp}/codex_timeout_meta_XXXXXX.txt")"
    _prompt_file_cli="$PROMPT_FILE"
    _out_file_cli="$_runner_out_file"
    _meta_file_cli="$_runner_meta_file"
    _bash_for_py="${BASH:-bash}"
    case "$(uname -s 2>/dev/null || true)" in
        MINGW*|MSYS*|CYGWIN*)
            if command -v cygpath >/dev/null 2>&1; then
                _prompt_file_cli="$(cygpath -m "$PROMPT_FILE")"
                _out_file_cli="$(cygpath -m "$_runner_out_file")"
                _meta_file_cli="$(cygpath -m "$_runner_meta_file")"
                _bash_for_py="$(cygpath -w "$(command -v bash)")"
            fi
            ;;
    esac
    "$PYTHON_JSON_BIN" - "$TIMEOUT" "$STDIN_PROMPT" "$_prompt_file_cli" "$_out_file_cli" "$_meta_file_cli" "$_bash_for_py" "$CODEX_BIN" "${CODEX_ARGS[@]}" <<'PYEOF' || true
import os, signal, subprocess, sys, threading

timeout_sec = int(sys.argv[1])
stdin_prompt = sys.argv[2] == "1"
prompt_file = sys.argv[3]
out_file = sys.argv[4]
meta_file = sys.argv[5]
bash_bin = sys.argv[6]
codex_bin = sys.argv[7]
codex_args = sys.argv[8:]

if os.name == "nt":
    cmd = [bash_bin, "-c", 'exec "$@"', "_", codex_bin, *codex_args]
    popen_kwargs = {}
else:
    cmd = [codex_bin, *codex_args]
    popen_kwargs = {"start_new_session": True}

stdin_handle = open(prompt_file, "rb") if stdin_prompt else subprocess.DEVNULL
try:
    proc = subprocess.Popen(
        cmd,
        stdin=stdin_handle,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        bufsize=0,
        **popen_kwargs,
    )
except OSError as exc:
    with open(out_file, "wb") as f:
        f.write((str(exc) + "\n").encode("utf-8", errors="replace"))
    with open(meta_file, "w", encoding="utf-8") as f:
        f.write("0:127\n")
    sys.exit(0)
finally:
    if stdin_prompt and hasattr(stdin_handle, "close"):
        stdin_handle.close()

chunks = []
fd = proc.stdout.fileno()
def _drain():
    while True:
        try:
            data = os.read(fd, 4096)
        except OSError:
            break
        if not data:
            break
        chunks.append(data)

reader = threading.Thread(target=_drain, daemon=True)
reader.start()

timed_out = False
try:
    rc = proc.wait(timeout=timeout_sec)
except subprocess.TimeoutExpired:
    timed_out = True
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
    else:
        if sys.platform in ("msys", "cygwin"):
            winpid_path = f"/proc/{proc.pid}/winpid"
            if os.path.exists(winpid_path):
                try:
                    winpid = open(winpid_path, "r", encoding="ascii").read().strip()
                    if winpid:
                        subprocess.run(["taskkill.exe", "/T", "/F", "/PID", winpid], capture_output=True)
                except OSError:
                    pass
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            proc.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            pass
        # Always SIGKILL the whole pgid even if the leader already exited on SIGTERM,
        # so SIGTERM-ignoring descendants in the process group cannot survive.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    try:
        proc.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        pass
    rc = 124

reader.join(timeout=2.0)
with open(out_file, "wb") as f:
    f.write(b"".join(chunks))
with open(meta_file, "w", encoding="utf-8") as f:
    f.write(f"{1 if timed_out else 0}:{rc}\n")
PYEOF
    OUTPUT="$(cat "$_runner_out_file")"
    _meta_line="$(cat "$_runner_meta_file" 2>/dev/null || printf '0:1')"
    rm -f "$_runner_out_file" "$_runner_meta_file"
    if [[ "${_meta_line%%:*}" == "1" ]]; then
        TIMED_OUT=1
        EXIT_CODE=124
    else
        EXIT_CODE="${_meta_line#*:}"
    fi
elif [[ "$STDIN_PROMPT" -eq 1 ]]; then
    OUTPUT=$("$CODEX_BIN" "${CODEX_ARGS[@]}" <"$PROMPT_FILE" 2>&1) || EXIT_CODE=$?
else
    # stdin must be closed: codex exec blocks forever reading an inherited open
    # stdin (upstream issue #20919; 25-min zero-byte hang on 2026-05-14).
    OUTPUT=$("$CODEX_BIN" "${CODEX_ARGS[@]}" </dev/null 2>&1) || EXIT_CODE=$?
fi

rm -f "$PROMPT_FILE"
PROMPT_FILE=""

CHANGED_AFTER="$(git_status_snapshot "$REPO")"
FILES_CHANGED_JSON="$(compute_files_changed_json "$CHANGED_BEFORE" "$CHANGED_AFTER")"

SCOPE_RC=0
SCOPE_OUTPUT=""
if [[ "$SCOPE_CHECK" -eq 1 ]]; then
    _scope_cmd=("${RH_CMD[@]}" "context" "check-scope" "--vault" "$SNAP_REPO_CLI" "--before-snapshot" "$SCOPE_SNAP_FILE_CLI")
    [[ -n "$BASELINE_COMMIT" ]] && _scope_cmd+=("--baseline-commit" "$BASELINE_COMMIT")
    _scope_cmd+=("--allowed" "${ALLOWED[@]}")
    if [[ ${#EXPECTED[@]} -gt 0 ]]; then
        _scope_cmd+=("--expected" "${EXPECTED[@]}")
    fi
    _scope_cmd+=("--no-compile")
    SCOPE_OUTPUT=$("${_scope_cmd[@]}" 2>&1) || SCOPE_RC=$?
    if [[ "$SCOPE_RC" -eq 0 ]]; then
        SCOPE_CHECK_JSON='{"passed":true,"exit_code":0}'
    else
        SCOPE_CHECK_JSON="{\"passed\":false,\"exit_code\":$SCOPE_RC}"
    fi
fi

if [[ "$TIMED_OUT" -eq 1 ]]; then
    echo "Codex timed out after ${TIMEOUT}s" >&2
    {
        echo "[CODEX ERROR at $(date -u +%Y-%m-%dT%H:%M:%SZ)]"
        echo "Timed out after ${TIMEOUT}s"
        [[ -n "$OUTPUT" ]] && echo "$OUTPUT"
    } > "$LOG_PATH"
    {
        echo "Timed out after ${TIMEOUT}s"
        [[ -n "$OUTPUT" ]] && echo "$OUTPUT"
    } > "$ERROR_PATH"
    write_result_json "error" "$MODEL_LABEL" "Codex timed out after ${TIMEOUT}s." "$FILES_CHANGED_JSON" "$SCOPE_CHECK_JSON"
    exit 124
fi

if is_quota_error "$OUTPUT" "$EXIT_CODE"; then
    echo "Codex quota/rate-limit exceeded; creating .fallback_claude sentinel for Claude to handle" >&2
    {
        echo "[CODEX QUOTA EXCEEDED at $(date -u +%Y-%m-%dT%H:%M:%SZ)]"
        echo "$OUTPUT"
    } > "$LOG_PATH"
    echo "ALL_QUOTA_EXCEEDED|$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$ERROR_PATH"
    echo "FALLBACK_TO_CLAUDE|$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$FALLBACK_PATH"
    echo "FALLBACK|$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$DONE_PATH"
    write_result_json "fallback" "$MODEL_LABEL" "Codex quota exceeded; Claude must take over." "$FILES_CHANGED_JSON" "$SCOPE_CHECK_JSON"
    if [[ "$STRICT_EXIT" -eq 1 ]]; then
        exit 4
    fi
    exit 0
fi

if [[ "$EXIT_CODE" -ne 0 ]]; then
    echo "Codex hard failure (exit $EXIT_CODE)" >&2
    {
        echo "[CODEX ERROR at $(date -u +%Y-%m-%dT%H:%M:%SZ)]"
        echo "$OUTPUT"
    } > "$LOG_PATH"
    echo "$OUTPUT" > "$ERROR_PATH"
    write_result_json "error" "$MODEL_LABEL" "Codex exited with a hard failure." "$FILES_CHANGED_JSON" "$SCOPE_CHECK_JSON"
    exit 1
fi

if [[ "$SCOPE_CHECK" -eq 1 && "$SCOPE_RC" -ne 0 ]]; then
    echo "Post-run scope check failed (exit $SCOPE_RC)" >&2
    {
        echo "[CODEX ERROR at $(date -u +%Y-%m-%dT%H:%M:%SZ)]"
        [[ -n "$OUTPUT" ]] && echo "$OUTPUT"
        echo "[SCOPE CHECK FAILED (exit $SCOPE_RC)]"
        [[ -n "$SCOPE_OUTPUT" ]] && echo "$SCOPE_OUTPUT"
    } > "$LOG_PATH"
    {
        echo "SCOPE_CHECK_FAILED|exit=$SCOPE_RC"
        [[ -n "$SCOPE_OUTPUT" ]] && echo "$SCOPE_OUTPUT"
    } > "$ERROR_PATH"
    rm -f "$DONE_PATH"
    write_result_json "error" "$MODEL_LABEL" "Codex completed, but post-run scope check failed (exit $SCOPE_RC)." "$FILES_CHANGED_JSON" "$SCOPE_CHECK_JSON"
    exit 3
fi

{
    echo "[MODEL_USED: $MODEL_LABEL]"
    echo "$OUTPUT"
} > "$LOG_PATH"
echo "DONE|$MODEL_LABEL|$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$DONE_PATH"
write_result_json "success" "$MODEL_LABEL" "Codex completed successfully. Claude must still review diff and run verification." "$FILES_CHANGED_JSON" "$SCOPE_CHECK_JSON"
