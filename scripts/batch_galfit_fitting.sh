#!/bin/bash
#
# batch_galfit_fitting.sh — batch driver for the single-band GALFIT beam-search
# galaxy-fitting experiments (2026-12-01 rewrite for the current engine).
#
# PURPOSE
#   For every galaxy directory under <dir> (each containing a GALFIT *.feedme
#   file), launch one headless Claude agent that executes the full fitting
#   workflow (src/prompts/workflow_galfit.md) through the galmcp MCP tool
#   server, then validate the run's deliverable (analysis_report_*.md).
#   Galaxies with an existing report are skipped, so the script is
#   restartable; interrupted runs resume their previous agent session.
#
# RUN CONFIGURATION (--generator / --n-max / --stagnation-max / --beam-width)
#   The selected values are (a) rendered into the workflow prompt's Run
#   configuration section ({candidate_generator} / {n_max} /
#   {stagnation_max} — the same placeholders the MCP prompt path renders)
#   and (b) injected as an explicit note instructing the agent to pass them
#   VERBATIM to beam_init. Engine defaults (2026-12-01): candidate_generator
#   = mcts (token-free scripted enumerator + PUCT), N_max = 15 (+1 reserved
#   F1 arbitration fit outside N_max), stagnation_max = 3 (early-stop; the
#   stagnation stop is DISABLED under mcts, so n_max alone bounds that run),
#   beam width W = 5. 0 = engine default (nothing injected for that value).
#
# REQUIREMENTS
#   bash 4+, python3, the `claude` CLI (authenticated), an MCP config JSON
#   (--mcp-config, or auto-resolved from the project root), and galaxy
#   directories each containing at least one *.feedme file plus its
#   image / mask / PSF inputs.
#
# OUTPUTS (per galaxy directory)
#   analysis_report_*.md                      final report (the deliverable)
#   <galaxy>_<session>_attempt<N>.log/.json   per-attempt agent log and result
#   <search_dir>/session_mapping.tsv          galaxy x config session/resume ledger
#
# EXAMPLES
#   # default configuration (mcts generator, engine-default budget)
#   ./batch_galfit_fitting.sh -d /data/sample
#   # explicit run configuration
#   ./batch_galfit_fitting.sh -d /data/sample --generator mcts --n-max 30
#   # the VLM surveyor baseline (paper configuration: vlm + n_max 7)
#   ./batch_galfit_fitting.sh -d /data/sample_vlm --generator vlm --n-max 7
#   # beam-width sensitivity (greedy baseline)
#   ./batch_galfit_fitting.sh -d /data/sample_w1 --beam-width 1
#

usage() {
    cat <<'USAGE'
Usage: batch_galfit_fitting.sh -d <galaxy-set-dir> [options]

Options:
  -d, --dir <dir>             Galaxy-set directory (required)
  -g, --gpu <id>              CUDA_VISIBLE_DEVICES (default: 0)
  --generator <name>          Candidate generator passed to beam_init:
                              mcts | vlm (default: mcts = engine default;
                              the value is ALWAYS rendered into the prompt's
                              Run configuration section, and injected as an
                              explicit beam_init note)
  --n-max <n>                 Fit budget N_max passed to beam_init
                              (0 = engine default 15; +1 reserved F1 fit
                              outside N_max either way)
  --stagnation-max <n>        Stagnation early-stop threshold passed to
                              beam_init (0 = engine default 3; ignored by
                              the engine under the mcts generator)
  --beam-width <w>            Beam width W passed to beam_init
                              (0 = engine default 5)
  --forbid-structures <list>  Run-level companion policy rendered into the
                              prompt's Run configuration section and
                              registered via beam_set_constraint after
                              beam_init:
                              "none" = fully open (no constraint);
                              comma-separated slot names
                              (disk|bulge|bar|agn|companion) = verbatim
                              FORBID list; empty (unset) = the non-expert
                              default: companions admitted under the
                              outer-only guard (blob centre outside the
                              disk/singlesersic 1*Re ellipse — HALF the
                              extent of the drawn 2*Re ellipses)
  --prompt-extra-file <file>  Append free-form extra instructions to the prompt (optional)
  --mcp-config <file>         MCP config file (default: auto-resolved:
                              .mcp.json > newest mcp-local-*.json in project
                              root; the resolved file is JSON-validated
                              before the first launch)
  --settings <file>           Claude CLI --settings JSON file (optional)
  --model <model>             Claude model (default: glm-5.1)
  --target-galaxies <a,b,c>   Process only the named subset (comma-separated; empty = all)
  --fallback-model <model>    Fallback model on overload (optional)
  --budget <USD>              Per-galaxy cost cap (optional)
  --timeout <sec>             Per-galaxy timeout (default: 10800 = 3h; SIGKILL 60s after)
  --retries <n>               Max rate-limit rests; each rests a fixed 18 min
                              (default: 10, i.e. give up after 3 h of rate limiting)
  --continue-on-limit         On exhausted rate-limit retries, record the failure and
                              move on instead of aborting the whole batch
  --force                     Re-process completed galaxies (a NEW report is required)
  -h, --help                  Show this help

Run-configuration defaults (engine, 2026-12-01):
  candidate_generator = mcts (token-free; the loop then uses mcts_round
                        everywhere survey_round is named in the workflow,
                        including the round-0 opening — no image is read)
  N_max = 15, stagnation_max = 3, W = 5; class caps are dynamic diversity
  shares of N_max (a=2, b=int(0.6*N), c=int(0.8*N)).
USAGE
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
generator=""           # empty = engine default (mcts); always rendered into the prompt
n_max=0                # 0 = engine default (15)
stagnation_max=0       # 0 = engine default (3)
beam_width=0           # 0 = engine default (5)
forbid_structures=""   # empty = non-expert default (outer-only companion guard); "none" = fully open
model="glm-5.1"
fallback_model=""
max_budget=""
mcp_config=""
settings_file=""
timeout_sec=10800      # per-galaxy timeout (3 h)
max_retries=10         # max rate-limit rests (each a fixed 18 min wait)
rl_wait=1080           # fixed rest after each rate-limit hit (seconds; 18 min)
force=false
continue_on_limit=false
prompt_extra_file=""
target_galaxies=()     # subset to process; empty = all galaxies in <dir>

# ---------------- Argument parsing ----------------
while [[ $# -gt 0 ]]; do
    case $1 in
        -d|--dir)
            search_dir="$2"; shift 2 ;;
        -g|--gpu)
            gpu="$2"; shift 2 ;;
        --generator)
            generator="$2"; shift 2 ;;
        --n-max|--n_max)
            n_max="$2"; shift 2 ;;
        --stagnation-max|--stagnation_max)
            stagnation_max="$2"; shift 2 ;;
        --beam-width)
            beam_width="$2"; shift 2 ;;
        --forbid-structures|--forbid_structures)
            forbid_structures="$2"; shift 2 ;;
        --prompt-extra-file)
            prompt_extra_file="$2"; shift 2 ;;
        --mcp-config)
            mcp_config="$2"; shift 2 ;;
        --settings)
            settings_file="$2"; shift 2 ;;
        --model)
            model="$2"; shift 2 ;;
        --target-galaxies|--target_galaxies)
            IFS=',' read -ra target_galaxies <<< "$2"; shift 2 ;;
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

# Generator: empty = engine default (mcts); otherwise must be vlm|mcts.
gen_resolved="mcts"
if [ -n "$generator" ]; then
    case "$generator" in
        mcts|vlm) gen_resolved="$generator" ;;
        *)
            echo "Error: invalid --generator value: $generator (expected: mcts | vlm)"
            exit 1 ;;
    esac
fi

for v in "$n_max" "$stagnation_max" "$beam_width"; do
    if ! [[ "$v" =~ ^[0-9]+$ ]]; then
        echo "Error: --n-max / --stagnation-max / --beam-width must be non-negative integers, got: $v"
        exit 1
    fi
done

# Forbid list: "none" (admit everything) or comma-separated legal slot names
# (lowercased, de-spaced). Empty = the non-expert default ["companion"].
forbid_resolved=""
if [ -n "$forbid_structures" ] && [ "$forbid_structures" != "none" ]; then
    forbid_resolved=$(python3 - "$forbid_structures" <<'PY'
import sys
names = [t.strip().lower() for t in sys.argv[1].split(",") if t.strip()]
legal = {"disk", "bulge", "bar", "agn", "companion"}
bad = [t for t in names if t not in legal]
if not names or bad:
    print("__ERR__:" + (",".join(bad) if bad else "empty-list"))
else:
    print(",".join(names))
PY
)
    if [[ "$forbid_resolved" == __ERR__:* ]]; then
        echo "Error: invalid --forbid-structures value '$forbid_structures' (${forbid_resolved#__ERR__:}; legal slots: disk|bulge|bar|agn|companion, or 'none')"
        exit 1
    fi
elif [ "$forbid_structures" = "none" ]; then
    forbid_resolved="none"
fi

if [ -n "$prompt_extra_file" ] && [ ! -f "$prompt_extra_file" ]; then
    echo "Error: --prompt-extra-file not found: $prompt_extra_file"
    exit 1
fi

if [ -n "$settings_file" ] && [ ! -f "$settings_file" ]; then
    echo "Error: --settings file not found: $settings_file"
    exit 1
fi

search_dir=${search_dir%/}
export CUDA_VISIBLE_DEVICES="$gpu"

# Project root: walk up from the script directory until
# src/prompts/workflow_galfit.md is found (the script may live in the repo
# root or in a subdirectory such as scripts/).
script_dir="$(cd "$(dirname "$0")" && pwd)"
project_root="$script_dir"
for _ in 1 2 3; do
    if [ -f "${project_root}/src/prompts/workflow_galfit.md" ]; then
        break
    fi
    project_root="$(dirname "$project_root")"
done

# MCP config resolution: explicit --mcp-config > <project_root>/.mcp.json >
# newest mcp-local-*.json in the project root > error. The resolved file is
# JSON-validated before the first launch (a stale/syntactically broken
# mcp-local-*.json otherwise fails every launch with an opaque claude error).
if [ -z "$mcp_config" ]; then
    if [ -f "${project_root}/.mcp.json" ]; then
        mcp_config="${project_root}/.mcp.json"
    else
        mcp_config=$(ls -1t "${project_root}"/mcp-local-*.json 2>/dev/null | head -1)
    fi
fi

if [ -z "$mcp_config" ] || [ ! -f "$mcp_config" ]; then
    echo "Error: no MCP config found (tried \${project_root}/.mcp.json and mcp-local-*.json)"
    echo "Please pass --mcp-config explicitly."
    exit 1
fi

if ! python3 -c "import json,sys; json.load(open(sys.argv[1]))" "$mcp_config" 2>/dev/null; then
    echo "Error: MCP config is not valid JSON: $mcp_config"
    echo "Fix the file or pass a different one via --mcp-config."
    exit 1
fi

prompt_template="${project_root}/src/prompts/workflow_galfit.md"
if [ ! -f "$prompt_template" ]; then
    echo "Error: workflow prompt not found: $prompt_template"
    exit 1
fi

# ---------------- Prompt note construction ----------------
# beam_init note: pin the resolved run configuration explicitly. The engine
# defaults (mcts / 15 / 3 / 5) are injected for the generator only when the
# user selected it explicitly; budget/stagnation/width entries appear only
# when non-zero (0 = engine default, nothing to pin). Values are quoted so
# the agent passes them verbatim.
init_note="Note: when calling beam_init, pass candidate_generator=\"${gen_resolved}\""
[ "$n_max" -gt 0 ]           && init_note="${init_note}, n_max=${n_max}"
[ "$stagnation_max" -gt 0 ]  && init_note="${init_note}, stagnation_max=${stagnation_max}"
[ "$beam_width" -gt 0 ]      && init_note="${init_note}, beam_width=${beam_width}"
if [ "$gen_resolved" = "vlm" ]; then
    init_note="${init_note}. Under this vlm generator the loop uses survey_round (including the round-0 opening with the rendered original image) and the stagnation stop is active — raise stagnation_max proportionally for long runs."
else
    init_note="${init_note}. Under this mcts generator the loop uses mcts_round everywhere survey_round is named in the workflow (including the round-0 opening — no image is read) and the stagnation stop is disabled."
fi

extra_note=""
if [ -n "$prompt_extra_file" ]; then
    extra_note=$(cat "$prompt_extra_file")
fi

# Run-level companion policy note (double channel with the Run configuration
# section): the policy is NOT a beam_init argument — it is registered via
# beam_set_constraint right after beam_init, before the first survey.
if [ -n "$forbid_resolved" ]; then
    forbid_note="Run-level forbid list: ${forbid_resolved}. Register it via beam_set_constraint(action=\"add\", ..., forbid_structures_json='[${forbid_resolved}]') right after beam_init and before the first survey_round, per the workflow's Step 0 item 3."
else
    forbid_note="Run-level companion policy: (unset — the non-expert default OUTER-ONLY). Register it via beam_set_constraint(action=\"add\", text=\"run-level companion policy (non-expert run): outer-only\", restrict_structures_json='{\"companion\": \"outer-only\"}') right after beam_init and before the first survey_round, per the workflow's Step 0 item 3."
fi

# Join the non-empty fragments with newlines.
prompt_note="$init_note"$'\n'"$forbid_note"
if [ -n "$extra_note" ]; then
    prompt_note="${prompt_note}"$'\n'"${extra_note}"
fi

# Session-ledger config key: generator + explicit budget/stagnation/width +
# the forbid list (always encoded — the forbid config is part of the run
# configuration; sessions are NEVER resumed across different configurations,
# including across the companion-admission default change).
cfg_key="$gen_resolved"
[ "$n_max" -gt 0 ]          && cfg_key="${cfg_key}-n${n_max}"
[ "$stagnation_max" -gt 0 ] && cfg_key="${cfg_key}-s${stagnation_max}"
[ "$beam_width" -gt 0 ]     && cfg_key="${cfg_key}-w${beam_width}"
cfg_key="${cfg_key}-f${forbid_resolved:-default}"
cfg_key="${cfg_key//,/+}"

echo "Single-band batch fitting configuration:"
echo "  Search dir: $search_dir"
echo "  Generator: $gen_resolved (engine default: mcts)"
if [ "$n_max" -gt 0 ]; then
    echo "  N_max: $n_max (injected into prompt)"
else
    echo "  N_max: engine default 15 (+1 reserved F1 fit)"
fi
if [ "$stagnation_max" -gt 0 ]; then
    echo "  Stagnation max: $stagnation_max (injected into prompt)"
else
    echo "  Stagnation max: engine default 3 (disabled under mcts)"
fi
if [ "$beam_width" -gt 0 ]; then
    echo "  Beam width: $beam_width (injected into prompt)"
else
    echo "  Beam width: engine default 5"
fi
if [ -n "$forbid_resolved" ]; then
    echo "  Companion policy: forbid $forbid_resolved (registered via beam_set_constraint)"
else
    echo "  Companion policy: outer-only guard (non-expert default, registered via beam_set_constraint)"
fi
[ -n "$prompt_extra_file" ] && echo "  Extra instructions file: $prompt_extra_file"
[ -n "$settings_file" ]     && echo "  Claude settings file: $settings_file"
echo "  MCP config: $mcp_config"
echo "  GPU: $gpu (CUDA_VISIBLE_DEVICES)"
echo "  Model: $model"
[ -n "$fallback_model" ] && echo "  Fallback model: $fallback_model"
[ -n "$max_budget" ]     && echo "  Per-galaxy budget cap: \$${max_budget}"
echo "  Per-galaxy timeout: ${timeout_sec}s ($((timeout_sec/3600))h$(((timeout_sec%3600)/60))m), SIGKILL 60s after expiry"
echo "  Rate-limit handling: fixed $((${rl_wait}/60)) min rest per hit, up to ${max_retries} rests ($((${max_retries}*${rl_wait}/60)) min = 3 h), same-session resume"
echo "  On exhausted rate-limit retries: $([ "$continue_on_limit" = true ] && echo 'skip galaxy and continue' || echo 'abort the batch')"
echo "  Force re-run: $force"
echo ""

# Session ledger (TSV), keyed by galaxy x config so sessions are never
# resumed across different run configurations. Rows in legacy formats
# (different column count / old arm values) simply never match the lookup.
mapping_file="${search_dir}/session_mapping.tsv"
if [ ! -s "$mapping_file" ]; then
    echo -e "galaxy\tcfg\tsession_id\tattempts\tstatus\tlog_file" > "$mapping_file"
fi

completed=0
skipped=0
failed=0
failed_summary=""

# Keyword fallbacks for rate-limit / missing-session detection. The Chinese
# terms match the localized API error texts — do not remove them.
rate_limit_pattern='rate.limit|quota|overloaded|credit|billing|Usage limit|too many requests|API Error: 529|访问量过大|稍后再试|服务繁忙|请求过于频繁|当前访问'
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

# Iterate over all galaxy directories containing a .feedme config file.
for d in "$search_dir"/*/; do
    [ -d "$d" ] || continue
    dir_name=${d%/}

    if ! ls "$dir_name"/*.feedme 1>/dev/null 2>&1; then
        continue
    fi

    galaxy_name=$(basename "$dir_name")

    # Optional subset filter (--target-galaxies), matched by exact name.
    if [[ ${#target_galaxies[@]} -gt 0 ]]; then
        found=false
        for t in "${target_galaxies[@]}"; do
            [[ "$t" == "$galaxy_name" ]] && { found=true; break; }
        done
        [[ "$found" = false ]] && continue
    fi

    # Skip galaxies that already have an analysis report (unless --force).
    if [ "$force" = false ] && ls "$dir_name"/analysis_report_*.md 1>/dev/null 2>&1; then
        echo "Skip $dir_name (already completed: analysis report present)"
        skipped=$((skipped + 1))
        continue
    fi

    echo "================================================"
    echo "Starting single-band fit: $dir_name [cfg=$cfg_key]"
    echo "================================================"

    # Locate the input .feedme (prefer one without an _iter suffix).
    feedme_file=$(ls "$dir_name"/*.feedme 2>/dev/null | grep -v '_iter' | head -1)
    if [ -z "$feedme_file" ]; then
        feedme_file=$(ls "$dir_name"/*.feedme 2>/dev/null | head -1)
    fi
    feedme_base=$(basename "$feedme_file")

    # Build the fitting prompt from workflow_galfit.md. All five placeholders
    # are rendered with plain str.replace (the same mechanism as the MCP
    # prompt path, src/prompts/__init__.py) so the workflow's Run
    # configuration section carries the concrete values; JSON braces in the
    # template are untouched. The base argument is English and instructs the
    # agent to write all outputs in English.
    prompt=$(python3 - "$prompt_template" "$dir_name" "$feedme_base" \
                     "$gen_resolved" "$n_max" "$stagnation_max" "$prompt_note" \
                     "$forbid_resolved" <<'PY'
from pathlib import Path
import sys

(template_path, galaxy_dir, feedme_base,
 gen, n_max, stag_max, note, forbid) = sys.argv[1:9]
template = Path(template_path).read_text()
argument = (
    f"Fully automatically analyze and fit the galaxy in directory {galaxy_dir}.\n"
    f"Enter {galaxy_dir} and locate the main configuration file ({feedme_base}).\n"
    f"Write all outputs (working_note.md and the final analysis_report_*.md) in English."
)
if note:
    argument = argument + "\n" + note
# Plain sequential replace (NOT str.format): literal braces in the template
# (JSON snippets) must survive intact — mirrors _read_prompt_and_render.
prompt = template.replace("{argument}", argument)
prompt = prompt.replace("{candidate_generator}", gen)
prompt = prompt.replace("{n_max}", n_max)
prompt = prompt.replace("{stagnation_max}", stag_max)
prompt = prompt.replace("{forbid_structures}", forbid)
print(prompt)
PY
)

    # Cross-restart resume: use the latest session recorded for this galaxy
    # under the SAME configuration. --force always starts a fresh session.
    existing_sid=""
    if [ "$force" = false ]; then
        existing_sid=$(awk -F'\t' -v g="$galaxy_name" -v c="$cfg_key" \
            '$1==g && $2==c {sid=$3} END{print sid}' "$mapping_file" 2>/dev/null)
    fi
    if [[ -n "$existing_sid" ]]; then
        session_id="$existing_sid"
        is_resume=true
        echo "Found a same-config session, resuming with --resume: $session_id"
    else
        session_id=$(uuidgen 2>/dev/null || python3 -c "import uuid; print(uuid.uuid4())")
        if [ -z "$session_id" ]; then
            echo "Error: cannot generate a UUID (install uuidgen or python3)"
            exit 1
        fi
        is_resume=false
    fi

    attempt=0
    rl_rests=0          # rate-limit rests taken so far (fixed 18 min each)
    galaxy_done=false
    galaxy_failed_reason=""
    last_log=""

    # The loop is bounded by explicit breaks only: non-rate-limit failures
    # and timeouts do not retry; rate limiting is governed by the separate
    # rl_rests counter (max_retries rests of a fixed rl_wait each).
    while true; do
        attempt=$((attempt + 1))

        log_file="${dir_name}/${galaxy_name}_${session_id}_attempt${attempt}.log"
        result_json="${dir_name}/${galaxy_name}_${session_id}_attempt${attempt}.json"
        last_log="$log_file"

        echo "[Attempt $attempt] galaxy: $galaxy_name | cfg: $cfg_key | session: $session_id | rl-rests: $rl_rests/$max_retries | log: $log_file"

        # Pre-create the log files to avoid a tail race.
        : > "$log_file"
        : > "$result_json"

        # Start time of this attempt: the deliverable check only accepts
        # reports generated/updated after this moment.
        start_ts=$(date +%s)

        # Assemble the claude arguments (headless mode).
        claude_args=(
            -p
            --output-format json
            --dangerously-skip-permissions
            --model "$model"
            --mcp-config "$mcp_config"
            --strict-mcp-config
            --verbose
        )
        # First attempt: --resume when resuming a previous session, otherwise
        # --session-id for a new one; all retries resume the same session.
        if [[ $attempt -eq 1 && "$is_resume" = false ]]; then
            claude_args+=(--session-id "$session_id")
        else
            claude_args+=(--resume "$session_id")
        fi
        [ -n "$settings_file" ]  && claude_args+=(--settings "$settings_file")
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
        _rest="${parsed#*|}"
        result_status="${_rest%%|*}"
        _rest="${_rest#*|}"
        result_sid="${_rest%%|*}"
        result_snippet="${_rest#*|}"
        # Prefer the session_id from the JSON (fallback: the pre-generated one).
        [ -n "$result_sid" ] && session_id="$result_sid"

        echo "  exit=$runner_exit | subtype=$result_subtype | status=$result_status"
        [ -n "$result_snippet" ] && echo "  result: $result_snippet"

        # Rate limiting / overload: subtype marker or keyword hits in the log
        # and the JSON result (the error text often appears in the result
        # field while the stderr log may be empty, so both files are checked).
        is_rate_limit=false
        if [[ "$result_subtype" == *"rate_limit"* ]] || [[ "$result_subtype" == *"overloaded"* ]] || \
           grep -qiE "$rate_limit_pattern" "$log_file" "$result_json" 2>/dev/null; then
            is_rate_limit=true
        fi

        if [ "$is_rate_limit" = true ]; then
            # Give up only when the rest budget is already spent: at most
            # max_retries (10) rests of a fixed rl_wait (18 min) each, i.e.
            # 3 h of rate limiting before abandoning this galaxy.
            if [ $rl_rests -ge $max_retries ]; then
                echo "============================================================"
                echo "Galaxy $dir_name still rate-limited after $max_retries rests ($((${max_retries}*${rl_wait}/60)) min = 3 h), giving up!"
                echo "Log: $log_file"
                echo "============================================================"
                galaxy_failed_reason="rate_limit_exhausted"
                if [ "$continue_on_limit" = true ]; then
                    echo "(--continue-on-limit is set: recording the failure and moving on)"
                    break
                fi
                # Record the mapping row before aborting, so a restart can
                # locate and resume this galaxy.
                echo -e "${galaxy_name}\t${cfg_key}\t${session_id}\t${attempt}\t${galaxy_failed_reason}\t${last_log}" >> "$mapping_file"
                exit 1
            fi
            rl_rests=$((rl_rests + 1))
            echo "Warning: rate limited (attempt $attempt). Resting a fixed ${rl_wait}s ($((${rl_wait}/60)) min) [rest $rl_rests/$max_retries], then resuming session $session_id ..."
            sleep "$rl_wait"
            continue
        fi

        # Fallback: if the first --resume fails because the stored session no
        # longer exists (claude --resume <bad-id> errors out immediately),
        # start a fresh session. Costs no retry budget and triggers once.
        # Requires an actual failure (runner_exit != 0) to avoid false hits
        # from successful logs.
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

    # Record the session mapping (with config key and outcome status).
    status_col="${galaxy_failed_reason:-ok}"
    [ "$galaxy_done" = true ] && status_col="ok"
    echo -e "${galaxy_name}\t${cfg_key}\t${session_id}\t${attempt}\t${status_col}\t${last_log}" >> "$mapping_file"

    if [ "$galaxy_done" = true ]; then
        echo "Galaxy $dir_name completed. Log: $last_log"
        completed=$((completed + 1))
    else
        echo "Galaxy $dir_name incomplete (reason: ${galaxy_failed_reason:-unknown}). Log: $last_log"
        failed=$((failed + 1))
        failed_summary="${failed_summary}  - ${galaxy_name} [${cfg_key}] ${galaxy_failed_reason:-unknown}\n"
    fi
done

echo ""
echo "============================================================"
echo "Galaxy batch fitting finished."
echo "  Completed: $completed | Failed: $failed | Skipped: $skipped"
[ -n "$failed_summary" ] && { echo "  Failures:"; echo -e "$failed_summary"; }
echo "  Session ledger: $mapping_file"
echo "============================================================"
