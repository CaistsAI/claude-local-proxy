# claude-local-proxy

A proxy server that enables [Claude Code](https://docs.anthropic.com/en/docs/claude-code) to work with local LLMs via [vLLM](https://github.com/vllm-project/vllm), without requiring the Anthropic API.

[日本語](README-JP.md)

## Architecture

```
Claude Code CLI ──[Claude API]──> claude-local-proxy ──[OpenAI API]──> vLLM + LLM
                                    (FastAPI)                          (Docker)
                                    port:8082                          port:8000
```

The proxy translates between the Claude API and the OpenAI-compatible API provided by vLLM, allowing Claude Code to run entirely on local hardware.

## Key Features

- **Claude ↔ OpenAI API translation** — Bidirectional conversion of messages, tool definitions, streaming events
- **Two operating modes** — Rewrite mode (phase-managed prompts) and Passthrough mode (Claude Code's original prompt)
- **Phase management (Rewrite)** — Planning → Implementation → Verification with phase-specific prompts and thinking budgets
- **Thinking (extended thinking)** — `reasoning_content` / `<think>` tag handling, phase-based budget control (planning: 8K, implementation: 2K, verification: 8K)
- **Thinking-only retry** — Detects empty output (thinking block only) and auto-retries with thinking disabled
- **Stall detection** — Detects text-only output without tool calls and triggers retry
- **Token inflation** — Reports inflated token counts to trigger Claude Code's compaction at appropriate timing
- **Deferred tool expansion** — Injects full tool schemas for Claude Code v2.1.63+ deferred tool loading
- **Tool safety** — Proxy self-kill prevention, git safety checks, `cd` command blocking, parameter auto-correction
- **Completion verification (Rewrite)** — Validates phase completion claims before allowing transition
- **Sampling control** — Injects model-optimal sampling parameters (temperature, top_p, top_k)
- **Prefix caching** — Works with vLLM's `--enable-prefix-caching` for fast TTFT (0.5–1.4s)

## Prerequisites

- Python 3.10+
- Docker with NVIDIA GPU support
- NVIDIA GPU with sufficient memory (tested on DGX Spark with 128GB unified memory)
- [Hugging Face](https://huggingface.co/) account and access token (for gated models)
- [Claude Code CLI](https://docs.anthropic.com/en/docs/claude-code) installed

## Quick Start

### 1. Clone and configure

```bash
git clone https://github.com/CaistsAI/claude-local-proxy.git
cd claude-local-proxy
```

Copy the model-specific env file (Qwen3.5-27B-FP8 recommended):

```bash
cp envs/qwen3.5-27b-fp8.env .env
```

Or create `.env` from the template and edit:

```bash
cp .env.example .env
# Edit .env — set DEFAULT_VLLM_MODEL, VLLM_IMAGE, VLLM_EXTRA_ARGS etc.
```

### 2. Start the vLLM backend

Set your Hugging Face token (required for gated models):

```bash
export HF_TOKEN=your_huggingface_token
```

Start the vLLM container:

```bash
docker compose up -d vllm
```

The initial model download may take some time. Wait for startup to complete:

```bash
docker logs -f vllm-llm
# Wait for "Application startup complete"
```

Verify the backend is running:

```bash
curl http://localhost:8000/health
```

### 3. Set up the proxy

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 4. Start the proxy

```bash
python run.py
```

The proxy starts on `http://localhost:8082`.

### 5. Run Claude Code

Use the included wrapper script:

```bash
scripts/claude-local.sh
```

Or set the environment variables manually:

```bash
export ANTHROPIC_BASE_URL=http://localhost:8082
export CLAUDE_CODE_DISABLE_1M_CONTEXT=true
claude
```

## Configuration

### Proxy settings (`.env`)

| Variable | Default | Description |
|---|---|---|
| `HOST` | `0.0.0.0` | Proxy listen address |
| `PORT` | `8082` | Proxy listen port |
| `OPENAI_BASE_URL` | `http://localhost:8000/v1` | vLLM backend URL |
| `DEFAULT_VLLM_MODEL` | — | Model name on vLLM (e.g. `Qwen/Qwen3.5-27B-FP8`) |
| `REQUEST_TIMEOUT` | `300.0` | Request timeout in seconds (use 600+ with thinking enabled) |
| `CONNECT_TIMEOUT` | `10.0` | Connection timeout in seconds |
| `LOG_LEVEL` | `info` | Logging level |
| `PASSTHROUGH_SYSTEM_PROMPT` | `false` | `true`: keep Claude Code's prompt, `false`: replace with phase prompts |
| `ENABLE_THINKING` | `false` | Enable extended thinking (requires model support) |
| `TOKEN_INFLATION` | `4` | Token count multiplier for compaction control |

### vLLM settings (`.env`, used by `docker-compose.yml`)

| Variable | Default | Description |
|---|---|---|
| `VLLM_IMAGE` | `vllm/vllm-openai:latest` | vLLM Docker image |
| `VLLM_CMD_PREFIX` | — | Command prefix (leave empty for images with `vllm serve` entrypoint) |
| `VLLM_MAX_MODEL_LEN` | `200000` | Maximum context length |
| `VLLM_GPU_MEM_UTIL` | `0.80` | GPU memory utilization |
| `VLLM_MAX_NUM_SEQS` | `2` | Maximum concurrent sequences |
| `VLLM_EXTRA_ARGS` | — | Additional vLLM arguments |

> **Note:** `VLLM_MAX_NUM_SEQS=4` caused unexplained issues in testing. If you need more concurrency, use `8` instead.

### Qwen3.5-27B-FP8 recommended settings

See `envs/qwen3.5-27b-fp8.env` for the full configuration. Key vLLM flags:

```
--enforce-eager                    # Required for stability
--language-model-only              # Text-only (skip vision components)
--tool-call-parser qwen3_coder     # Tool call parsing
--reasoning-parser qwen3           # Thinking tag parsing
--enable-prefix-caching            # Fast TTFT
```

## Operating Modes

### Rewrite mode (`PASSTHROUGH_SYSTEM_PROMPT=false`)

Replaces Claude Code's 61K-character system prompt with lightweight phase-specific prompts defined in `app/prompts/phases/playbook.md`. Controls the development workflow through planning → implementation → verification phases.

Best for: smaller models (27B class), stable development output, fewer retries.

### Passthrough mode (`PASSTHROUGH_SYSTEM_PROMPT=true`)

Keeps Claude Code's original system prompt intact. The proxy only adds minimal corrections (thinking instructions, working directory guidance) and handles thinking/retry logic.

Best for: larger models, full Claude Code feature access (sub-agents, compaction, autonomous judgment).

## Project Structure

```
claude-local-proxy/
├── app/
│   ├── main.py                  # FastAPI application
│   ├── config.py                # Environment-based configuration
│   ├── pipeline.py              # Pipeline/filter pattern orchestration
│   ├── models/
│   │   ├── claude.py            # Claude API schema definitions
│   │   └── openai.py            # OpenAI API schema definitions
│   ├── routers/
│   │   └── messages.py          # Streaming, retry logic
│   ├── services/
│   │   ├── converter.py         # Claude ↔ OpenAI format conversion
│   │   └── vllm_client.py       # Async HTTP client for vLLM
│   ├── filters/
│   │   ├── request.py           # Request transformation filter chain
│   │   ├── response.py          # Response validation filters
│   │   └── tool.py              # Tool call safety checks
│   ├── prompts/
│   │   ├── phase_config.py      # playbook.md parser, phase settings
│   │   ├── behavior_instructions.py  # Behavior control prompts
│   │   ├── phases/
│   │   │   └── playbook.md      # Phase definitions (Markdown)
│   │   └── plugins/
│   │       ├── thinking_only_handler.py  # Thinking-only retry
│   │       ├── stall_detector.py         # Stall detection
│   │       ├── completion_verifier.py    # Completion verification
│   │       └── git_safety.py             # Git safety checks
│   └── tools/
│       └── tool_schemas.py      # Deferred tool schema registry
├── envs/
│   └── qwen3.5-27b-fp8.env     # Model-specific env file
├── scripts/
│   └── claude-local.sh          # Claude Code launcher wrapper
├── docker-compose.yml           # vLLM container definition
├── run.py                       # Proxy startup script
├── requirements.txt             # Python dependencies
└── .env.example                 # Environment variable template
```

## Tested Models

| Model | Parameters | Status | Notes |
|-------|-----------|--------|-------|
| **Qwen3.5-27B-FP8** | 27B dense | Recommended | SWE-bench 72.4, ~7 tok/s on DGX Spark, stable tool calling |
| Qwen3-Coder-Next-FP8 | 80B MoE / 3B active | Not recommended | Error loops, step skipping |
| Nemotron-3-Nano-30B-A3B-FP8 | 30B / 3B active | Legacy | Limited agent capability |

## Known Limitations

- Generation speed is ~7 tok/s on DGX Spark — thinking-heavy operations take minutes
- Sub-agent quality depends on the local model's capability
- Token counting uses `cl100k_base` tokenizer (approximate, not exact match to model tokenizer)
- Rewrite mode limits some Claude Code features (sub-agents, context management)

## Disclaimer

**Note:** This repository is a personal experimental project and has not been thoroughly tested. Use at your own risk.

## License

MIT
