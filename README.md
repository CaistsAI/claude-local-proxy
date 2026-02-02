# claude-local-proxy

A proxy server that enables [Claude Code](https://docs.anthropic.com/en/docs/claude-code) to work with local LLMs via [vLLM](https://github.com/vllm-project/vllm), without requiring the Anthropic API.

## Motivation

Claude Code is a powerful coding assistant, but it only communicates via the Claude API (Anthropic's proprietary format). This proxy translates between the Claude API and the OpenAI-compatible API provided by vLLM, allowing Claude Code to run entirely on local hardware.

This is especially useful when:

- Security policies prevent sending source code to cloud APIs
- You want to experiment with local LLMs as Claude Code backends
- You have an NVIDIA DGX Spark or similar GPU server available

## Architecture

```
Claude Code CLI ──[Claude API]──> claude-local-proxy ──[OpenAI API]──> vLLM + LLM
                                    (FastAPI)                          (Docker)
                                    port:8082                          port:8000
```

## Key Features

- **Claude API to OpenAI API translation** - Bidirectional conversion of requests and responses
- **Text-based tool calling** - Converts Claude's tool definitions into text-based instructions for better compatibility with local LLMs
- **Streaming support** - Two-phase streaming: real-time thinking output + buffered text with tool call parsing
- **Thinking (extended thinking)** - Translates `<think>` tags to Claude API's ThinkingContent blocks
- **Tool parameter auto-correction** - Fixes common parameter name mistakes from smaller models (e.g., `cmd` → `command`, `path` → `file_path`)
- **Prompt injection sanitization** - Escapes tool call patterns in user input to prevent misparse
- **Prefix caching optimization** - Works with vLLM's `--enable-prefix-caching` for dramatically faster TTFT

## Prerequisites

- Python 3.10+
- Docker with NVIDIA GPU support
- NVIDIA GPU with sufficient memory (tested on DGX Spark with 128GB)
- [Hugging Face](https://huggingface.co/) account and access token

## Installation

### 1. Start the vLLM backend

Set your Hugging Face token:

```bash
export HF_TOKEN=your_huggingface_token
```

Start the vLLM container with the included docker-compose:

```bash
docker compose up -d
```

This will pull and run `nvidia/NVIDIA-Nemotron-3-Nano-30B-A3B-FP8` on vLLM. The initial model download may take some time. Check the logs:

```bash
docker logs -f vllm-llm
```

Wait until you see `Application startup complete`, then verify:

```bash
curl http://localhost:8000/health
```

### 2. Set up the proxy

```bash
# Create virtual environment
python -m venv .venv
source .venv/bin/activate

# Install dependencies
pip install -r requirements.txt

# Configure environment
cp .env.example .env
# Edit .env as needed (see Configuration section)
```

### 3. Start the proxy

```bash
python run.py
```

The proxy will start on `http://localhost:8082` by default.

## Usage

Set the `ANTHROPIC_BASE_URL` environment variable to point Claude Code to the proxy:

```bash
export ANTHROPIC_BASE_URL=http://localhost:8082
```

Then start Claude Code as usual:

```bash
claude
```

Claude Code will send requests to the proxy, which translates them and forwards to the local vLLM backend.

## Configuration

Copy `.env.example` to `.env` and adjust as needed:

| Variable | Default | Description |
|---|---|---|
| `HOST` | `0.0.0.0` | Proxy listen address |
| `PORT` | `8082` | Proxy listen port |
| `OPENAI_BASE_URL` | `http://localhost:8000/v1` | vLLM backend URL |
| `DEFAULT_VLLM_MODEL` | `meta-llama/Meta-Llama-3.1-70B-Instruct` | Default model name on vLLM |
| `REQUEST_TIMEOUT` | `300.0` | Request timeout in seconds |
| `CONNECT_TIMEOUT` | `10.0` | Connection timeout in seconds |
| `LOG_LEVEL` | `info` | Logging level |

## Project Structure

```
claude-local-proxy/
├── app/
│   ├── main.py                  # FastAPI application
│   ├── config.py                # Environment-based configuration
│   ├── models/
│   │   ├── claude.py            # Claude API schema definitions
│   │   └── openai.py            # OpenAI API schema definitions
│   ├── routers/
│   │   └── messages.py          # API endpoints, streaming, tool parameter correction
│   ├── services/
│   │   ├── converter.py         # Claude <-> OpenAI format conversion
│   │   └── vllm_client.py       # Async HTTP client for vLLM
│   └── prompts/
│       └── behavior_instructions.py  # Behavior control prompts for local LLMs
├── docker-compose.yml           # vLLM container definition
├── run.py                       # Startup script
├── requirements.txt             # Python dependencies
└── .env.example                 # Environment variable template
```

## Tested Model

- **NVIDIA Nemotron-3-Nano-30B-A3B-FP8** - MoE model (30B total, 3B active parameters) with native 1M token context. Optimized for agent AI workloads on NVIDIA hardware.

Other OpenAI-compatible models served by vLLM may also work, but tool calling stability will vary.

## Known Limitations

- Thinking tokens can consume excessive output budget, sometimes truncating the actual response
- Sub-agent (Explore, etc.) quality is limited by the local model's capability
- Token counting uses `cl100k_base` tokenizer (GPT-4), which has ~5-10% variance from the actual model's tokenizer

## License

MIT

## Disclaimer

This is an experimental project. Claude Code CLI specifications and vLLM behavior may change at any time. Use at your own risk.
