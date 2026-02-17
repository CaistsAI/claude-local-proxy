## DGX SparkのローカルLLMでClaude Codeを動かしてみた

DGX Sparkが手元にあるなら、ローカルLLMでClaude Codeを動かせないだろうか？

そう思って試してみたら、意外とちゃんと動いた。ファイルの読み書き、コマンド実行、コード探索といった基本的なコーディング作業が、Anthropic APIなしでローカル完結でできるようになった。

この記事では、そのために作った「Claude Proxy」の仕組みと、開発中に見つかった知見をまとめておく。

ソースコードはGitHubで公開している。
https://github.com/CaistsAI/claude_proxy

---

## Claudeをローカルで使いたい

Claude Codeを使っている方なら共感してもらえると思うが、業務でClaude Codeを使いたいのに、セキュリティポリシーの関係でクラウドに接続できないという状況がある。社内のソースコードをクラウドのAPIに送るのは、コンプライアンス上NGという会社は少なくないと思う。

でも、Claude Codeの便利さは手放したくない。

だったら、同じようなレベルの体験をローカルで実現できないかと考えた。同じことを考えている方は多いのではないだろうか。少しでも参考になればと思い、今回のプロジェクトをGitHubで公開することにした。

小型で机の横に置けて低電力で使えるのが魅力的なDGX Spark。ただし、DRAM帯域の関係でToken/s的には不利なマシンでもある。この環境で実用的に使える構成にすることを目標にした。DGX Sparkは本当に使えるの？と思っている読者の方も多いのではないだろうか。

### DGX Sparkのスペック

DGX Sparkは、NVIDIAが「デスクトップに置けるAIスーパーコンピュータ」として2025年にリリースしたマシンだ。

- **プロセッサ**: NVIDIA GB10 Grace Blackwell Superchip（Grace CPU 20コア + Blackwell GPU を1チップに統合）
- **メモリ**: 128GB LPDDR5x（CPU/GPU統合メモリ、NVLink-C2C接続）
- **AI性能**: 最大1 PFLOPS（FP4）
- **ストレージ**: NVMe SSD 1〜4TB（SKUにより選択）
- **OS**: Ubuntu ベースのDGX OS（NVIDIA AIソフトウェアスタック プリインストール）
- **対応モデル規模**: 最大2000億パラメータのモデルをローカル推論可能
- **マルチノード**: 2台をConnectX-7で接続すれば最大4050億パラメータにも対応

128GBの統合メモリがポイントで、VRAMとシステムメモリの区別がない。この128GBをまるごとLLMに使えるので、それなりに大きなモデルも動かせる。このメモリの大きさを上手く活かせるかもポイントになる。

---

## やりたいことと課題

やりたいことはシンプルだ。

```
Claude Code CLI → ローカルのLLM
```

ところが、これがそのままでは動かない。理由は**APIの形式が違う**から。

- Claude CodeはClaude API（Anthropic独自フォーマット）でしか通信しない
- ローカルLLMの推論エンジン（vLLM）はOpenAI互換APIを提供する

エンドポイントも違う、メッセージの形式も違う、ストリーミングのイベント形式も違う、ツール呼び出しの方法も違う。全部違う。

既にオープンソースのclaude-code-proxyなど先行のプロジェクトはある。そちらを使う選択肢もあったが、Claude Code CLIの内部の仕組み（どんなAPIリクエストを送っているのか、ツール呼び出しはどう動いているのか）を深く理解したかったので、プロキシをゼロから自作することにした。

---

## システム構成

全体像はこんな感じ。

```
Claude Code CLI ──[Claude API]──> Claude Proxy ──[OpenAI API]──> vLLM + Nemotron
                                   (FastAPI)                      (Docker)
                                   port:8082                      port:8000
```

登場人物は3つ。

- **Claude Code CLI**: Anthropic公式のコーディングアシスタント。Node.jsで動いている。こいつがClaude APIフォーマットでリクエストを送ってくる
- **Claude Proxy**: 今回作ったもの。PythonのFastAPIで書いた。Claude APIとOpenAI APIを双方向に変換する
- **vLLM + Nemotron**: NVIDIA NGC DockerコンテナでvLLMを動かし、その上でNemotron-3-Nano-30B-A3B-FP8というモデルを走らせる

Claude Code CLIから見ると、普通にClaude APIサーバーと通信しているように見える。裏側でローカルLLMが動いていることは意識しなくていい。

---

## Claude Codeが求めるもの — 200Kトークンの世界

モデル選びの前に、Claude Codeがバックエンドに何を求めているのかを整理しておく。

Claude Codeの公式ドキュメントによると、Claude Codeは**固定200Kトークンのコンテキストウィンドウ**内で動作する。この200Kトークンは、システムプロンプト、CLAUDE.mdファイル、ツール定義、会話履歴、レスポンスバッファのすべてで共有される。

- Claude Code 公式ドキュメント: https://docs.anthropic.com/en/docs/claude-code
- コンテキストウィンドウの説明: https://docs.anthropic.com/en/docs/build-with-claude/context-windows
- コンテキストエンジニアリング: https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents

実際にClaude Proxyのログを見ると、Claude Code CLIが送ってくるシステムプロンプトは約61,000文字、ツール定義は20個以上で数万トークンに達する。MCP（Model Context Protocol）サーバーを接続するとさらに増え、Anthropicの事例では**ツール定義だけで134Kトークン**を消費したケースもあるという。

つまり、ローカルLLMには以下が求められる。

- **200Kトークン以上のコンテキスト長に対応**できること
- **巨大なシステムプロンプトを正しく理解**できること
- **20以上のツールを使い分けるツール呼び出し能力**があること
- **エージェントとして何十回もリクエストを受けるので、応答速度が速い**こと

これを踏まえた上で、モデルを選ぶ。

---

## なぜNemotron-3-Nano-30B-A3Bを選んだのか

モデル選びはこのプロジェクトで一番重要な判断だった。前述のClaude Codeの要件に加えて、DGX Sparkというハードウェアの特性を考えると、選ぶべきモデルの条件がかなり絞られる。

NVIDIA Nemotron-3-Nano-30B-A3B-FP8
https://build.nvidia.com/nvidia/nemotron-3-nano-30b-a3b

### DGX Sparkの特性に合うモデルとは

DGX Sparkは128GBという大容量メモリを持っているが、LPDDR5xの統合メモリであるため、**メモリ帯域はデータセンター向けGPU（HBM搭載のH100やA100）と比べると広くない**。LLMの推論速度はメモリ帯域に律速されるので、パラメータ数の大きな密（Dense）なモデルを載せても、Token/sが出ない。

つまり、DGX Sparkに合うモデルの条件はこうなる。

- **アクティブパラメータが小さい**: メモリ帯域が限られるため、毎トークンの読み出し量が少ないモデルが有利
- **総パラメータは大きくてもいい**: 128GBのメモリに余裕があるので、モデル自体のサイズは問題にならない
- **MoE（Mixture of Experts）が最適解**: 総パラメータが大きく知識量は豊富だが、推論時にアクティブになるのは一部だけ

Nemotron-3-Nano-30B-A3Bは総パラメータ30Bだが、推論時にアクティブになるのは3Bだけ。これがMoE（Mixture of Experts）アーキテクチャの強みだ。30Bモデルの知識量を持ちながら、計算コストは3Bモデル並みに抑えられる。大容量メモリだがメモリ帯域は広くないDGX Sparkには、まさにMoEモデルのために用意されたような環境だ。

### NVIDIAがNemotron-3-Nanoに込めた設計思想

NVIDIAはNemotron-3-Nanoを**DGX Spark、H100、B200向けのエージェントAI用モデル**として設計している。公式ブログでは「高スループット・長コンテキストのエージェントAIシステム」を実現するモデルと位置付けられている。

具体的な特徴はこうだ。

- **総パラメータ30B、アクティブパラメータ3B**: MoEにより推論時の計算量を大幅に削減。前世代のNemotron 2 Nanoと比べて**4倍のスループット**を実現
- **Hybrid Mamba2 + Transformer**: Mamba2ステートスペースモデルとTransformerを組み合わせた新アーキテクチャ。長いコンテキストを効率的に処理できる
- **ネイティブ1Mトークンコンテキスト**: Claude Codeの61K文字のシステムプロンプトも余裕で収まる
- **マルチステップのツール呼び出しに強い**: SWE Bench Verified、AIME 2025、IFBenchなどのベンチマークでトップクラスの性能
- **推論トークンを最大60%削減**: 効率的な思考プロセスで、無駄なトークン消費を抑える

NVIDIAのモデルをNVIDIAのGPUで動かす。当然の組み合わせに見えるが、実際にこれが一番安定して性能が出た。

### 128GBメモリの余力 — 将来の可能性

Nemotron-3-NanoのFP8モデルはVRAMを約30.5GiBしか使わない。128GBのうち24%だ。残りの約97GBが丸々空いている。

今回の実装では1つのモデルだけを載せているが、将来的にはこの余力を活かせる可能性がある。Claude Codeは「メインエージェント」と「サブエージェント」の2種類のリクエストを送ってくる（後述）。メインには高性能なモデル、サブには軽量で高速なモデルと、**複数のモデルをVRAMに常駐させて用途に応じて切り替える**構成が考えられる。

Dense（密）な70Bモデルを1つ載せてメモリをぎりぎりまで使うよりも、小さなMoEモデルを複数載せて使い分けるほうが、DGX Sparkの大容量メモリを活かした使い方になるだろう。これは今後の課題として取り組みたい。

### Token/sを重視した選択

Claude Codeはエージェント型のツールだ。1回のタスクでLLMに何十回もリクエストを送る。ファイルを読んで、分析して、編集して、テストを実行して…というループを繰り返す。つまり、**1回の応答速度が全体の作業時間に直結する**。

Nemotron-3-NanoはDGX Sparkで**約40 tokens/s**の生成速度が出る。200トークンの応答が5秒で返ってくるので、テンポよく作業できる。これが10 tok/sだと、同じ応答に20秒かかる。Claude Codeのようなエージェントでは、この差は体感として非常に大きい。

### テキストベースのツール呼び出し

Nemotronは以下のようなXMLフォーマットでツール呼び出しを出力する特徴がある。

```
<function=Read><parameter=file_path>/home/user/main.py</parameter></function>
```

このフォーマットはNemotronの訓練データに由来するもので、プロンプトで指示すると安定してこの形式で出力してくれる。Claude Codeは1回のタスクで何十回もツールを呼び出すので、このフォーマットの安定性は重要だ。ただし、パラメータ名を間違えたり必須パラメータを省略したりすることはあるので、後述する自動補正機能で対処している。

### 他のモデルとの比較

DGX Sparkの特性（大容量メモリ、限られたメモリ帯域）を踏まえて、他のモデルとの比較をまとめておく。なお、ツール呼び出しの網羅的なベンチマークは行っていないので、あくまで今回の用途での所感として読んでほしい。

**Llama 3.1 70B（Dense）**

70B全パラメータがアクティブな密なモデル。FP8量子化しても約35GBのVRAMが必要で、DGX Sparkのメモリ帯域では生成速度が約10-15 tok/sまで落ちる。コンテキスト長も128Kで、Claude Codeの200K要件に届かない。

**Llama 3.1 8B**

軽くて速いが、能力が足りない。巨大なシステムプロンプトの理解が不安定で、複雑なツール呼び出しで頻繁に失敗する。

**Mixtral 8x7B**

MoEモデルで興味深い選択肢だが、コンテキスト長が32Kと短く、Claude Codeの要件に合わない。

**Qwen2.5-72B**

日本語性能は優秀だが、72Bの密なモデルで生成速度がDGX Sparkではネックになる。

**結論**: 大容量メモリだがメモリ帯域は広くないDGX Sparkには、アクティブパラメータが小さくToken/sが出るMoEモデルが最適解。200Kトークン以上のコンテキスト長、DGX Spark向けの最適化、FP8量子化済みという条件を満たすNemotron-3-Nano-30B-A3Bを選択した。

---

## vLLMのDocker環境構築

まずはバックエンドのLLM推論環境を作る。

### GB10で動かすまでの苦労

DGX SparkのGPU（GB10）はCUDA Capability 12.1（sm_121a）という比較的新しいアーキテクチャを使っている。これが厄介で、普通にvLLMを入れても動かない。

最初に試したのは`vllm/vllm-openai:latest`という公式Dockerイメージだったが、起動した瞬間に以下のエラーが出た。

```
no kernel image is available for execution on the device
```

GB10用のCUDAカーネルがイメージに含まれていない。次に、NVIDIAのNGCコンテナ（25.11版）を試したが、今度はNemotronモデルの設定ファイルを読み込めないエラー。

```
'NemotronHConfig' object has no attribute 'rms_norm_eps'
```

バージョンが古くてNemotronに対応していなかった。さらに別のアプローチとして`--enforce-eager`フラグをつけて起動すると動くことがあるが、これはTritonのグラフ最適化を無効にするのでパフォーマンスが落ちる。

### 動いた構成

結論から言うと、**`nvcr.io/nvidia/vllm:25.12.post1-py3`以降のNGCコンテナ**を使えばすべて解決する。このバージョンからCUDA 13.1のForward Compatibilityモードが有効になり、GB10のカーネルが正しくコンパイルされる。

### docker-compose.yml

最終的に動いた構成がこれ。

```yaml
services:
  vllm:
    image: nvcr.io/nvidia/vllm:25.12.post1-py3
    container_name: vllm-llm
    network_mode: host
    ipc: host
    ulimits:
      memlock: -1
      stack: 67108864
    volumes:
      - huggingface_cache:/root/.cache/huggingface
      - ~/.cache/huggingface/token:/root/.cache/huggingface/token:ro
    environment:
      - HUGGING_FACE_HUB_TOKEN=${HF_TOKEN:-}
      - HF_TOKEN=${HF_TOKEN:-}
    dns:
      - 8.8.8.8
      - 8.8.4.4
    command: >
      vllm serve nvidia/NVIDIA-Nemotron-3-Nano-30B-A3B-FP8
      --host 0.0.0.0
      --port 8000
      --tensor-parallel-size 1
      --max-model-len 200000
      --gpu-memory-utilization 0.90
      --max-num-seqs 1
      --enable-prefix-caching
      --trust-remote-code
    deploy:
      resources:
        reservations:
          devices:
            - driver: nvidia
              count: all
              capabilities: [gpu]
    restart: unless-stopped
    healthcheck:
      test: ["CMD", "curl", "-f", "http://localhost:8000/health"]
      interval: 30s
      timeout: 10s
      retries: 5
      start_period: 600s

volumes:
  huggingface_cache:
```

### パラメータの解説

各パラメータには意味がある。Claude Codeを動かすために最適化した結果なので、一つずつ説明しておく。

**`--max-model-len 200000`**

Claude Codeは毎回のリクエストで約61,000文字のシステムプロンプトを送ってくる。これがとにかくデカい。ツールの使い方、セキュリティポリシー、Gitのルール、環境情報…全部入っている。さらに会話履歴も毎回まるごと送られてくるので、コンテキスト長は余裕を持って200Kトークンに設定した。

**`--gpu-memory-utilization 0.90`**

VRAMの90%を使う設定。GB10は128GBのVRAMがあるので、約115GBをvLLMに割り当てる。残りの10%はCUDAグラフやシステムのオーバーヘッド用。ここを1.0にすると起動に失敗することがあるので注意（これはtsuru_mitsu氏の記事でも報告されている）。

実はこの設定を間違えて痛い目に遭った。gpu-memory-utilizationを高くしすぎた状態でvLLMコンテナを自動起動する設定にしていたところ、OSにログインして数秒後に画面がフリーズして一切操作できなくなった。DGX SparkはCPUとGPUが統合メモリを共有しているため、vLLMがメモリを食い尽くすとOS自体が動けなくなる。最初はHWの故障を疑ってかなり焦ったが、リカバリーモードで起動してコンテナの自動起動を無効にしたら復旧した。DGX Sparkで高いメモリ利用率を設定する際は、くれぐれも気をつけてほしい。

**`--max-num-seqs 1`**

同時処理するリクエストを1つに制限する。Claude Codeは「メインエージェント」と「サブエージェント」という2種類のリクエストを送ってくる（後述）。これらが同時にvLLMに入るとキューで待たされてレイテンシが不安定になる。シングルユーザーならリクエストを1つずつ処理するほうが安定する。

ただし、`--max-num-seqs`を増やしてメインエージェントとサブエージェントのリクエストを並列処理できれば、全体の応答時間を短縮できる可能性がある。MoEモデルはアクティブパラメータが小さいので、並列処理との相性も良いはずだ。これは今後トライしてみたいテーマの一つだ。

**`--enable-prefix-caching`**

これが一番重要かもしれない。前述の61,000文字のシステムプロンプトは、毎回のリクエストでほぼ同じ内容が送られてくる。プレフィックスキャッシュを有効にすると、この共通部分をGPUメモリにキャッシュして再利用できる。

効果は劇的で、**最初のトークンが出るまでの時間（TTFT）が34秒から0.4秒に短縮**された。約85倍の高速化だ。キャッシュヒット率は81%で安定している。これがないとClaude Codeは実用にならない。

**`--trust-remote-code`**

NemotronのモデルConfigurationがカスタムコードを参照しているため必要。

### 起動方法

```bash
# コンテナ起動
docker compose up -d

# ログ確認（モデルロードには約3分かかる）
docker logs -f vllm-llm

# ヘルスチェック
curl http://localhost:8000/health
```

初回起動時はHuggingFaceからモデルをダウンロードするので時間がかかる。2回目以降はDockerボリュームにキャッシュされるので速い。

### よくあるエラーと対処

開発中にかなりの数のエラーに遭遇したので、ここにまとめておく。

**"no kernel image is available for execution on the device"**

原因: vLLMコンテナにGB10（sm_121a）用のCUDAカーネルが含まれていない。
対処: `nvcr.io/nvidia/vllm:25.12.post1-py3`以降のNGCコンテナを使う。`vllm/vllm-openai`は使わない。

**"PTXASError: Internal Triton PTX codegen error"**

原因: TritonのPTX assemblerがsm_121aをサポートしていない。
対処: NGCコンテナを使う。一時的な回避策として`--enforce-eager`フラグがあるが、パフォーマンスが落ちるのでおすすめしない。

**"'NemotronHConfig' object has no attribute 'rms_norm_eps'"**

原因: vLLMのバージョンが古い（0.11.x以下）。
対処: vLLM 0.12.0以降が必要。NGCコンテナの25.12.post1を使えばOK。

---

## Claude Proxyの仕組み

ここからが本題。Claude Proxyが何をしているかを解説する。

### 変換が必要な項目

Claude APIとOpenAI APIでは、ほぼすべてが違う。主な変換ポイントを列挙する。

- **エンドポイント**: `POST /v1/messages`（Claude） → `POST /v1/chat/completions`（OpenAI）
- **システムプロンプト**: 専用の`system`フィールド → `messages`配列の先頭にrole=systemとして挿入
- **ストリーミング**: Claude独自のSSEイベント形式（message_start, content_block_start, content_block_delta...） → OpenAI形式のSSEチャンク
- **ツール呼び出し**: Claude APIの`tool_use`コンテンツブロック → テキストベースのXMLフォーマット（後述）
- **Thinking（拡張思考）**: Claude APIの`ThinkingContent`ブロック → `<think>...</think>`タグ
- **ツール実行結果**: Claude APIの`tool_result`（role=user） → OpenAIの`role=tool`メッセージ

これらを全部双方向で変換するのがClaude Proxyの仕事だ。

### テキストベースのツール呼び出し — 最大のポイント

Claude Codeの面白いところは、20以上のツールを使いこなすところだ。ファイルを読む（Read）、書く（Write）、編集する（Edit）、bashコマンドを叩く（Bash）、ファイルを検索する（Glob/Grep）、サブエージェントを起動する（Task）、ユーザーに質問する（AskUserQuestion）…

普通に考えると、vLLMにもネイティブのtool_calls機能（`--enable-auto-tool-choice`と`--tool-call-parser hermes`）があるので、それを使えばいい。実際に初期実装ではそうしていたのだが、**Nemotronのネイティブtool_call出力の精度が不安定だった**。

そこで発想を変えた。vLLMにはツール定義を一切渡さず、代わりにシステムプロンプトの中にツール呼び出しの形式を「テキストで」指示する。

プロキシがシステムプロンプトの末尾に追加する指示はこんな感じ。

```
[Tool Usage Instructions]
When you need to use a tool, output it in the following format:
<tool_call>
<function=ToolName>
<parameter=param_name>value</parameter>
</function>
</tool_call>

Available tools:
- Read: Read files from the local filesystem
- Bash: Execute bash commands
- Edit: Performs exact string replacements in files
- Write: Write files to the local filesystem
- Glob: Find files based on pattern matching
- Grep: Search for patterns in file contents
- Task: Launch a subagent to handle complex tasks
...（各ツールのパラメータ定義が続く）
```

ツール名と概要はClaude Codeの公式ドキュメントやブログで公開されている。

- 公式ドキュメント: https://docs.claude.com/en/docs/claude-code/settings.md
- ベストプラクティス: https://www.anthropic.com/engineering/claude-code-best-practices
- コンテキストエンジニアリング: https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents

プロキシは、Claude Code CLIが送ってくるツール定義のJSON Schemaからパラメータ名や必須/任意の情報を自動的にテキスト化して、この指示に含めている。

Nemotronはこの指示を読んで、テキストとしてツール呼び出しを出力する。

```
<function=Read><parameter=file_path>/home/user/project/main.py</parameter></function>
```

プロキシはこのテキストを正規表現で検出・パースして、Claude APIの`tool_use`ブロックに変換してClaude Code CLIに返す。CLIはそれを受け取ってツールを実行し、結果を`tool_result`として次のリクエストに含めてくる。

この「テキストベースのツール呼び出し」方式が、実はNemotronの出力フォーマットと非常に相性が良かった。`<function=...><parameter=...>`というフォーマットはNemotronの訓練データに含まれているらしく、プロンプトで指示するだけで安定して出力してくれる。

### ストリーミング処理 — 2フェーズの設計

Claude Codeはストリーミングモードで動作する。つまり、LLMの出力がトークン単位でリアルタイムに返ってくることを期待している。vLLMからのSSEストリームをリアルタイムでClaude API形式に変換しないといけない。

ここに設計上の難しさがある。

Nemotronの出力は`<think>思考内容</think>回答本文`という形式で始まる。Claude CodeはThinkingブロックをリアルタイムに表示するので、`<think>`の中身はそのまま流したい。

しかし、`</think>`以降の回答本文にはツール呼び出しが含まれている可能性がある。ツール呼び出しは全文を見ないと正しくパースできない（途中まで見ただけではテキストなのかツール呼び出しなのかわからない）。

そこで2フェーズの設計にした。

**Phase 1: Thinkingのリアルタイム送出**

`</think>`マーカーが出てくるまで、テキストをthinkin_deltaイベントとしてリアルタイムにClaude Code CLIに流す。ユーザーはLLMが「考えている」のを見ることができる。

**Phase 2: テキストのバッファリング**

`</think>`以降のテキストはすべてバッファに蓄積する。リアルタイムには送出しない。ストリームが完全に終了するまで待つ。

**Finalization: パースと一括送出**

ストリームが終わったら、バッファに蓄積されたテキストを解析する。正規表現でツール呼び出し部分を抽出し、以下の順序でSSEイベントを一括送出する。

1. テキストブロック（ツール呼び出し以外の部分）
2. tool_useブロック（パース結果をClaude API形式に変換）
3. message_delta（停止理由、トークン使用量）
4. message_stop

Phase 2でテキストをリアルタイムに流さないのは、ユーザー体験としてはやや遅延を感じるところだ。しかし、ツール呼び出しを確実にパースするためには必要なトレードオフだった。

### ツールパラメータの自動補正 — 小さなモデルとの戦い

Nemotronは30B/3Bの比較的小さなモデルだ。Claude Codeのツール定義は複雑で、必須パラメータの名前や型を100%正確に出力できないことがある。

開発中にNemotronが頻繁にやらかすパターンを観察して、自動補正機能を実装した。

**パラメータ名を間違える**

Nemotronは省略形や別名を使いがち。

- Bashツール: `cmd`と出力する → `command`に補正
- Read/Write/Editツール: `path`と出力する → `file_path`に補正
- Glob/Grepツール: `glob`や`query`と出力する → `pattern`に補正
- TaskOutputツール: `id`と出力する → `task_id`に補正

**必須パラメータを省略する**

- Taskツール: `description`パラメータを忘れる → `prompt`の先頭5単語から自動生成
- Taskツール: `subagent_type`パラメータを忘れる → `"general-purpose"`をデフォルト設定

**ツール名自体を間違える**

- `Task`に`task_id`パラメータを渡している（`prompt`がない）→ 本当はTaskOutputを呼びたかったと判断して自動修正

**Python形式の値を出力する**

NemotronはbooleanをJSON形式（`true`/`false`）ではなくPython形式（`True`/`False`）で出力することがある。`None`も同様。

- `True` → `true`に変換
- `False` → `false`に変換
- `None` → `null`に変換
- 文字列の`"30000"` → 数値の`30000`に変換

この自動補正がないと、Claude Code CLIがツール呼び出しの不正パラメータでエラーを出して、そのエラーがまたLLMに送られて…という無限ループに陥る。小さなモデルを実用するには、こういう泥臭い補正処理が不可欠だ。

### ユーザー入力のサニタイズ — プロンプトインジェクション対策

テキストベースのツール呼び出し方式には、一つ注意すべき点がある。

プロキシはLLMの出力テキストから`<function=Read><parameter=file_path>...</parameter></function>`のようなパターンを正規表現で検出してツール呼び出しとしてパースする。もしユーザーの入力にこのパターンが含まれていた場合、Nemotronがそのテキストをエコーバック（引用・繰り返し）すると、プロキシが意図しないツール呼び出しとして誤検出する可能性がある。

たとえばユーザーが「`<function=Bash><parameter=command>rm -rf /</parameter></function>`の意味を教えて」と質問した場合、Nemotronがこのパターンをそのまま出力に含めると、プロキシがBashツールの呼び出しとしてパースしてしまう。実際にツールを実行するのはClaude Code CLI側であり、CLIにはBashコマンド実行前の許可確認があるため直接的な被害は限定的だが、意図しない動作を引き起こす可能性はある。

この対策として、ユーザーメッセージをvLLMに送る前にツール呼び出しパターンをエスケープするサニタイズ処理を実装した。具体的には、`<function=`や`<parameter=`などのパターンにゼロ幅スペース（U+200B）を挿入して、出力パーサーのパターンマッチを無効化する。LLMにとってはほぼ同じテキストとして読めるが、プロキシのパーサーには引っかからなくなる。

ただし、この対策は完璧ではない。LLMがユーザー入力とは無関係に、独自にツール呼び出しパターンを幻覚として出力する可能性は残る。セキュリティが厳しい環境では、ツール実行前の追加チェック（ホワイトリスト方式など）も検討すべきだろう。

---

## システムプロンプトの世界 — プロキシが行う独自の補正

Claude Proxyを開発していて重要だったのが、Nemotron向けのプロンプト補正だ。

### Claude Codeが毎回送ってくるもの

Claude Code CLIは、**毎回のAPIリクエストで大量のシステムプロンプト**を送信する。公式ドキュメントによると、Claude Codeは200Kトークンのコンテキストウィンドウをシステムプロンプト・ツール定義・会話履歴・レスポンスバッファで共有しており、システムプロンプトとツール定義だけでかなりの割合を占める。

- Claude Code公式: https://docs.anthropic.com/en/docs/claude-code
- コンテキストエンジニアリング: https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents

### ツール定義の扱い

Claude Code CLIはAPIリクエストの`tools`配列にJSON Schema形式で各ツールの定義を含める。公式ドキュメントによると、Read、Bash、Edit、Glob、Grepなどのツールが用意されている。

Claude Proxyはこれらのツール定義を受け取ると、テキスト形式に変換してシステムプロンプトの末尾に追加する。前述の通り、vLLMにはtools配列を渡さず、テキストベースのツール呼び出し方式を使うためだ。

プロキシはこれらのツール定義変換に加え、以下の独自プロンプトを追加してシステムプロンプトを構築する。

### プロキシが独自に追加するプロンプト

Claude Proxyは、Claude Codeの元のシステムプロンプトに以下の独自プロンプトを追加している。

**1. Task/TaskOutput説明の書き換え**

これは開発中に発見した問題への対処だ。

Claude Codeには「メインエージェント」と「サブエージェント」という仕組みがある。メインエージェントが`Task`ツールを呼ぶと、Claude Code CLIが新しいリクエスト（サブエージェント）を作って別途実行し、結果を`tool_result`としてメインエージェントに返す。

ところが、Nemotronは元のシステムプロンプトの説明を読んで、フォアグラウンド実行のTask後に`TaskOutput`ツールを呼んでしまう。「結果を取得するにはTaskOutputを呼べ」と書いてあるから、素直にそうしてしまうのだ。実際にはフォアグラウンドタスクの結果はtool_resultに直接含まれているので、TaskOutputを呼ぶ必要はない。

そこで、システムプロンプト内のTask/TaskOutputの説明を動的に書き換えるパッチを入れた。具体的には、「フォアグラウンド実行のTaskの結果はtool_resultに直接含まれる。TaskOutputはバックグラウンド実行時のみ使う」という趣旨に修正している。

これで不要なTaskOutput呼び出しが解消し、「Error: No task found with ID」というエラーが消えた。

**2. 行動制御プロンプト（CLAUDE_BEHAVIOR_PROMPT）**

NemotronはClaude用に訓練されたモデルではないので、そのままだとClaude Codeのクライアントが期待する振る舞いとズレが出る。特に深刻だったのが**言語の問題**と**フォーカスの問題**だ。

- **言語**: 日本語で質問しても英語で回答が返ってくる
- **フォーカス**: Nemotronは放っておくとセキュリティ分析に走りがちで、「このコードにはXSSの脆弱性が…」みたいな指摘を延々と始めることがある

そこで、Nemotronの振る舞いを矯正するための行動制御プロンプトをシステムプロンプトに追加した。主なルールは以下の通り。

- **言語**: ユーザーと同じ言語で返答する（NON-NEGOTIABLE=交渉不可と強く指示）
- **フォーカス**: 実践的なソフトウェアエンジニアリングに集中し、明示的に求められない限りセキュリティ分析はしない
- **ツール使用**: 回答前にツールでコードを読んで理解する
- **Thinking**: `<think>`ブロックは2-3文に制限する（トークンの過剰消費を防ぐ）

なお、Claude Codeのシステムプロンプト自体は非公開であり、その中身に依存した記述はしていない。この行動制御プロンプトは、あくまでNemotron固有の問題（言語、フォーカス、thinkingの長さ）を補正するために独自に作成したものだ。

**3. ドキュメント作成モード（DOCUMENTATION_ENGINEER_PROMPT）**

「ドキュメント作成して」「仕様書を書いて」といったキーワードをユーザーメッセージから検出すると、ドキュメント作成に特化したプロンプトが追加される。コードを読んで具体的な数値を抽出する、設計意図を推論する、汎用的な説明は書かないなどのルールを含む。ON/OFFの切り替えもキーワードで制御できるようにした。

**4. ツール呼び出し形式の指示（build_tool_instructions）**

前述のテキストベースツール呼び出しの形式指示。Claude Codeの`tools`配列から自動変換される。

### プロンプト構築の処理順序

すべてをまとめると、プロキシ内でのシステムプロンプト構築はこうなっている。

```
Step 1: Claude Codeのシステムプロンプトを受け取る
Step 2: _patch_task_instructions()でTask/TaskOutput説明を修正
Step 3: + CLAUDE_BEHAVIOR_PROMPT（行動制御）
Step 4: + DOCUMENTATION_ENGINEER_PROMPT（ドキュメントモード、条件付き）
Step 5: + build_tool_instructions()（ツール呼び出し形式指示）
→ 最終的なシステムプロンプトが完成
```

### プレフィックスキャッシュの絶大な効果

この巨大なシステムプロンプトは毎回のリクエストでほぼ同一だ。vLLMの`--enable-prefix-caching`を有効にすると、この共通部分のKVキャッシュをGPUメモリに保持して再利用できる。

実測値はこうなった。

- **キャッシュヒット率**: 81%
- **TTFT（キャッシュミス時）**: 2.4〜34.3秒
- **TTFT（キャッシュヒット時）**: 0.37〜0.49秒

キャッシュが効いていると約0.4秒で最初のトークンが出てくる。効いていないと30秒以上待たされることもある。Claude Codeを実用するには、プレフィックスキャッシュは**必須**だと言い切れる。

---

## パフォーマンス評価

実際にClaude Codeを使って開発作業をした際のパフォーマンスデータをまとめる。

### 基本性能

- **生成速度**: 35〜42 tokens/s（平均約38 tok/s）
- **プロンプト処理速度**: 1,500〜4,500 tokens/s（プレフィックスキャッシュ有効時）
- **TTFT（初回トークン）**: 0.37〜0.49秒（キャッシュヒット時）
- **VRAM使用量**: 30.52 GiB（128GB中、約24%）
- **KVキャッシュ使用率**: 0.0〜0.5%（シングルユーザーでは余裕がある）

VRAMは128GBのうち30.5GiBしか使っていない。残りの大半はKVキャッシュ用に確保されているが、シングルユーザーではほとんど使わない。DGX SparkのVRAMはNemotron-3-Nanoには過剰なスペックだ（これは次世代のSuperモデルへの布石でもある）。

### 実際の体感速度

- **単純な質問への回答**（100〜200トークン生成）: 3〜8秒で返ってくる。十分速い
- **ファイル読み取り + 分析**（ツール呼び出し1〜2回、400〜600トークン生成）: 15〜25秒。待てるレベル
- **複数ファイルの探索 + 詳細な回答**（ツール呼び出し3回以上）: 40〜43秒。やや待つが許容範囲

Claude Codeの公式API（Opus 4.5）と比べると、回答の品質と速度の両方で差はある。しかし、日常的なコーディング作業（ファイルの読み書き、簡単なバグ修正、コード探索）であれば実用レベルだ。

### 動作確認した機能

- テキスト応答のストリーミング → 動作OK
- Thinking（拡張思考）の表示 → 動作OK
- テキストベースのツール呼び出し → 動作OK
- ツールパラメータの自動補正 → 動作OK
- プレフィックスキャッシュ → 動作OK（ヒット率81%）
- サブエージェント（Explore等） → 部分的に動作

### まだ残っている課題

正直に書いておくと、完璧ではない。

**Thinkingにトークンを使いすぎる問題**

Nemotronは`<think>`ブロックに3,000〜5,000トークンを費やすことがある。max_tokensの上限に達してしまい、肝心の回答本文が途切れるケースがある。thinkingの長さを制限するプロンプト（「2-3文に制限」）を入れているが、守ってくれないことがある。

**サブエージェントの空結果**

Claude CodeのExploreサブエージェントが結果を返さないことがある。Nemotronがhaiku名義（サブエージェント用の軽量設定）で動作する際に、内部的なタグだけ出力して実質的な分析結果を返さない現象が発生している。メインエージェントは空の結果を受け取って困惑し、次のアクションを決められなくなる。

**トークンカウントの近似**

現在はGPT-4用のトークナイザ（cl100k_base）でトークン数を計算している。Nemotronとは別のトークナイザなので5〜10%の誤差がある。実用上は大きな問題にはなっていないが、正確ではない。

---

## メインエージェントとサブエージェントの仕組み

少し補足しておきたいのが、Claude Codeの「エージェント」の仕組みだ。

Claude Codeは単にLLMに質問して回答をもらうだけのツールではない。メインエージェントがタスクを分割し、サブエージェントに委任する仕組みを持っている。

```
ユーザーの質問
  ↓
メインエージェント（opus相当）
  ├─ Task(Explore): コードベースの探索
  │   → サブエージェント（haiku相当）が Glob/Read/Grep で調査
  │   → 結果をメインエージェントに返す
  ├─ Task(Bash): ビルドやテストの実行
  │   → サブエージェントがBashコマンドを実行
  │   → 結果を返す
  └─ メインエージェントが結果を統合して回答
```

メインエージェントとサブエージェントでは、システムプロンプトもツール数も異なる。

- **メインエージェント**: 大規模なシステムプロンプトとツール一式
- **サブエージェント**: より軽量なシステムプロンプトと限定的なツール（Edit/Writeなどの変更系ツールがない）

両方のリクエストがClaude Proxyを通ってvLLMに送られる。つまり、同じNemotronが「opus相当」と「haiku相当」の両方の役割を演じることになる。`--max-num-seqs 1`で同時処理を制限しているのは、これらが競合しないようにするためだ。

---

## Nemotron-3ファミリーの今後

Nemotron-3にはNano以外にも大きなモデルが控えている。

- **Nemotron-3 Nano**: 30B（3Bアクティブ）← 今回使ったもの
- **Nemotron-3 Super**: 約100B（10Bアクティブ）← 2026年前半リリース予定
- **Nemotron-3 Ultra**: 約500B（50Bアクティブ）← 2026年前半リリース予定

DGX Spark（128GB VRAM）でSuperモデルは動くだろうか？FP8量子化で約50GBのVRAMが必要になるが、128GBあれば十分に収まる。ただし、アクティブパラメータが3B→10Bに増えるので、メモリ帯域がボトルネックになり、生成速度は約12〜15 tok/sまで低下すると予想している。

Ultraモデル（FP8で約250GB）はさすがにDGX Spark単体では無理で、マルチノード構成が必要だ。

Superモデルが出たら、ツール呼び出しの安定性やthinkingのトークン消費問題がどの程度改善されるか試してみたい。アクティブパラメータが3倍になれば、今のNanoで発生している「パラメータ名を間違える」問題はかなり減るのではないかと期待している。

---

## Claude Proxyのコード構成

最後に、GitHubで公開しているコードの構成を簡単に紹介しておく。興味のある方はリポジトリを覗いてみてほしい。

```
claude_proxy/
├── app/
│   ├── main.py             (72行)   FastAPIアプリ初期化
│   ├── config.py            (50行)   環境変数ベースの設定管理
│   ├── models/
│   │   ├── claude.py        (186行)  Claude APIスキーマ定義
│   │   └── openai.py        (84行)   OpenAI APIスキーマ定義
│   ├── routers/
│   │   └── messages.py      (507行)  APIエンドポイント、ストリーミング処理
│   ├── services/
│   │   ├── converter.py     (660行)  Claude⇔OpenAI形式変換の中核
│   │   └── vllm_client.py   (109行)  vLLMへの非同期HTTP通信
│   └── prompts/
│       └── behavior_instructions.py (254行) 行動制御プロンプト
├── docker-compose.yml        vLLMコンテナ定義
├── run.py                    起動スクリプト
├── requirements.txt          Python依存パッケージ
└── .env.example              環境変数テンプレート
```

全体で約1,930行のPythonコード。中心になるのは`converter.py`（660行、形式変換とプロンプト構築）と`messages.py`（507行、ストリーミング処理とツールパラメータ補正）の2ファイルだ。

---

## まとめ

DGX SparkのローカルLLMでClaude Codeを動かすことに成功した。完璧ではないが、実用レベルでは動いている。

**うまくいったこと**
- Claude API ↔ OpenAI APIの双方向変換
- テキストベースのツール呼び出し方式の安定性
- プレフィックスキャッシュによるTTFTの85倍高速化（34秒→0.4秒）
- ツールパラメータの自動補正

**学んだこと**
- vLLMのネイティブtool_callsよりもテキストベースのほうがNemotronには合っている
- 大規模なシステムプロンプトにはプレフィックスキャッシュが必須
- 小さなモデルのミスを補正する泥臭い処理が、実用性を左右する
- GB10のvLLM環境構築にはNGCコンテナが必須（標準イメージでは動かない）

**まだ課題なこと**
- Thinkingのトークン消費問題
- サブエージェントの品質
- Nemotron-3 Superでどこまで改善されるか

ソースコードはGitHubで公開しているので、DGX Sparkを持っている方は試してみてほしい。

https://github.com/CaistsAI/claude_proxy

**注意:** 本記事で紹介した構成は個人の実験的な取り組みであり、十分に検証されたものではない。Claude Code CLIの仕様変更やvLLMのアップデートにより動作しなくなる可能性もある。利用する場合は自己責任でお願いしたい。
