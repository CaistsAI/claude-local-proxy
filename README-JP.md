# claude-local-proxy

[Claude Code](https://docs.anthropic.com/en/docs/claude-code) をローカルLLM（[vLLM](https://github.com/vllm-project/vllm)）で動かすためのプロキシサーバー。Anthropic APIなしで動作する。

[English](README.md)

## アーキテクチャ

```
Claude Code CLI ──[Claude API]──> claude-local-proxy ──[OpenAI API]──> vLLM + LLM
                                    (FastAPI)                          (Docker)
                                    port:8082                          port:8000
```

Claude APIとvLLMのOpenAI互換APIの間を双方向に変換し、Claude Codeを完全にローカル環境で実行できるようにする。

## 主な機能

- **Claude ↔ OpenAI API変換** — メッセージ、ツール定義、ストリーミングイベントの双方向変換
- **2つの動作モード** — Rewriteモード（フェーズ管理プロンプト）とPassthroughモード（Claude Codeの元プロンプト）
- **フェーズ管理（Rewrite）** — 計画→実装→検証のフェーズ別プロンプトとThinking Budget制御
- **Thinking（拡張思考）** — `reasoning_content` / `<think>`タグ処理、フェーズ別Budget（計画: 8K、実装: 2K、検証: 8K）
- **Thinking-onlyリトライ** — 空出力（Thinkingブロックのみ）を検出し、Thinkingを無効にして自動リトライ
- **Stall検出** — ツールコールなしのテキストのみ出力を検出し、自動リトライ
- **トークンInflation** — 水増ししたトークン数を報告し、Claude Codeのコンパクションを適切なタイミングで発動
- **Deferred Tool展開** — Claude Code v2.1.63+の遅延ツール読み込みに対してフルスキーマを注入
- **ツール安全機構** — プロキシ自殺防止、Git安全チェック、cdコマンドブロック、パラメータ自動補正
- **完了宣言検証（Rewrite）** — フェーズ完了宣言を検証してから遷移を許可
- **サンプリング制御** — モデル最適なサンプリングパラメータ（temperature, top_p, top_k）を注入
- **プレフィックスキャッシュ** — vLLMの`--enable-prefix-caching`と連携し、高速なTTFT（0.5〜1.4秒）を実現

## 前提条件

- Python 3.10+
- NVIDIA GPUサポート付きDocker
- 十分なメモリを持つNVIDIA GPU（DGX Spark 128GB統合メモリで動作確認済み）
- [Hugging Face](https://huggingface.co/) アカウントとアクセストークン（ゲートモデル用）
- [Claude Code CLI](https://docs.anthropic.com/en/docs/claude-code) がインストール済みであること

## クイックスタート

### 1. クローンと設定

```bash
git clone https://github.com/CaistsAI/claude-local-proxy.git
cd claude-local-proxy
```

モデル別envファイルをコピー（Qwen3.5-27B-FP8推奨）：

```bash
cp envs/qwen3.5-27b-fp8.env .env
```

または、テンプレートから`.env`を作成して編集：

```bash
cp .env.example .env
# .envを編集 — DEFAULT_VLLM_MODEL, VLLM_IMAGE, VLLM_EXTRA_ARGS 等を設定
```

### 2. vLLMバックエンドの起動

Hugging Faceトークンを設定（ゲートモデルの場合必要）：

```bash
export HF_TOKEN=your_huggingface_token
```

vLLMコンテナを起動：

```bash
docker compose up -d vllm
```

初回はモデルのダウンロードに時間がかかる。起動完了を待つ：

```bash
docker logs -f vllm-llm
# "Application startup complete" が表示されるまで待つ
```

バックエンドの動作確認：

```bash
curl http://localhost:8000/health
```

### 3. プロキシのセットアップ

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 4. プロキシの起動

```bash
python run.py
```

プロキシが `http://localhost:8082` で起動する。

### 5. Claude Codeの実行

付属のラッパースクリプトを使用：

```bash
scripts/claude-local.sh
```

または環境変数を手動で設定：

```bash
export ANTHROPIC_BASE_URL=http://localhost:8082
export CLAUDE_CODE_DISABLE_1M_CONTEXT=true
claude
```

## 設定

### プロキシ設定（`.env`）

| 変数 | デフォルト | 説明 |
|------|-----------|------|
| `HOST` | `0.0.0.0` | プロキシのリッスンアドレス |
| `PORT` | `8082` | プロキシのリッスンポート |
| `OPENAI_BASE_URL` | `http://localhost:8000/v1` | vLLMバックエンドURL |
| `DEFAULT_VLLM_MODEL` | — | vLLM上のモデル名（例: `Qwen/Qwen3.5-27B-FP8`） |
| `REQUEST_TIMEOUT` | `300.0` | リクエストタイムアウト秒数（Thinking有効時は600以上推奨） |
| `CONNECT_TIMEOUT` | `10.0` | 接続タイムアウト秒数 |
| `LOG_LEVEL` | `info` | ログレベル |
| `PASSTHROUGH_SYSTEM_PROMPT` | `false` | `true`: Claude Codeのプロンプトを維持、`false`: フェーズ別プロンプトに置換 |
| `ENABLE_THINKING` | `false` | 拡張思考を有効にする（モデルのサポートが必要） |
| `TOKEN_INFLATION` | `4` | コンパクション制御用トークン数倍率 |

### vLLM設定（`.env`、`docker-compose.yml`で使用）

| 変数 | デフォルト | 説明 |
|------|-----------|------|
| `VLLM_IMAGE` | `vllm/vllm-openai:latest` | vLLM Dockerイメージ |
| `VLLM_CMD_PREFIX` | — | コマンドプレフィックス（`vllm serve`エントリポイントのイメージでは空） |
| `VLLM_MAX_MODEL_LEN` | `200000` | 最大コンテキスト長 |
| `VLLM_GPU_MEM_UTIL` | `0.80` | GPUメモリ使用率 |
| `VLLM_MAX_NUM_SEQS` | `2` | 最大同時シーケンス数 |
| `VLLM_EXTRA_ARGS` | — | 追加のvLLM引数 |

> **注意:** `VLLM_MAX_NUM_SEQS=4` ではテスト時に原因不明の不具合が発生した。並列数を増やす場合は `8` を推奨する。

### Qwen3.5-27B-FP8 推奨設定

詳細は `envs/qwen3.5-27b-fp8.env` を参照。主要なvLLMフラグ：

```
--enforce-eager                    # 安定動作に必要
--language-model-only              # テキストのみ使用（ビジョンコンポーネントをスキップ）
--tool-call-parser qwen3_coder     # ツールコールパーサー
--reasoning-parser qwen3           # Thinkingタグパーサー
--enable-prefix-caching            # 高速TTFT
```

## 動作モード

### Rewriteモード（`PASSTHROUGH_SYSTEM_PROMPT=false`）

Claude Codeの61K文字のシステムプロンプトを、`app/prompts/phases/playbook.md`で定義された軽量なフェーズ別プロンプトに置き換える。計画→実装→検証のフェーズ管理で開発ワークフローを制御する。

用途：小型モデル（27Bクラス）、安定した開発出力、リトライの少なさ。

### Passthroughモード（`PASSTHROUGH_SYSTEM_PROMPT=true`）

Claude Codeの元のシステムプロンプトをそのまま維持する。プロキシは最小限の補正（Thinking指示、ワーキングディレクトリ指示）とThinking/リトライ処理のみを行う。

用途：大型モデル、Claude Codeの全機能（サブエージェント、コンパクション、自律的判断）の活用。

## プロジェクト構成

```
claude-local-proxy/
├── app/
│   ├── main.py                  # FastAPIアプリケーション
│   ├── config.py                # 環境変数ベースの設定管理
│   ├── pipeline.py              # パイプライン/フィルタパターンのオーケストレーション
│   ├── models/
│   │   ├── claude.py            # Claude APIスキーマ定義
│   │   └── openai.py            # OpenAI APIスキーマ定義
│   ├── routers/
│   │   └── messages.py          # ストリーミング処理、リトライロジック
│   ├── services/
│   │   ├── converter.py         # Claude ↔ OpenAI形式変換
│   │   └── vllm_client.py       # vLLMへの非同期HTTPクライアント
│   ├── filters/
│   │   ├── request.py           # リクエスト変換フィルタチェーン
│   │   ├── response.py          # レスポンス検証フィルタ
│   │   └── tool.py              # ツールコール安全チェック
│   ├── prompts/
│   │   ├── phase_config.py      # playbook.mdパーサー、フェーズ設定管理
│   │   ├── behavior_instructions.py  # 行動制御プロンプト
│   │   ├── phases/
│   │   │   └── playbook.md      # フェーズ定義（Markdown）
│   │   └── plugins/
│   │       ├── thinking_only_handler.py  # Thinking-onlyリトライ
│   │       ├── stall_detector.py         # Stall検出
│   │       ├── completion_verifier.py    # 完了宣言検証
│   │       └── git_safety.py             # Git安全チェック
│   └── tools/
│       └── tool_schemas.py      # Deferred Toolスキーマレジストリ
├── envs/
│   └── qwen3.5-27b-fp8.env     # モデル別envファイル
├── scripts/
│   └── claude-local.sh          # Claude Code起動ラッパー
├── docker-compose.yml           # vLLMコンテナ定義
├── run.py                       # プロキシ起動スクリプト
├── requirements.txt             # Python依存パッケージ
└── .env.example                 # 環境変数テンプレート
```

## テスト済みモデル

| モデル | パラメータ | ステータス | 備考 |
|--------|-----------|-----------|------|
| **Qwen3.5-27B-FP8** | 27B dense | 推奨 | SWE-bench 72.4、DGX Sparkで~7 tok/s、安定したツールコール |
| Qwen3-Coder-Next-FP8 | 80B MoE / 3B active | 非推奨 | エラーループ、ステップスキップ |
| Nemotron-3-Nano-30B-A3B-FP8 | 30B / 3B active | レガシー | エージェント能力に限界 |

## 既知の制限事項

- DGX Sparkでの生成速度は~7 tok/s — Thinkingが長い処理では数分の待ち時間が発生
- サブエージェントの品質はローカルモデルの能力に依存
- トークンカウントは`cl100k_base`トークナイザーを使用（モデルのトークナイザーとは近似値）
- Rewriteモードでは一部のClaude Code機能（サブエージェント、コンテキスト管理）が制限される

## 免責事項

**注意:** 本リポジトリは個人の実験的なプロジェクトであり、十分に検証されたものではありません。利用は自己責任でお願いします。

## ライセンス

MIT
