# test_project 家計簿アプリ - コード品質評価

**評価日:** 2026-03-01
**使用モデル:** Qwen3.5-27B-FP8 (vLLM, claude-local-proxy経由)
**モード:** passthrough_system_prompt=false (rewrite mode)

## 総合評価: 良好 - 仕様を満たした完成品

---

## プロジェクト構造

```
test_project/
├── backend/          FastAPI + SQLAlchemy + Pydantic
│   ├── app/
│   │   ├── main.py         (FastAPI初期化, CORS, ルーター登録)
│   │   ├── config.py       (Pydantic Settings)
│   │   ├── database.py     (SQLAlchemy セッション管理)
│   │   ├── models/         (Transaction, Category)
│   │   ├── schemas/        (Pydantic バリデーション)
│   │   ├── routers/        (transactions, categories, statistics)
│   │   └── services/       (ビジネスロジック)
│   └── requirements.txt
├── frontend/         React 18 + Vite 5 + Tailwind CSS 3 + Chart.js 4
│   ├── src/
│   │   ├── api/            (Axios クライアント)
│   │   ├── components/     (7コンポーネント)
│   │   ├── pages/          (Dashboard)
│   │   └── hooks/          (3カスタムフック)
│   ├── package.json
│   ├── vite.config.js
│   └── tailwind.config.js
└── database.db       SQLite
```

**合計:** Python/JSXファイル 28個

## 技術スタック

### Backend
| 技術 | バージョン | 用途 |
|------|-----------|------|
| FastAPI | 0.109.0 | Webフレームワーク |
| SQLAlchemy | 2.0.25 | ORM |
| Pydantic | 2.5.3 | バリデーション |
| Uvicorn | 0.27.0 | ASGIサーバー |

### Frontend
| 技術 | バージョン | 用途 |
|------|-----------|------|
| React | 18.2.0 | UIフレームワーク |
| Vite | 5.0.0 | ビルドツール |
| Tailwind CSS | 3.4.0 | スタイリング |
| Chart.js | 4.4.0 | グラフ描画 |
| Axios | 1.6.0 | HTTP通信 |
| date-fns | 3.0.0 | 日付処理 |

## 仕様充足度

| # | 要件 | 状態 |
|---|------|------|
| 1 | 収支の登録・編集・削除ができる | 完了 |
| 2 | 月別の収支一覧が表示される | 完了 |
| 3 | 月別サマリ（収入・支出・差額）が表示される | 完了 |
| 4 | カテゴリ別支出が円グラフで表示される | 完了 |
| 5 | 月別推移が棒グラフで表示される | 完了 |
| 6 | 日本語が正しく表示される | 完了 |

## APIエンドポイント

### Transactions (`/api/transactions`)
- `GET /` - 取引一覧（year, month, category_id, type_filterでフィルタリング）
- `POST /` - 新規登録
- `GET /{id}` - 個別取得
- `PUT /{id}` - 更新
- `DELETE /{id}` - 削除

### Categories (`/api/categories`)
- `GET /` - カテゴリ一覧（type_filterオプション）
- `GET /income` - 収入カテゴリ
- `GET /expense` - 支出カテゴリ
- `GET /{id}` - 個別取得
- デフォルトカテゴリ自動初期化（支出11種 + 収入4種）

### Statistics (`/api/statistics`)
- `GET /monthly/{year}/{month}` - 月別サマリ
- `GET /category/{year}/{month}` - カテゴリ別内訳
- `GET /trend/{year}/{month}` - 過去6ヶ月推移

## 良い点

- MVC/サービス層の適切な分離（models → schemas → routers → services）
- Pydanticによるリクエスト/レスポンスバリデーション
- SQLAlchemy ORMによるリレーション定義（Foreign Key, One-to-Many）
- デフォルトカテゴリの冪等初期化（食費、日用品、交通費など15種）
- React カスタムフックによるデータフェッチ（useTransactions, useCategories, useStatistics）
- 日本語ロケール対応（date-fns ja, Noto Sans JP, JPY通貨フォーマット）
- レスポンシブデザイン（Tailwind CSS）
- 適切なエラーハンドリング（HTTPException, フォームバリデーション）
- コンポーネント分割と再利用性

## 改善点（軽微）

| # | 項目 | 重要度 | 詳細 |
|---|------|--------|------|
| 1 | テストなし | 中 | unit/integration/componentテストが存在しない |
| 2 | CRUD後の自動リフレッシュなし | 中 | 登録・更新・削除後に手動再読み込みが必要 |
| 3 | エラー表示が `alert()` のみ | 低 | トースト通知等への改善余地 |
| 4 | CORS/DATABASE_URLがハードコード | 低 | 環境変数での切り替えが未対応 |
| 5 | database.dbがプロジェクトルートにある | 低 | backend/配下が適切 |
| 6 | TypeScript未使用 | 低 | 型安全性の改善余地 |

## 結論

ローカルLLM（Qwen3.5-27B-FP8、27Bパラメータ）で構築した成果物として十分な完成度。
アーキテクチャが整理されており、全仕様を満たしている。

### プロキシの貢献

以下のプロキシ機能が開発を支援した:

- **フェーズ検出 + thinking_budget**: 実装フェーズでは2Kトークン、計画・検証フェーズでは8Kトークンに制限し、生成速度を最適化
- **stall_detect**: テキストのみの応答（ツールコールなし）を検出し、自動リトライで停滞を回避
- **fix_cd_paths**: cd コマンドに cd-back を付加し、LLMのディレクトリ認識ずれを防止
- **トークンinflation**: messages部分のみ4倍報告し、適切なタイミングでコンパクションを発動
- **コンパクション時thinking無効化**: 要約応答がthinkingブロックに吸収されるバグを修正
- **patch_task_instructions**: Task/TaskOutputの不要な二重呼び出しを抑制
