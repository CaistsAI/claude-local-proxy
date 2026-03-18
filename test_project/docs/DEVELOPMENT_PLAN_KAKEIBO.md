# 家計簿アプリ 開発計画

## 1. プロジェクト概要

### 1.1 プロジェクト名
**Kakeibo** - シンプル家計簿アプリ

### 1.2 目的
個人の収入・支出を記録し、月別の収支状況を可視化することで家計管理を支援する Web アプリケーション。

### 1.3 技術スタック

| 層 | 技術 | 選定理由 |
|----|------|----------|
| バックエンド | Python + FastAPI | 高速、アシンク対応、自動 API ドキュメント生成 |
| フロントエンド | Node.js + React | 豊富なエコシステム、コンポーネントベースの UI 構築 |
| データベース | SQLite | 軽量、サーバーレス、ローカル開発に最適 |
| グラフ | Chart.js | 軽量、シンプルな円グラフ・棒グラフ対応 |
| CSS | Tailwind CSS | 効率的なスタイリング、レスポンシブ対応 |

---

## 2. プロジェクト構造

```
test_project/
├── backend/                    # バックエンド（FastAPI）
│   ├── venv/                   # Python 仮想環境
│   ├── app/
│   │   ├── __init__.py
│   │   ├── main.py             # アプリケーションエントリーポイント
│   │   ├── config.py           # 設定管理
│   │   ├── database.py         # データベース接続
│   │   ├── models/             # データモデル
│   │   │   ├── __init__.py
│   │   │   ├── transaction.py  # 収支モデル
│   │   │   └── category.py     # カテゴリモデル
│   │   ├── schemas/            # Pydantic スキーマ
│   │   │   ├── __init__.py
│   │   │   ├── transaction.py
│   │   │   └── category.py
│   │   ├── routers/            # API ルータ
│   │   │   ├── __init__.py
│   │   │   ├── transactions.py
│   │   │   └── categories.py
│   │   ├── services/           # ビジネスロジック
│   │   │   ├── __init__.py
│   │   │   ├── transaction.py
│   │   │   └── summary.py
│   │   └── crud/               # データベース操作
│   │       ├── __init__.py
│   │       ├── transaction.py
│   │       └── category.py
│   ├── database.db             # SQLite データベース
│   ├── requirements.txt        # Python 依存ライブラリ
│   └── README.md
│
├── frontend/                   # フロントエンド（React）
│   ├── package.json
│   ├── package-lock.json
│   ├── src/
│   │   ├── index.html          # HTML エントリーポイント
│   │   ├── main.jsx            # React エントリーポイント
│   │   ├── App.jsx             # メインコンポーネント
│   │   ├── api/                # API 通信
│   │   │   ├── client.js       # API クライアント
│   │   │   ├── transactions.js
│   │   │   └── categories.js
│   │   ├── components/         # UI コンポーネント
│   │   │   ├── Header.jsx
│   │   │   ├── MonthSelector.jsx
│   │   │   ├── SummaryCards.jsx
│   │   │   ├── CategoryChart.jsx
│   │   │   ├── MonthlyTrendChart.jsx
│   │   │   ├── TransactionList.jsx
│   │   │   ├── TransactionForm.jsx
│   │   │   └── FilterBar.jsx
│   │   ├── hooks/              # カスタムフック
│   │   │   ├── useTransactions.js
│   │   │   └── useCategories.js
│   │   ├── styles/             # スタイル
│   │   │   └── globals.css
│   │   └── utils/              # ユーティリティ
│   │       └── currency.js
│   ├── vite.config.js          # Vite 設定
│   └── tailwind.config.js      # Tailwind 設定
│
├── docs/                       # ドキュメント
│   ├── PROJECT_KAKEIBO_APP.md  # 仕様書
│   └── DEVELOPMENT_PLAN_KAKEIBO.md  # 本開発計画
│
└── README.md                   # プロジェクト全体 README
```

---

## 3. 実装ステップ（依存関係順）

### ステップ 1: バックエンド環境構築（約 5 分）

**タスク:**
1. `backend/` ディレクトリ作成
2. Python 仮想環境（venv）構築
3. 依存ライブラリインストール（FastAPI, Uvicorn, SQLAlchemy, Pydantic など）
4. `requirements.txt` 作成

**出力:**
- 動作する Python 仮想環境
- インストール済み依存ライブラリ

---

### ステップ 2: バックエンド - データモデル・スキーマ（約 10 分）

**タスク:**
1. `database.py` - SQLite 接続設定
2. `models/transaction.py` - 収支テーブル定義
3. `models/category.py` - カテゴリテーブル定義
4. `schemas/transaction.py` - Pydantic スキーマ
5. `schemas/category.py` - Pydantic スキーマ
6. デフォルトカテゴリデータの初期化ロジック

**出力:**
- データベーススキーマ
- デフォルトカテゴリ（支出 11 種、収入 4 種）

---

### ステップ 3: バックエンド - CRUD 操作（約 10 分）

**タスク:**
1. `crud/transaction.py` - 収支の CRUD 関数
2. `crud/category.py` - カテゴリの CRUD 関数
3. 月別サマリの計算ロジック
4. カテゴリ別集計の計算ロジック

**出力:**
- 収支・カテゴリの CRUD 関数
- 集計・サマリの計算ロジック

---

### ステップ 4: バックエンド - API ルータ（約 10 分）

**タスク:**
1. `routers/transactions.py` - 収支 API エンドポイント
   - `GET /api/transactions` - 一覧取得（フィルタ対応）
   - `POST /api/transactions` - 新規登録
   - `PUT /api/transactions/{id}` - 編集
   - `DELETE /api/transactions/{id}` - 削除
2. `routers/categories.py` - カテゴリ API エンドポイント
   - `GET /api/categories` - カテゴリ一覧取得
3. `main.py` - アプリケーションエントリーポイント、CORS 設定

**出力:**
- 動作する REST API（ポート 8001）
- 自動生成される Swagger UI

---

### ステップ 5: フロントエンド環境構築（約 5 分）

**タスク:**
1. `frontend/` ディレクトリ作成
2. Vite + React プロジェクト生成
3. 依存ライブラリインストール（axios, chart.js, react-chartjs-2, tailwindcss など）
4. Tailwind CSS 設定

**出力:**
- 動作する開発サーバー（ポート 3000）
- Tailwind CSS 環境

---

### ステップ 6: フロントエンド - API クライアント（約 5 分）

**タスク:**
1. `api/client.js` - Axios インスタンス設定
2. `api/transactions.js` - 収支 API 呼び出し関数
3. `api/categories.js` - カテゴリ API 呼び出し関数

**出力:**
- バックエンドと通信可能な API クライアント

---

### ステップ 7: フロントエンド - カスタムフック（約 5 分）

**タスク:**
1. `hooks/useTransactions.js` - 収支データの状態管理
2. `hooks/useCategories.js` - カテゴリデータの状態管理

**出力:**
- リアクティブなデータ管理フック

---

### ステップ 8: フロントエンド - UI コンポーネント（約 20 分）

**タスク:**
1. `Header.jsx` - アプリヘッダー、年月セレクター
2. `MonthSelector.jsx` - 年月選択コンポーネント
3. `SummaryCards.jsx` - 収入・支出・差額カード
4. `CategoryChart.jsx` - カテゴリ別円グラフ（Chart.js）
5. `MonthlyTrendChart.jsx` - 月別推移棒グラフ（Chart.js）
6. `TransactionList.jsx` - 収支一覧テーブル
7. `TransactionForm.jsx` - 収支登録/編集フォーム（モーダル）
8. `FilterBar.jsx` - フィルタコンポーネント

**出力:**
- 全ての UI コンポーネント

---

### ステップ 9: フロントエンド - メインアプリケーション（約 10 分）

**タスク:**
1. `App.jsx` - コンポーネント統合、状態管理
2. `main.jsx` - React マウント
3. `index.html` - HTML 構造
4. 日本語フォント設定

**出力:**
- 完成したフロントエンドアプリケーション

---

### ステップ 10: 統合テスト・調整（約 10 分）

**タスク:**
1. バックエンド起動テスト（ポート 8001）
2. フロントエンド起動テスト（ポート 3000）
3. 全機能の動作確認
4. 日本語表示の確認
5. グラフ表示の確認

**出力:**
- 動作確認済みの完全なアプリケーション

---

## 4. 実施時間見積もり

| フェーズ | 内容 | 見積もり時間 |
|----------|------|--------------|
| 環境構築 | バックエンド・フロントエンドの環境構築 | 10 分 |
| バックエンド | データモデル、CRUD、API | 30 分 |
| フロントエンド | API クライアント、フック、コンポーネント | 40 分 |
| 統合・テスト | 動作確認、調整 | 10 分 |
| **合計** | | **約 90 分** |

---

## 5. 検証ステップ

### 5.1 バックエンド検証

1. **起動テスト**
   ```bash
   cd backend
   venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 8001 --reload
   ```
   - サーバーがポート 8001 で起動すること
   - Swagger UI が `http://localhost:8001/docs` で表示されること

2. **API テスト**
   - `GET /api/categories` - デフォルトカテゴリが返ること
   - `POST /api/transactions` - 収支が登録できること
   - `GET /api/transactions` - 登録した収支が返ること
   - `PUT /api/transactions/{id}` - 収支が編集できること
   - `DELETE /api/transactions/{id}` - 収支が削除できること

### 5.2 フロントエンド検証

1. **起動テスト**
   ```bash
   cd frontend
   npm run dev
   ```
   - サーバーがポート 3000 で起動すること
   - ブラウザで `http://localhost:3000` にアクセスできること

2. **機能検証**
   - [ ] 月別サマリ（収入・支出・差額）が表示される
   - [ ] カテゴリ別円グラフが表示される
   - [ ] 月別推移棒グラフが表示される
   - [ ] 収支一覧が表示される
   - [ ] 新規収支が登録できる
   - [ ] 既存収支を編集できる
   - [ ] 収支を削除できる（確認ダイアログ付き）
   - [ ] 年月フィルタで表示が切り替わる
   - [ ] カテゴリフィルタで表示が切り替わる
   - [ ] 収入/支出フィルタで表示が切り替わる
   - [ ] 日本語が正しく表示される

---

## 6. 依存ライブラリ一覧

### バックエンド（requirements.txt）

```
fastapi==0.109.0
uvicorn[standard]==0.27.0
sqlalchemy==2.0.25
pydantic==2.5.3
python-multipart==0.0.6
```

### フロントエンド（package.json）

```json
{
  "dependencies": {
    "react": "^18.2.0",
    "react-dom": "^18.2.0",
    "axios": "^1.6.5",
    "chart.js": "^4.4.1",
    "react-chartjs-2": "^5.2.0"
  },
  "devDependencies": {
    "@vitejs/plugin-react": "^4.2.1",
    "autoprefixer": "^10.4.18",
    "postcss": "^8.4.35",
    "tailwindcss": "^3.4.1",
    "vite": "^5.1.4"
  }
}
```

---

## 7. 注意事項

1. **データベース**: SQLite を使用するため、`backend/database.db` が自動的に作成されます。
2. **デフォルトカテゴリ**: アプリ初回起動時にデフォルトカテゴリが自動登録されます。
3. **CORS**: フロントエンドからのアクセスを許可するため、CORS 設定が必要です。
4. **日本語フォント**: 日本語正表示のため、システムフォントまたは Google Fonts の使用を検討します。

---

## 8. 成功基準

1. [ ] 収支の登録・編集・削除ができる
2. [ ] 月別の収支一覧が表示される
3. [ ] 月別サマリ（収入・支出・差額）が表示される
4. [ ] カテゴリ別支出が円グラフで表示される
5. [ ] 月別推移が棒グラフで表示される
6. [ ] 日本語が正しく表示される
