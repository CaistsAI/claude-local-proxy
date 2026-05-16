#!/usr/bin/env bash
# smoke_ours_full.sh — full smoke test for the ours vLLM AttentionBackend.
#
# Verifies:
#   1. docker compose volume mount + env propagation works
#   2. vLLM container reaches healthcheck
#   3. ours backend (CompressedKVBackend) is actually selected
#   4. trivial completion path produces a sane answer (2+2=4)
#   5. PPL micro-check via OpenCompass GSM8K limit=5 vs Phase 1 baseline
#
# Usage:
#   ./smoke_ours_full.sh no-topk            # one variant, keep container up
#   ./smoke_ours_full.sh topk    --down     # one variant, teardown when done
#   ./smoke_ours_full.sh all     --down     # no-topk then topk, teardown each
#
# Exit codes:
#   0  all checks PASS
#   1  failed inside one of the steps
#   2  invalid arguments / environment

set -uo pipefail

# --- arg parsing ---
TARGET="${1:-}"
TEARDOWN=0
shift || true
for a in "$@"; do
  case "$a" in
    --down) TEARDOWN=1 ;;
    *) echo "unknown flag: $a"; exit 2 ;;
  esac
done

case "$TARGET" in
  no-topk|topk|all) ;;
  *) echo "usage: $0 {no-topk|topk|all} [--down]"; exit 2 ;;
esac

# --- paths ---
PROXY_DIR=/home/yhino/workspace/CaistsAI/claude-local-proxy
LLM_DIR=/home/yhino/workspace/CaistsAI/analyze-llm
PY="$LLM_DIR/.venv/bin/python"
OC_CFG_DIR="$LLM_DIR/experiments/opencompass_eval/configs"
SMOKE_OUT_DIR="$LLM_DIR/outputs/paper_eval/opencompass/smoke_ours"

mkdir -p "$SMOKE_OUT_DIR"

# Phase 1 reference (baseline GSM8K accuracy on limit=200)
PHASE1_GSM8K_BASELINE=85.00
# PASS threshold on limit=5 (allow 2/5 = 40% as floor; baseline scored 4-5/5 expected)
SMOKE_GSM8K_FLOOR=40.0

# ---- helper: run one variant ----
run_variant () {
  local variant=$1
  local env_file=""
  local cfg_module=""
  case "$variant" in
    no-topk)
      env_file="$PROXY_DIR/envs/qwen3.5-27b-ours-no-topk.env"
      cfg_module="qwen3_5_27b_phase3a_ours_no_topk"
      ;;
    topk)
      env_file="$PROXY_DIR/envs/qwen3.5-27b-ours-topk.env"
      cfg_module="qwen3_5_27b_phase3a_ours_topk"
      ;;
    *) echo "internal: bad variant $variant"; return 2 ;;
  esac

  echo
  echo "========================================================"
  echo "=== smoke_ours_full.sh  variant=$variant"
  echo "    env=$env_file"
  echo "========================================================"

  # ---- [1] preflight ----
  echo "[1] preflight"
  if pgrep -af "run_m9b\|run_E[0-9]\|run_C3[0-9]" > /dev/null 2>&1; then
    echo "    WARN: heavy GPU job is still running:"
    pgrep -af "run_m9b\|run_E[0-9]\|run_C3[0-9]" || true
    echo "    abort to avoid OOM"
    return 1
  fi
  # Stop any leftover container
  ( cd "$PROXY_DIR" && docker compose down --remove-orphans > /dev/null 2>&1 || true )
  if nvidia-smi --query-compute-apps=pid --format=csv,noheader 2>/dev/null | grep -q '[0-9]'; then
    echo "    WARN: GPU still has compute apps (showing top users)"
    nvidia-smi --query-compute-apps=pid,process_name,used_memory --format=csv | head -5
  else
    echo "    GPU clean OK"
  fi

  # ---- [2] docker up ----
  echo "[2] docker compose up -d (cold weight load ~10-12 min)"
  ( cd "$PROXY_DIR" && docker compose --env-file "$env_file" up -d ) || return 1

  # ---- [3] healthcheck ----
  echo "[3] healthcheck loop (max 20 min) ..."
  local healthy=0
  for i in $(seq 1 240); do
    if curl -s -f http://localhost:8000/health > /dev/null 2>&1; then
      healthy=1
      echo "    healthy after $((i*5))s"
      break
    fi
    sleep 5
  done
  if [[ $healthy -eq 0 ]]; then
    echo "    FAIL: healthcheck timeout"
    ( cd "$PROXY_DIR" && docker compose logs --tail 80 vllm )
    return 1
  fi

  # ---- [4] backend assertion ----
  echo "[4] backend assertion"
  local backend_log
  backend_log=$(cd "$PROXY_DIR" && docker compose logs vllm 2>&1 \
                | grep -iE "Using attention backend|COMPRESSED_KV|CompressedKVBackend|attention.backend" \
                | tail -20)
  if echo "$backend_log" | grep -qiE "COMPRESSED_KV|CompressedKVBackend"; then
    echo "    OK: COMPRESSED_KV backend active"
    echo "$backend_log" | head -3 | sed 's/^/      /'
  else
    echo "    FAIL: backend log not found. Recent attention-related lines:"
    echo "$backend_log" | head -10 | sed 's/^/      /'
    return 1
  fi

  # ---- [5] 2+2 completion ----
  echo "[5] sanity completion (2+2)"
  # First inference after model load can take a while (JIT compilation,
  # GPU memory pool warmup). 5 min is generous; steady-state is sub-second.
  local resp text
  resp=$(curl -s --max-time 300 http://localhost:8000/v1/chat/completions \
        -H "Content-Type: application/json" \
        -d '{
          "model":"Qwen/Qwen3.5-27B",
          "messages":[{"role":"user","content":"What is 2+2? Answer with a single digit."}],
          "max_tokens":20,
          "temperature":0,
          "chat_template_kwargs":{"enable_thinking":false}
        }' || echo "")
  text=$(printf '%s' "$resp" \
         | "$PY" -c "import sys,json;d=json.load(sys.stdin);print(d['choices'][0]['message']['content'])" \
         2>/dev/null || echo "")
  echo "    response: \"$text\""
  if [[ "$text" =~ 4 ]]; then
    echo "    OK"
  else
    echo "    FAIL: expected response to contain '4'"
    return 1
  fi

  # ---- [6] PPL micro-check via OpenCompass (GSM8K limit=5) ----
  echo "[6] OpenCompass GSM8K limit=5 ..."
  # mmengine.Config.fromfile() refuses imports from "independent packages"
  # (top-level modules outside a Python package), so the smoke config has
  # to be standalone — self-contained inline, no `from <phase3a> import`.
  local abbr="qwen3.5-27b-ours-${variant}"
  local micro_cfg="$OC_CFG_DIR/qwen3_5_27b_smoke_${variant//-/_}.py"
  cat > "$micro_cfg" <<EOF
"""auto-generated standalone smoke config (GSM8K limit=5).

Variant: ${variant}
Driver:  scripts/smoke_ours_full.sh (recreated each run).
"""
from mmengine.config import read_base
from opencompass.models import OpenAISDK

api_meta_template = dict(round=[
    dict(role='HUMAN', api_role='HUMAN'),
    dict(role='BOT',   api_role='BOT', generate=True),
])

models = [dict(
    abbr='${abbr}',
    type=OpenAISDK,
    path='Qwen/Qwen3.5-27B',
    openai_api_base='http://localhost:8000/v1/',
    key='EMPTY',
    meta_template=api_meta_template,
    query_per_second=2,
    max_out_len=2048,
    max_seq_len=8192,
    batch_size=1,
    temperature=0.0,
    extra_body={'chat_template_kwargs': {'enable_thinking': False}},
    think_tag='</think>',
    retry=3,
    max_workers=2,
    verbose=False,
)]

with read_base():
    from opencompass.configs.datasets.gsm8k.gsm8k_0shot_gen_a58960 import gsm8k_datasets

for d in gsm8k_datasets:
    if 'reader_cfg' in d:
        d['reader_cfg']['test_range'] = '[0:5]'

datasets = gsm8k_datasets

work_dir = './outputs/paper_eval/opencompass/smoke_ours/${variant}_run'
EOF

  ( cd "$LLM_DIR" && \
    "$PY" -m opencompass.cli.main \
      "$micro_cfg" \
      --reuse latest \
      2>&1 | tee "$SMOKE_OUT_DIR/${variant}_smoke.log" ) || true

  # Extract score from the latest summary
  local latest_summary
  latest_summary=$(ls -dt "$LLM_DIR/outputs/paper_eval/opencompass/smoke_ours/${variant}_run/"*/summary/summary_*.csv 2>/dev/null | head -1 || true)
  if [[ -z "$latest_summary" ]]; then
    echo "    FAIL: summary not produced"
    return 1
  fi
  local score
  score=$(awk -F',' '/gsm8k/ {print $NF}' "$latest_summary" | tr -d '"' | head -1)
  echo "    GSM8K (5 sample) score = ${score}  (Phase 1 baseline limit=200: ${PHASE1_GSM8K_BASELINE})"
  local pass
  pass=$("$PY" -c "
import sys
try:
    s=float('${score}')
    print(1 if s >= ${SMOKE_GSM8K_FLOOR} else 0)
except Exception:
    print(0)
")
  if [[ "$pass" == "1" ]]; then
    echo "    OK (>= ${SMOKE_GSM8K_FLOOR}%)"
  else
    echo "    FAIL (< ${SMOKE_GSM8K_FLOOR}%)"
    return 1
  fi

  # ---- [7] teardown ----
  if [[ $TEARDOWN -eq 1 ]]; then
    echo "[7] docker compose down"
    ( cd "$PROXY_DIR" && docker compose down ) || true
  else
    echo "[7] teardown skipped (no --down; container left running)"
  fi
  echo "=== PASS: variant=$variant ==="
  return 0
}

# --- dispatch ---
overall=0
case "$TARGET" in
  no-topk)
    run_variant no-topk || overall=$?
    ;;
  topk)
    run_variant topk || overall=$?
    ;;
  all)
    # Force teardown between variants regardless of flag
    saved=$TEARDOWN
    TEARDOWN=1
    run_variant no-topk || overall=$?
    if [[ $overall -eq 0 ]]; then
      run_variant topk || overall=$?
    fi
    TEARDOWN=$saved
    if [[ $TEARDOWN -eq 0 && $overall -eq 0 ]]; then
      echo "(left topk container up; --down not specified)"
    fi
    ;;
esac

if [[ $overall -eq 0 ]]; then
  echo
  echo "================ OVERALL: PASS ================"
else
  echo
  echo "================ OVERALL: FAIL ($overall) ================"
fi
exit $overall
