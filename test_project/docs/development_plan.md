# 開発計画

## 1. プロジェクト概要
- 目的: ユーザーが収入・支出を入力し、月別の収支を可視化し、家計管理を支援するWebアプリ
- 対象ユーザー: 一般個人ユーザー
- 主な機能: 収支の CRUD、カテゴリ管理、フィルタリング・検索、月別サマリ・レポート（円グラフ・棒グラフ）

## 2. 使用言語とその理由
- **バックエンド**: Python 3.11 + FastAPI
  - 理由: 高速なAPIサーバー実装が容易、非同期処理が可能、豊富なミドルウェアと統合が豊富
- **フロントエンド**: TypeScript + Node.js (React)
  - 理由: JavaScript/TypeScriptはブラウザネイティブ、Node.jsでサーバーサイドも同じ言語体系でコード共有が容易、豊富なUIライブラリがある

## 3. フレームワーク・ライブラリとその理由
- **FastAPI**: API設計が宣言的で自動ドキュメント生成（OpenAPI）が可能、バリデーションが容易
- **SQLAlchemy**: ORM、データベース操作を抽象化、マイグレーションが容易
- **PostgreSQL**: 信頼性の高いリレーショナルDB、JSON型も扱える
- **Pydantic**: データモデル定義と検証
- **Jinja2**: FastAPI のためのテンプレートエンジン
- **React (TypeScript)**: UI コンポーネント実装、状態管理は React Hooks または Pinia
- **Chart.js / Recharts**: グラフ描画ライブラリ
- **Docker**: 開発・本番環境のコンテナ化
- **Docker Compose**: 複数コンテナ（backend, frontend, db）のオーケストレーション
- **GitHub Actions**: CI/CD パイプライン

## 4. プロジェクト構造（ディレクトリツリー）
```
kakeibo-app/
├─ backend/
│   ├─ app/
│   │   ├─ main.py                      # FastAPI エントリポイント
│   │   ├─ routers/
│   │   │   ├─ transactions.py          # 収支エンドポイント
│   │   │   └─ categories.py            # カテゴリ管理エンドポイント
│   │   ├─ models/
│   │   │   ├─ base.py                  # SQLAlchemy Base
│   │   │   ├─ transaction.py           # Transaction モデル
│   │   │   └─ category.py              # Category モデル
│   │   ├─ services/
│   │   │   ├─ transaction_service.py
│   │   │   └─ category_service.py
│   │   ├─ schemas/
│   │   │   ├─ transaction_schema.py
│   │   │   └─ category_schema.py
│   │   └─ core/
│   │       ├─ config.py                # 設定管理
│   │       └─ security.py              # 認証・認可（未実装）
│   ├─ alembic/                         # データベースマイグレーション
│   ├─ tests/                           # ユニットテスト
│   ├─ requirements.txt
│   └─ Dockerfile
├─ frontend/
│   ├─ src/
│   │   ├─ components/
│   │   │   ├─ Dashboard.tsx
│   │   │   ├─ TransactionList.tsx
│   │   │   ├─ TransactionForm.tsx
│   │   │   └─ CategorySelector.tsx
│   │   ├─ pages/
│   │   │   ├─ DashboardPage.tsx
│   │   │   ├─ TransactionsPage.tsx
│   │   │   └─ CategoryPage.tsx
│   │   ├─ hooks/
│   │   │   └─ useTransactions.ts
│   │   ├─ styles/
│   │   └─ App.tsx
│   ├─ public/
│   ├─ tests/
│   ├─ package.json
│   ├─ tsconfig.json
│   └─ Dockerfile
├─ docs/
│   ├─ PROJECT_KAKEIBO_APP.md
│   └─ development_plan.md
├─ docker-compose.yml
├─ .gitignore
└─ README.md
```

## 5. 実装ステップ（依存関係順）
1. 要件定義書の作成・承認（1日）
2. ディレクトリ構造の作成、Gitリポジトリ初期化（1日）
3. 開発環境構築（Docker/Docker‑Compose 設定）（2日）
4. データベース設計（ER図）と評価モデル作成（1日）
5. データベースマイグレーション設定（1日）
6. FastAPI の基本プロジェクト構築（main.py、settings.py）（1日）
7. データモデル（SQLAlchemy）実装（2日）
8. トランザクション（CRUD）API エンドポイント実装（3日）
9. カテゴリ管理機能実装（1日）
10. フロントエンドプロジェクト初期化（Node.js、React＋TypeScript）（1日）
11. 取引一覧画面実装（3日）
12. 取引入力・編集モーダル実装（2日）
13. グラフ画面実装（円グラフ・棒グラフ）（3日）
14. フィルタ機能実装（1日）
15. ユニットテスト・統合テスト実装（2日）
16. ローカルテスト実行・デバッグ（1日）
17. ドキュメント作成・コードレビュー（1日）
18. Docker イメージ構築・本番環境デプロイ（1日）

**合計工数（開発・テスト・デプロイ）): 約 28 人日**
※各タスクは概算で、リスク緩和や検証期間を含めています。

## 6. 検証ステップ
- 必要な機能（収支CRUD、カテゴリ選択、月別サマリ、グラフ表示）が正常に動作することをローカルで確認
- ユニットテストが全体のカバレッジ率 80% 以上になること
- Docker コンテナがビルド・起動でき、API エンドポイントが期待通りにレスポンスすること
- フロントエンドが主要ブラウザ（Chrome, Firefox, Safari, Edge）で問題なく描画されることを確認
- 実際にデータ入力・閲覧を行い、ユーザビリティをテスト（社内レビューまたはユーザーテスト）

以上が開発計画です。