# Proxy フィルタ処理一覧

Claude Code → vLLM 間のプロキシで実行されるフィルタの一覧。
`passthrough` は Claude Code のプロンプトをそのまま使うモード、`rewrite` はローカル LLM 向けにプロンプトを置換・補正するモード。

## エントリポイント (`create_message`)

| 処理 | 説明 | 必要な理由 | PT | RW |
|------|------|-----------|:--:|:--:|
| Haiku 即時空レスポンス | suggestion/haiku リクエストを vLLM に送らず即座に空レスポンスを返却 | ローカル LLM は suggestion モードを理解できず、ツールコールを生成してしまう。vLLM へのリクエスト自体を省くことでトークン浪費とゴミ蓄積を防止 | o | o |

## Request Filters（Claude → OpenAI 変換）

| フィルタ | 説明 | 必要な理由 | PT | RW |
|---------|------|-----------|:--:|:--:|
| `extract_system_prompt` | Claude の system を抽出 | OpenAI 形式への変換に必須 | o | o |
| `cache_working_dir` | 作業ディレクトリをキャッシュ | ツールフィルタ（cd 補正、パスガード等）が参照 | o | o |
| `detect_model_type` | haiku かどうか判定 | thinking 無効化等の分岐に使用 | o | o |
| `build_phase_prompt` | フェーズ別のシステムプロンプトに置換 | ローカル LLM の能力に合わせた指示を注入。Claude Code 標準のプロンプトではローカル LLM が正しく動作しない | - | o |
| `patch_task_instructions` | Task/TaskOutput の説明を書き換え | ローカル LLM が Task 実行後に不要な TaskOutput を呼ぶ問題を防止 | o | o |
| `convert_messages` | Claude メッセージ → OpenAI 形式に変換 | vLLM は OpenAI 形式のみ受付 | o | o |
| `convert_tools` | Claude ツール定義 → OpenAI 形式に変換 | vLLM は OpenAI 形式のみ受付 | o | o |
| `map_model` | モデル名を vLLM のモデル名にマッピング | Claude Code が送る `claude-*` モデル名を実際の vLLM モデル名に変換 | o | o |
| `detect_compaction` | compaction リクエストか判定 | compaction 時に thinking 無効化・レスポンスチェックスキップで効率化 | - | o |
| `apply_thinking_config` | thinking 有効/無効の設定 | compaction 時の無駄な thinking 生成を抑制 | o | o |
| `apply_sampling_params` | temperature/top_p/top_k の設定 | ローカル LLM 向けの最適なサンプリングパラメータを適用 | o | o |

### 無効化済み（関数は残存）

| フィルタ | 説明 | 無効化理由 |
|---------|------|-----------|
| `filter_suggestion_tools` | 履歴中の suggestion ゴミを除去対象としてマーク | Haiku 即時空レスポンスにより今後はゴミが蓄積しないため不要 |
| `apply_haiku_limits` | haiku の max_tokens 制限 & ツール削除 | Haiku 即時空レスポンスにより haiku リクエストは vLLM に到達しないため不要 |

## Tool Filters（ツールコール加工・ブロック）

| フィルタ | 説明 | 必要な理由 | PT | RW |
|---------|------|-----------|:--:|:--:|
| `fix_tool_params` | パラメータ補正・ツール名修正 | ローカル LLM が不正なパラメータ名やツール名を出す問題を補正 | - | o |
| `block_proxy_kill` | プロキシプロセスを kill するコマンドをブロック | LLM がプロキシ自体を停止してしまうのを防止 | o | o |
| `fix_cd_paths` | cd コマンドに cd-back を追加 | LLM が cd で移動した後に戻り忘れ、CWD の認識がずれるのを防止。`cd dir && rest; cd ..` の形にして LLM に「戻った」と認識させる | o | o |
| `path_guard_check` | 作業ディレクトリ外への Write/Edit をブロック | LLM が意図しないパスにファイルを書き込むのを防止 | o | o |
| `git_safety_check` | 危険な git コマンドをブロック | `git push --force` 等の破壊的操作を防止 | o | o |

## Response Filters（レスポンス検証・リトライ）

| フィルタ | 説明 | 必要な理由 | PT | RW |
|---------|------|-----------|:--:|:--:|
| `thinking_only_retry` | thinking のみでテキスト/ツールなし → リトライ | ローカル LLM が thinking だけ出してテキストやツールコールを出さない場合にリトライして回復 | - | o |
| `completion_verify` | 応答の品質チェック → 不合格ならリトライ | ローカル LLM の応答品質が低い場合にリトライで品質を担保 | - | o |

## stream_response 内のインライン処理

| 処理 | 説明 | 必要な理由 | PT | RW |
|------|------|-----------|:--:|:--:|
| フェーズ検出 | メッセージからフェーズ判定 | rewrite モードのフェーズ別プロンプト・チェックに必要 | - | o |
| compaction 検出 | compaction リクエスト判定 | レスポンスチェックのスキップ判定に必要 | - | o |
| トークン数インフレーション | 報告トークン数を膨らませ compaction を早期発動 | ローカル LLM のコンテキスト上限（200K）に達する前に Claude Code の compaction を発動させる | o | o |

## 凡例

- **PT**: passthrough モード
- **RW**: rewrite モード
- **o**: 有効 / **-**: 無効
