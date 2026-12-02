#!/bin/bash
#
# batch_galfit_fitting_in_expert_mode_parallel.sh — PARALLEL batch driver for
# EXPERT-GUIDED single-band GALFIT beam-search galaxy fitting
# (workflow_galfit_s1.md).
#
# WARNING: This is an experimental parallel fork. Use it to test stability
# before merging the feature into batch_galfit_fitting_in_expert_mode.sh.
#
# PURPOSE
#   For every galaxy directory under <dir> (each containing a GALFIT *.feedme
#   file) that ALSO has an entry in the expert components file, launch one
#   headless Claude agent that executes the expert-guided fitting workflow
#   (src/prompts/workflow_galfit_s1.md) through the galmcp MCP tool server.
#   The astronomer-provided component inventory T is injected into the prompt
#   as a HARD search-space constraint (the workflow registers it via
#   beam_set_constraint), then the run's deliverable (analysis_report_*.md)
#   is validated. Galaxies with an existing report are skipped, so the script
#   is restartable; interrupted runs resume their previous agent session.
#
# EXPERT COMPONENTS FILE (default: <dir>/expert_components.txt, override: -c)
#   One galaxy per line, fields separated by a single vertical bar '|'
#   (chosen over tab because vi may expand tabs to spaces):
#
#       # comments and blank lines are ignored
#       KILOGAS_350 | bulge(sersic,psf), disk(sersic), bar(sersic)
#       KILOGAS_351 | disk(sersic)
#
#   The components field is passed VERBATIM into the workflow prompt and uses
#   that prompt's grammar: component(candidate-model,...) separated by commas.
#   The whole entry must fit on ONE line (the field can never contain a
#   newline). Valid slot names: bulge, disk, bar, agn, nucleus, fourier, f1,
#   singlesersic. lens / edgedisk / companion / outerdisk are recognized but
#   outside this branch's solution space: the workflow records the conflict
#   and fits the legal subset. Unknown slot names (typos) abort the batch
#   BEFORE any fitting starts (full pre-flight validation, all errors at
#   once). Galaxies with a *.feedme but NO spec line are SKIPPED (reported in
#   the final summary); spec lines without a matching galaxy directory are
#   pre-flight errors.
#
# SESSION / TARGET CONSISTENCY
#   The session ledger (session_mapping.tsv in <dir>) stores the expert
#   components string actually used by each session (7th column; the arm
#   column is fixed to "s1"). On resume, if the components file entry for a
#   galaxy differs from the recorded one, the resume is REFUSED for that
#   galaxy (status t_changed_needs_force) — re-run with --force to start a
#   fresh session under the new target.
#
# REQUIREMENTS (expert machine)
#   bash 4+, python3, the `claude` CLI (authenticated), a GALFIT binary
#   reachable by the MCP server, and an MCP config JSON passed explicitly via
#   --mcp-config (REQUIRED — there is deliberately NO default and no
#   auto-resolution: the config contains machine-specific paths, binaries and
#   VLM endpoint credentials). Minimal example:
#
#     {
#       "mcpServers": {
#         "galmcp": {
#           "command": "python3",
#           "args": ["/abs/path/to/galaxy_morphology_mcp/src/mcp_server.py",
#                    "--transport", "stdio"],
#           "env": {
#             "GALFIT_BIN": "/usr/bin/galfit",
#             "OPENAI_API_KEY": "<your-key>",
#             "OPENAI_BASE_URL": "<your-vlm-endpoint>",
#             "OPENAI_MODEL": "<your-vlm-model>"
#           }
#         }
#       }
#     }
#
# OUTPUTS (per galaxy directory)
#   analysis_report_*.md                      final report (the deliverable)
#   <galaxy>_<session>_attempt<N>.log/.json   per-attempt agent log and result
#   <dir>/session_mapping.tsv                 galaxy x session resume ledger
#
# EXAMPLES
#   # all spec-listed galaxies under /data/expert_sample, 3 workers (default)
#   ./batch_galfit_fitting_in_expert_mode_parallel.sh -d /data/expert_sample \
#       --mcp-config /home/astronomer/galmcp.json
#   # re-run one galaxy from scratch (also the escape after editing its T)
#   ./batch_galfit_fitting_in_expert_mode_parallel.sh -d /data/expert_sample \
#       --mcp-config /home/astronomer/galmcp.json \
#       --target-galaxies KILOGAS_350 --force
#   # stability test with 4 workers
#   ./batch_galfit_fitting_in_expert_mode_parallel.sh -d /data/expert_sample \
#       --mcp-config /home/astronomer/galmcp.json -P 4
#

usage() {
    cat <<'USAGE'
Usage: batch_galfit_fitting_in_expert_mode_parallel.sh -d <galaxy-set-dir> --mcp-config <file> [options]

Options:
  -d, --dir <dir>             Galaxy-set directory (required)
  --mcp-config <file>         MCP config file (REQUIRED — no default; see the
                              minimal JSON example in the script header)
  -c, --components-file <f>   Expert components file
                              (default: <dir>/expert_components.txt)
  -g, --gpu <id>              CUDA_VISIBLE_DEVICES (default: 0; only relevant
                              when the MCP server's VLM runs on a local GPU)
  --model <model>             Claude model. No default: when omitted, the
                              flag is not passed and the claude CLI uses its
                              own configured default model
  --target-galaxies <a,b,c>   Process only the named subset (comma-separated; empty = all)
  --fallback-model <model>    Fallback model on overload (optional)
  --budget <USD>              Per-galaxy cost cap (optional)
  --timeout <sec>             Per-galaxy timeout (default: 10800 = 3h; SIGKILL 60s after)
  --retries <n>               Max rate-limit rests; each rests a fixed 18 min
                              (default: 10, i.e. give up after 3 h of rate limiting)
  --continue-on-limit         On exhausted rate-limit retries, record the failure and
                              move on instead of aborting the whole batch
  -P, --parallel <N>          Number of concurrent galaxy workers (default: 3;
                              test range 1-8, hard cap 16)
  --force                     Re-process completed galaxies (a NEW report is
                              required); also the escape hatch after editing a
                              galaxy's expert components (refused resumes)
  -h, --help                  Show this help

Expert components file format (one galaxy per line, '|' separator):
  KILOGAS_350 | bulge(sersic,psf), disk(sersic), bar(sersic)
  KILOGAS_351 | disk(sersic)
Valid slots: bulge, disk, bar, agn, nucleus, fourier, f1, singlesersic
(out-of-space but recognized: lens, edgedisk, companion, outerdisk — recorded
as a conflict by the workflow, the legal subset is fitted)
USAGE
}

# Recursively terminate a process and its descendants.
_terminate_tree() {
    local parent=$1
    local child
    for child in $(pgrep -P "$parent" 2>/dev/null); do
        _terminate_tree "$child"
        kill -TERM "$child" 2>/dev/null
    done
}

# On Ctrl+C / SIGTERM: kill all child processes and exit.
cleanup() {
    local exit_code=${1:-130}
    echo -e "\nInterrupt received, terminating all child processes..."
    local pids=$(jobs -p 2>/dev/null)
    if [ -n "$pids" ]; then
        for pid in $pids; do
            local cmd=$(ps -p $pid -o args= 2>/dev/null | cut -c1-80)
            echo "  Terminating PID $pid: $cmd"
        done
        # First try a friendly SIGTERM on the whole tree of each top-level worker.
        for pid in $pids; do
            _terminate_tree "$pid"
        done
        kill $pids 2>/dev/null
        sleep 1
        local alive=""
        for pid in $pids; do
            kill -0 $pid 2>/dev/null && alive="$alive $pid"
        done
        if [ -n "$alive" ]; then
            echo "  The following did not respond to SIGTERM, sending SIGKILL:$alive"
            kill -9 $alive 2>/dev/null
            sleep 0.5
        fi
        for pid in $pids; do
            if kill -0 $pid 2>/dev/null; then
                echo "  WARNING: PID $pid is still alive!"
            else
                echo "  Confirmed: PID $pid terminated"
            fi
        done
    else
        echo "  No child processes to terminate"
    fi
    echo "Batch run aborted."
    exit "$exit_code"
}
trap cleanup INT
trap 'cleanup 143' TERM

# ---------------- Defaults ----------------
search_dir=""
gpu=0
components_file=""
model=""
fallback_model=""
max_budget=""
mcp_config=""
timeout_sec=10800      # per-galaxy timeout (3 h)
max_retries=10         # max backs-off permitted (rate-limit or transient transport; exponential, capped at rl_wait)
rl_wait=1080           # backoff cap per rest (seconds; 18 min) -- sequence 60,120,240,...,1080
force=false
continue_on_limit=false
parallel=3             # number of concurrent galaxy workers
target_galaxies=()     # subset to process; empty = all galaxies in <dir>

# ---------------- Argument parsing ----------------
while [[ $# -gt 0 ]]; do
    case $1 in
        -d|--dir)
            search_dir="$2"; shift 2 ;;
        -g|--gpu)
            gpu="$2"; shift 2 ;;
        -c|--components-file)
            components_file="$2"; shift 2 ;;
        --mcp-config)
            mcp_config="$2"; shift 2 ;;
        --model)
            model="$2"; shift 2 ;;
        --target-galaxies|--target_galaxies)
            IFS=',' read -ra target_galaxies <<< "$2"; shift 2 ;;
        -P|--parallel)
            parallel="$2"; shift 2 ;;
        --fallback-model)
            fallback_model="$2"; shift 2 ;;
        --budget)
            max_budget="$2"; shift 2 ;;
        --timeout)
            timeout_sec="$2"; shift 2 ;;
        --retries)
            max_retries="$2"; shift 2 ;;
        --continue-on-limit)
            continue_on_limit=true; shift ;;
        --force)
            force=true; shift ;;
        -h|--help)
            usage; exit 0 ;;
        *)
            echo "Error: unknown option: $1"
            usage
            exit 1 ;;
    esac
done

# ---------------- Validation ----------------
if [ -z "$search_dir" ]; then
    echo "Error: -d/--dir is required"
    usage
    exit 1
fi

if [ ! -d "$search_dir" ]; then
    echo "Error: directory does not exist: $search_dir"
    exit 1
fi

# --mcp-config is REQUIRED: the config carries machine-specific paths,
# binaries and VLM credentials — auto-resolution would silently pick up a
# stale developer-machine config, so it is deliberately absent here.
if [ -z "$mcp_config" ]; then
    echo "Error: --mcp-config is required (there is no default on purpose)."
    echo "       It must point at an MCP config JSON for the galmcp server on"
    echo "       THIS machine; see the minimal example in this script's header."
    exit 1
fi
if [ ! -f "$mcp_config" ]; then
    echo "Error: --mcp-config file not found: $mcp_config"
    exit 1
fi

search_dir=${search_dir%/}
if [ -z "$components_file" ]; then
    components_file="${search_dir}/expert_components.txt"
fi
if [ ! -f "$components_file" ]; then
    echo "Error: expert components file not found: $components_file"
    echo "       (default location is <dir>/expert_components.txt; override with -c)"
    echo "       Expected format, one galaxy per line:"
    echo "         KILOGAS_350 | bulge(sersic,psf), disk(sersic), bar(sersic)"
    echo "       Galaxies with a *.feedme but no spec line are skipped."
    exit 1
fi

if ! [[ "$timeout_sec" =~ ^[1-9][0-9]*$ ]]; then
    echo "Error: --timeout must be a positive integer, got: $timeout_sec"
    exit 1
fi
if ! [[ "$max_retries" =~ ^[0-9]+$ ]]; then
    echo "Error: --retries must be a non-negative integer, got: $max_retries"
    exit 1
fi
if ! [[ "$parallel" =~ ^[0-9]+$ ]] || [ "$parallel" -lt 1 ] || [ "$parallel" -gt 16 ]; then
    echo "Error: --parallel must be an integer between 1 and 16, got: $parallel"
    exit 1
fi

export CUDA_VISIBLE_DEVICES="$gpu"

# Project root: walk up from the script directory until
# src/prompts/workflow_galfit_s1.md is found (the script may live in the
# repo root or in a subdirectory such as scripts/).
script_dir="$(cd "$(dirname "$0")" && pwd)"
project_root="$script_dir"
for _ in 1 2 3; do
    if [ -f "${project_root}/src/prompts/workflow_galfit_s1.md" ]; then
        break
    fi
    project_root="$(dirname "$project_root")"
done

prompt_template="${project_root}/src/prompts/workflow_galfit_s1.md"
if [ ! -f "$prompt_template" ]; then
    echo "Error: expert workflow prompt not found: $prompt_template"
    echo "       (this script must live inside the galaxy_morphology_mcp repository)"
    exit 1
fi

# ---------------- Expert components pre-flight ----------------
# Parse the whole spec file and cross-check it against the galaxy
# directories BEFORE launching anything: all problems are reported at once
# with line numbers; any error aborts the batch. stdout carries the valid
# entries as TSV (galaxy<TAB>components); diagnostics go to stderr.
spec_map=$(python3 - "$search_dir" "$components_file" <<'PY'
import os, re, sys

root, spec_file = sys.argv[1], sys.argv[2]
VALID = {"bulge", "disk", "bar", "agn", "nucleus", "fourier", "f1", "singlesersic"}
OUT_OF_SPACE = {"lens", "edgedisk", "companion", "outerdisk"}

errors, warnings, entries = [], [], {}

with open(spec_file) as f:
    for lineno, raw in enumerate(f, 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.count("|") != 1:
            errors.append(
                f"line {lineno}: expected exactly one '|' separator, "
                f"found {line.count('|')}: {line[:80]}")
            continue
        name, comp = (part.strip() for part in line.split("|"))
        if not name:
            errors.append(f"line {lineno}: empty galaxy name")
            continue
        if not comp:
            errors.append(f"line {lineno}: empty components field for '{name}'")
            continue
        if name in entries:
            errors.append(f"line {lineno}: duplicate entry for galaxy '{name}'")
            continue
        if comp.count("(") != comp.count(")"):
            errors.append(
                f"line {lineno} ({name}): unbalanced parentheses: {comp}")
            continue
        # Top-level split on commas that are NOT inside parentheses.
        tokens, depth, cur = [], 0, ""
        for ch in comp:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
            if ch == "," and depth == 0:
                tokens.append(cur)
                cur = ""
            else:
                cur += ch
        tokens.append(cur)
        line_bad = False
        for tok in tokens:
            tok = tok.strip()
            m = re.match(r"^([A-Za-z]+)\s*(?:\((.*)\))?$", tok)
            if not m:
                errors.append(
                    f"line {lineno} ({name}): cannot parse component token '{tok}' "
                    f"(expected 'name' or 'name(model,...)')")
                line_bad = True
                continue
            slot = m.group(1).lower()
            if slot in OUT_OF_SPACE:
                warnings.append(
                    f"line {lineno} ({name}): '{tok}' is outside this branch's "
                    f"solution space — the workflow will record the conflict "
                    f"and fit the legal subset")
            elif slot not in VALID:
                errors.append(
                    f"line {lineno} ({name}): unknown component '{tok}' — typo? "
                    f"(valid: {', '.join(sorted(VALID))}; recognized but "
                    f"out-of-space: {', '.join(sorted(OUT_OF_SPACE))})")
                line_bad = True
        if not line_bad:
            entries[name] = comp

# Cross-check against the galaxy directories (a galaxy dir = has a *.feedme).
feedme_dirs = set()
try:
    for d in sorted(os.listdir(root)):
        p = os.path.join(root, d)
        if os.path.isdir(p) and any(fn.endswith(".feedme") for fn in os.listdir(p)):
            feedme_dirs.add(d)
except OSError as e:
    errors.append(f"cannot list {root}: {e}")

for name in entries:
    if name not in feedme_dirs:
        errors.append(
            f"spec entry '{name}' has no matching galaxy directory under {root} "
            f"(or the directory contains no *.feedme)")
unlisted = sorted(feedme_dirs - set(entries))
for n in unlisted:
    warnings.append(f"galaxy '{n}' has no expert spec line -> will be SKIPPED")

for w in warnings:
    print(f"WARNING: {w}", file=sys.stderr)
for e in errors:
    print(f"ERROR: {e}", file=sys.stderr)
if unlisted:
    print(f"NOTE: {len(unlisted)} galaxies without a spec line will be skipped.",
          file=sys.stderr)
if errors:
    print(f"{len(errors)} error(s) in {spec_file}; fix them and re-run.",
          file=sys.stderr)
    sys.exit(1)
for name in sorted(entries):
    print(f"{name}\t{entries[name]}")
PY
) || exit 1

spec_galaxies=()
spec_components=()
if [ -n "$spec_map" ]; then
    while IFS=$'\t' read -r g c; do
        spec_galaxies+=("$g")
        spec_components+=("$c")
    done <<< "$spec_map"
fi

# Look up the expert components string for a galaxy directory name.
lookup_components() {
    local g="$1" i
    for i in "${!spec_galaxies[@]}"; do
        if [[ "${spec_galaxies[$i]}" == "$g" ]]; then
            printf '%s' "${spec_components[$i]}"
            return 0
        fi
    done
    return 1
}

echo "Expert-mode batch fitting configuration:"
echo "  Search dir: $search_dir"
echo "  Expert components file: $components_file (${#spec_galaxies[@]} galaxies listed)"
echo "  MCP config: $mcp_config (explicit, required)"
echo "  GPU: $gpu (CUDA_VISIBLE_DEVICES)"
if [ -n "$model" ]; then
    echo "  Model: $model"
else
    echo "  Model: claude CLI default (--model not passed)"
fi
[ -n "$fallback_model" ] && echo "  Fallback model: $fallback_model"
[ -n "$max_budget" ]     && echo "  Per-galaxy budget cap: \$${max_budget}"
echo "  Per-galaxy timeout: ${timeout_sec}s ($((timeout_sec/3600))h$(((timeout_sec%3600)/60))m), SIGKILL 60s after expiry"
echo "  Rate-limit handling: fixed $((${rl_wait}/60)) min rest per hit, up to ${max_retries} rests, same-session resume"
echo "  On exhausted rate-limit retries: $([ "$continue_on_limit" = true ] && echo 'skip galaxy and continue' || echo 'abort the batch')"
echo "  Parallel workers: $parallel"
echo "  Force re-run: $force"
echo ""

# Session ledger (TSV). Schema-compatible with batch_galfit_fitting.sh
# (its lookups only use columns 1-3); the arm column is fixed to "s1" and a
# 7th column stores the expert components string used by the session, so a
# resume under a CHANGED target can be detected and refused.
mapping_file="${search_dir}/session_mapping.tsv"
if [ ! -s "$mapping_file" ]; then
    echo -e "galaxy\tarm\tsession_id\tattempts\tstatus\tlog_file\texpert_components" > "$mapping_file"
fi

# Per-worker status files are written here and aggregated at the end.
results_dir="${search_dir}/.batch_results"
mkdir -p "$results_dir"
rm -f "$results_dir"/*.status

completed=0
skipped=0
skipped_nospec=0
skipped_nospec_summary=""
failed=0
failed_summary=""

# Keyword fallbacks for rate-limit / missing-session detection. The Chinese
# terms match the localized API error texts — do not remove them.
rate_limit_pattern='rate.limit|overloaded|too many requests|API Error: 529|socket connection was closed|closed unexpectedly|访问量过大|稍后再试|服务繁忙|请求过于频繁'
session_missing_pattern='(no|without|cannot|could.?not|unable to).{0,30}session|session.{0,40}(not.{0,15}found|does.?not.{0,15}exist|missing|invalid|unavailable)|no.*matching.*session|invalid.*session|无法.{0,8}(找到|恢复).{0,8}会话|会话.{0,8}(不.{0,6}存在|丢失|无效|未.{0,6}找到|无法恢复)|找不到.{0,8}会话'

# Parse the `claude -p --output-format json` result.
# Output: "subtype|status|session_id|snippet"  status ∈ {ok,error,parse_error}
# claude may return a JSON array ([init, assistant, result]); take the last
# element with type == result.
parse_json_result() {
    python3 - "$1" <<'PY'
import json, sys
def emit(subtype, status, sid, snippet=""):
    # Strip separators/newlines and truncate so the output stays one line.
    snippet = (snippet or "").replace("|", "/").replace("\t", " ").replace("\n", " ").strip()
    print(f"{subtype}|{status}|{sid or ''}|{snippet[:300]}")
try:
    with open(sys.argv[1]) as f:
        data = json.load(f)
except Exception:
    emit("parse_error", "error", "")
    sys.exit(0)
if isinstance(data, list):
    result_obj = None
    for item in data:
        if isinstance(item, dict) and item.get("type") == "result":
            result_obj = item
    if result_obj is None:
        result_obj = data[-1] if data and isinstance(data[-1], dict) else {}
    data = result_obj
if not isinstance(data, dict):
    emit("unknown", "error", "")
    sys.exit(0)
subtype  = data.get("subtype", "unknown") or "unknown"
is_error = data.get("is_error", True)
sid      = data.get("session_id", "") or ""
snippet  = data.get("result", "") or ""
status   = "error" if is_error else "ok"
emit(subtype, status, sid, snippet)
PY
}

# Per-galaxy lock file inside each galaxy directory.
galaxy_lock_name=".expert_worker.lock"

# Append one row to the session ledger under an exclusive lock.
append_ledger_row() {
    {
        flock -x 200
        printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$1" "$2" "$3" "$4" "$5" "$6" "$7" >&200
    } 200>>"$mapping_file"
}

# Write a single-line status file for the dispatcher to aggregate.
write_status() {
    local galaxy="$1" status="$2" reason="$3" log_file="$4" components="$5"
    local sf="$results_dir/${galaxy}.status"
    printf '%s|%s|%s|%s\n' "$status" "$reason" "$log_file" "$components" > "$sf"
}

# Read a worker's status file and update the global summary counters.
collect_result() {
    local galaxy="$1"
    local sf="$results_dir/${galaxy}.status"
    if [ ! -f "$sf" ]; then
        failed=$((failed + 1))
        failed_summary="${failed_summary}  - ${galaxy} [s1] worker_did_not_write_result\n"
        return
    fi
    local status reason log_file components
    IFS='|' read -r status reason log_file components < "$sf"
    case "$status" in
        ok)
            completed=$((completed + 1))
            ;;
        skipped_done)
            skipped=$((skipped + 1))
            ;;
        t_changed)
            failed=$((failed + 1))
            failed_summary="${failed_summary}  - ${galaxy} [s1] t_changed_needs_force (use --force)\n"
            ;;
        failed)
            failed=$((failed + 1))
            failed_summary="${failed_summary}  - ${galaxy} [s1] ${reason}\n"
            ;;
        *)
            failed=$((failed + 1))
            failed_summary="${failed_summary}  - ${galaxy} [s1] unknown_status:${status}\n"
            ;;
    esac
}

# Process one galaxy. Runs in a background subshell.
process_galaxy() {
    local dir_name="$1"
    local components="$2"

    local galaxy_name
    galaxy_name=$(basename "$dir_name")

    # Acquire per-galaxy lock so the report gate / resume decision is atomic.
    local lock_fd
    exec {lock_fd}>"$dir_name/$galaxy_lock_name"
    flock -x "$lock_fd"

    # Skip galaxies that already have an analysis report (unless --force).
    if [ "$force" = false ] && ls "$dir_name"/analysis_report_*.md 1>/dev/null 2>&1; then
        flock -u "$lock_fd"
        exec {lock_fd}>&-
        write_status "$galaxy_name" "skipped_done" "" "" "$components"
        return
    fi

    # Cross-restart resume: use the latest session recorded for this galaxy
    # under arm "s1". Refuse the resume when the expert components string
    # changed since that session was recorded.
    local existing_sid=""
    local existing_t=""
    if [ "$force" = false ]; then
        existing_sid=$({
            flock -x 200
            awk -F'\t' -v g="$galaxy_name" -v a="s1" '$1==g && $2==a {sid=$3} END{print sid}' "$mapping_file"
        } 200<"$mapping_file")
        if [ -n "$existing_sid" ]; then
            existing_t=$({
                flock -x 200
                awk -F'\t' -v g="$galaxy_name" -v a="s1" '$1==g && $2==a {t=$7} END{print t}' "$mapping_file"
            } 200<"$mapping_file")
            if [ "$existing_t" != "$components" ]; then
                flock -u "$lock_fd"
                exec {lock_fd}>&-
                echo "REFUSED: expert components for $galaxy_name changed since session $existing_sid was recorded:"
                echo "    ledger T: ${existing_t:-<none>}"
                echo "    spec   T: $components"
                echo "  Resuming an old session under a new target would mix contexts."
                echo "  Re-run with --force to fit this galaxy from scratch with the new T."
                append_ledger_row "$galaxy_name" "s1" "$existing_sid" "-" "t_changed_needs_force" "" "$components"
                write_status "$galaxy_name" "t_changed" "" "" "$components"
                return
            fi
        fi
    fi

    # Locate the input .feedme (prefer one without an _iter suffix).
    local feedme_file
    feedme_file=$(ls "$dir_name"/*.feedme 2>/dev/null | grep -v '_iter' | head -1)
    if [ -z "$feedme_file" ]; then
        feedme_file=$(ls "$dir_name"/*.feedme 2>/dev/null | head -1)
    fi
    local feedme_base
    feedme_base=$(basename "$feedme_file")

    # Build the fitting prompt from workflow_galfit_s1.md, filling BOTH
    # placeholders: {expert_components} (the spec line's components field,
    # VERBATIM — passed as a python argv, never f-string-interpolated, so
    # parentheses/commas survive intact) and {argument}.
    local prompt
    prompt=$(python3 - "$prompt_template" "$dir_name" "$feedme_base" "$components" <<'PY'
from pathlib import Path
import sys

template_path, galaxy_dir, feedme_base, expert_components = sys.argv[1:5]
template = Path(template_path).read_text()
argument = (
    f"Fully automatically analyze and fit the galaxy in directory {galaxy_dir}.\n"
    f"Enter {galaxy_dir} and locate the main configuration file ({feedme_base}).\n"
    f"Write all outputs (working_note.md and the final analysis_report_*.md) in English."
)
out = template.replace("{expert_components}", expert_components)
out = out.replace("{argument}", argument)
print(out)
PY
)

    local session_id is_resume
    if [[ -n "$existing_sid" ]]; then
        session_id="$existing_sid"
        is_resume=true
        echo "Found an s1 session with matching T, resuming with --resume: $session_id"
    else
        session_id=$(uuidgen 2>/dev/null || python3 -c "import uuid; print(uuid.uuid4())")
        if [ -z "$session_id" ]; then
            echo "Error: cannot generate a UUID (install uuidgen or python3)" >&2
            exit 1
        fi
        is_resume=false
    fi

    # Mark this galaxy as processing, then release the lock before the long run.
    echo "$session_id" > "$dir_name/.expert_processing"
    flock -u "$lock_fd"
    exec {lock_fd}>&-

    echo "================================================"
    echo "Starting expert-mode fit: $dir_name"
    echo "  Expert components (T): $components"
    echo "================================================"

    local attempt=0
    local rl_rests=0
    local galaxy_done=false
    local galaxy_failed_reason=""
    local last_log=""
    local runner_exit result_json parsed result_subtype result_status result_sid result_snippet
    local is_rate_limit start_ts log_file claude_args runner_pid tail_pid
    local new_report status_col

    while true; do
        attempt=$((attempt + 1))

        log_file="${dir_name}/${galaxy_name}_${session_id}_attempt${attempt}.log"
        result_json="${dir_name}/${galaxy_name}_${session_id}_attempt${attempt}.json"
        last_log="$log_file"

        echo "[Attempt $attempt] galaxy: $galaxy_name | arm: s1 | session: $session_id | rl-rests: $rl_rests/$max_retries | log: $log_file"

        # Pre-create the log files to avoid a tail race.
        : > "$log_file"
        : > "$result_json"

        # Start time of this attempt: the deliverable check only accepts
        # reports generated/updated after this moment.
        start_ts=$(date +%s)

        # Assemble the claude arguments (headless mode). --model is passed
        # ONLY when explicitly given (no developer-machine default).
        claude_args=(
            -p
            --output-format json
            --dangerously-skip-permissions
            --mcp-config "$mcp_config"
            --strict-mcp-config
            --verbose
        )
        [ -n "$model" ] && claude_args+=(--model "$model")
        # First attempt: --resume when resuming a previous session, otherwise
        # --session-id for a new one; all retries resume the same session.
        if [[ $attempt -eq 1 && "$is_resume" = false ]]; then
            claude_args+=(--session-id "$session_id")
        else
            claude_args+=(--resume "$session_id")
        fi
        [ -n "$fallback_model" ] && claude_args+=(--fallback-model "$fallback_model")
        [ -n "$max_budget" ]     && claude_args+=(--max-budget-usd "$max_budget")

        # timeout is the direct child; -k 60 guarantees a SIGKILL even if the
        # agent ignores SIGTERM. stdout = JSON result, stderr = verbose log.
        timeout -k 60 "$timeout_sec" claude "${claude_args[@]}" "$prompt" \
            > "$result_json" 2> "$log_file" &
        runner_pid=$!   # pid of timeout, not of claude itself
        tail -f "$log_file" 2>/dev/null &
        tail_pid=$!

        wait $runner_pid 2>/dev/null
        runner_exit=$?
        kill $tail_pid 2>/dev/null
        wait $tail_pid 2>/dev/null

        # User interrupt (SIGINT, exit code 130).
        if [ $runner_exit -eq 130 ]; then
            echo ""
            echo "User interrupt (Ctrl+C) detected, exiting the batch."
            exit 130
        fi

        # Timeout (timeout returns 124; -k guarantees the child is dead).
        if [ $runner_exit -eq 124 ]; then
            echo "Warning: galaxy $dir_name timed out (>${timeout_sec}s), not retrying."
            galaxy_failed_reason="timeout"
            break
        fi

        # Parse the JSON result. The result element may still carry
        # subtype="success" with is_error=true; the real reason is in the
        # result text, e.g. "API Error: 529 ...".
        parsed=$(parse_json_result "$result_json")
        result_subtype="${parsed%%|*}"
        local _rest
        _rest="${parsed#*|}"
        result_status="${_rest%%|*}"
        _rest="${_rest#*|}"
        result_sid="${_rest%%|*}"
        result_snippet="${_rest#*|}"
        # Prefer the session_id from the JSON (fallback: the pre-generated one).
        [ -n "$result_sid" ] && session_id="$result_sid"

        echo "  exit=$runner_exit | subtype=$result_subtype | status=$result_status"
        [ -n "$result_snippet" ] && echo "  result: $result_snippet"

        # Rate limiting / overload / transient transport. A genuine
        # rate-limit or connection drop always yields a non-OK result
        # (status != "ok" <=> is_error=true), so a clean success is never
        # rested no matter what words the transcript contains. The keyword
        # grep is therefore only consulted on non-OK results, and is clamped
        # to the error reason string rather than the whole 700KB JSON (whose
        # echoed prompt can contain ordinary words like "quota" / "rate_limit"
        # and cause false-positive rests on successful sources).
        is_rate_limit=false
        if [ "$result_status" != "ok" ] && { [[ "$result_subtype" == *"rate_limit"* ]] || [[ "$result_subtype" == *"overloaded"* ]] || \
           grep -qiE "$rate_limit_pattern" <<< "$result_snippet"; }; then
            is_rate_limit=true
        fi

        if [ "$is_rate_limit" = true ]; then
            # Give up only when the rest budget is already spent: at most
            # max_retries (10) rests of a fixed rl_wait (18 min) each, i.e.
            # 3 h of rate limiting before abandoning this galaxy.
            if [ $rl_rests -ge $max_retries ]; then
                echo "============================================================"
                echo "Galaxy $dir_name still rate-limited after $max_retries rests, giving up!"
                echo "Log: $log_file"
                echo "============================================================"
                galaxy_failed_reason="rate_limit_exhausted"
                if [ "$continue_on_limit" = true ]; then
                    echo "(--continue-on-limit is set: recording the failure and moving on)"
                    break
                fi
                append_ledger_row "$galaxy_name" "s1" "$session_id" "$attempt" "$galaxy_failed_reason" "$last_log" "$components"
                write_status "$galaxy_name" "failed" "$galaxy_failed_reason" "$last_log" "$components"
                kill -TERM $$ 2>/dev/null || true
                return
            fi
            rl_rests=$((rl_rests + 1))
            # Exponential backoff from 60s up to the rl_wait cap (18 min);
            # also covers transient connection drops (socket-close), which are
            # retried by resuming the same session.
            backoff=$(( 60 * (1 << (rl_rests - 1)) ))
            [ $backoff -gt $rl_wait ] && backoff=$rl_wait
            echo "Warning: rate limited (attempt $attempt). Resting ${backoff}s ($((backoff/60)) min) [rest $rl_rests/$max_retries], then resuming session $session_id ..."
            sleep "$backoff"
            continue
        fi

        # Fallback: if the first --resume fails because the stored session no
        # longer exists (claude --resume <bad-id> errors out immediately),
        # start a fresh session. Costs no retry budget and triggers once.
        if [[ $attempt -eq 1 && "$is_resume" = true && $runner_exit -ne 0 ]] && \
           { grep -qiE "$session_missing_pattern" "$log_file" 2>/dev/null || \
             grep -qiE "$session_missing_pattern" "$result_json" 2>/dev/null; }; then
            echo "Warning: session $session_id cannot be resumed (likely cleaned up), falling back to a new session."
            session_id=$(uuidgen 2>/dev/null || python3 -c "import uuid; print(uuid.uuid4())")
            is_resume=false
            attempt=0
            continue
        fi

        # Genuine non-rate-limit failure: no retry.
        if [ $runner_exit -ne 0 ] || [ "$result_status" != "ok" ]; then
            echo "Warning: claude exited abnormally (exit=$runner_exit, subtype=$result_subtype), not retrying."
            echo "Galaxy $dir_name may be incomplete; check the log: $log_file"
            galaxy_failed_reason="exit=${runner_exit},subtype=${result_subtype}"
            break
        fi

        # claude reports success — still verify the deliverable. Only reports
        # generated/updated after this attempt started count, so a --force
        # re-run cannot be satisfied by a stale report from an earlier run.
        new_report=$(find "$dir_name" -maxdepth 1 -name 'analysis_report_*.md' \
            -newermt "@${start_ts}" -print -quit 2>/dev/null)
        if [ -n "$new_report" ]; then
            galaxy_done=true
            echo "  Deliverable verified: $new_report"
        else
            echo "Warning: claude returned success but no new analysis_report_*.md was produced; treating as incomplete."
            echo "Galaxy $dir_name may be incomplete; check the log: $log_file"
            galaxy_failed_reason="missing_report"
        fi
        break
    done

    # Record the session mapping (arm fixed to "s1", T in the 7th column).
    status_col="${galaxy_failed_reason:-ok}"
    [ "$galaxy_done" = true ] && status_col="ok"
    append_ledger_row "$galaxy_name" "s1" "$session_id" "$attempt" "$status_col" "$last_log" "$components"

    if [ "$galaxy_done" = true ]; then
        echo "Galaxy $dir_name completed. Log: $last_log"
        write_status "$galaxy_name" "ok" "" "$last_log" "$components"
    else
        echo "Galaxy $dir_name incomplete (reason: ${galaxy_failed_reason:-unknown}). Log: $last_log"
        write_status "$galaxy_name" "failed" "${galaxy_failed_reason:-unknown}" "$last_log" "$components"
    fi
    rm -f "$dir_name/.expert_processing"
}

# Build the ordered worklist.
worklist=()
worklist_components=()
for d in "$search_dir"/*/; do
    [ -d "$d" ] || continue
    local_dir_name=${d%/}

    if ! ls "$local_dir_name"/*.feedme 1>/dev/null 2>&1; then
        continue
    fi

    local_galaxy_name=$(basename "$local_dir_name")

    # Optional subset filter (--target-galaxies), matched by exact name.
    if [[ ${#target_galaxies[@]} -gt 0 ]]; then
        found=false
        for t in "${target_galaxies[@]}"; do
            [[ "$t" == "$local_galaxy_name" ]] && { found=true; break; }
        done
        [[ "$found" = false ]] && continue
    fi

    # Expert-mode gate: no spec line -> skip (confirmed policy).
    local_components=$(lookup_components "$local_galaxy_name") || {
        echo "Skip $local_dir_name (no expert spec line in $components_file)"
        skipped_nospec=$((skipped_nospec + 1))
        skipped_nospec_summary="${skipped_nospec_summary}  - ${local_galaxy_name}\n"
        continue
    }

    worklist+=("$local_dir_name")
    worklist_components+=("$local_components")
done

echo "Worklist: ${#worklist[@]} galaxies, using $parallel parallel worker(s)"
echo ""

# Job-slot dispatcher: keep up to $parallel workers running.
declare -A worker_dirs=()
local_galaxy_name_dispatch=""
for i in "${!worklist[@]}"; do
    while [ ${#worker_dirs[@]} -ge "$parallel" ]; do
        finished_pid=""
        wait -n -p finished_pid 2>/dev/null || true
        if [ -n "$finished_pid" ] && [ -n "${worker_dirs[$finished_pid]}" ]; then
            collect_result "${worker_dirs[$finished_pid]}"
            unset 'worker_dirs[$finished_pid]'
        fi
    done
    local_dir_name="${worklist[$i]}"
    local_components="${worklist_components[$i]}"
    local_galaxy_name_dispatch=$(basename "$local_dir_name")
    process_galaxy "$local_dir_name" "$local_components" &
    worker_dirs[$!]="$local_galaxy_name_dispatch"
done

for pid in "${!worker_dirs[@]}"; do
    wait "$pid" 2>/dev/null || true
    if [ -n "${worker_dirs[$pid]}" ]; then
        collect_result "${worker_dirs[$pid]}"
        unset 'worker_dirs[$pid]'
    fi
done

echo ""
echo "============================================================"
echo "Expert-mode galaxy batch fitting finished."
echo "  Completed: $completed | Failed: $failed | Skipped (done): $skipped | Skipped (no spec): $skipped_nospec"
[ -n "$skipped_nospec_summary" ] && { echo "  Skipped, no expert spec:"; echo -e "$skipped_nospec_summary"; }
[ -n "$failed_summary" ] && { echo "  Failures:"; echo -e "$failed_summary"; }
echo "  Session ledger: $mapping_file"
echo "============================================================"
