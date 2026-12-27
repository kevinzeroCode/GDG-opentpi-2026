# CLAUDE.md — QuantDashboard AI

> 這份是兩人共用的專案記憶，Claude Code 打開這個 repo 會自動讀取。專案規則和約定都寫在這裡；個人偏好寫在 `CLAUDE.local.md`（不 commit）。
> 改了約定就改這份檔案，透過 PR 讓對方知道。

## 本週目標（12/21–12/27）

**把 ETL 排程搬到獨立的 worker 容器、後端所有對外呼叫改經 DigiRunner（A），並讓後端改認 Firebase 登入身分、自選股依使用者分開存放（B）。**

- 路線圖：`distributed-roadmap.md` v0.3（E1、E2）
- 追蹤：issues #7–#16；下週：#17（DigiRunner 當前端入口）
- **任務細節以 GitHub issue 為準**，這份檔案只放規則與約定；進度看 issue 的勾選框，不要在這裡記進度。

## 開始一個任務的流程（給 Claude）

使用者說「做 #N」時，依序：

1. `gh issue view N` 讀完整需求、驗收條件與依賴；依賴的 issue 還沒合併就先告訴使用者，不要硬做。
2. 確認這張 issue 屬於使用者負責的那一欄（見「本週分工」），不是的話先問。
3. 從最新的 `dev` 開分支：`git fetch && git switch -c feat/<N>-<簡短名稱> origin/dev`（或依下方 worktree 規則開 worktree）。
4. 只改這張 issue 需要的檔案；碰到對方負責的檔案先停下來問。
5. 依驗收條件補測試，跑 `pytest`（後端）或 `npm run build`（前端），全過才算完成。
6. 開 PR 到 `dev`，描述寫 `Closes #N` 與驗證方式，請另一個人 review。
7. 在 issue 上勾選完成的項目。

## 平行開發：多個 session ＋ git worktree

同一個人可以同時開 2 個 Claude Code session 做彼此獨立的 issue，每個 session 用自己的 worktree，避免互相改到檔案。

```bash
# 在 repo 旁邊開一個 worktree（以 #14 為例）
git fetch
git worktree add ../GDG-opentpi-2026-14 -b feat/14-frontend-token origin/dev
cd ../GDG-opentpi-2026-14 && claude
# 做完、PR 合併後清掉
git worktree remove ../GDG-opentpi-2026-14
```

**可以平行的組合**（其餘請依序做）：

| 人 | 先做 | 完成後可同時開 |
|---|---|---|
| A | #8 事件工具 | #9 worker、#10 的 ETL 事件部分；#10 的 DigiRunner 出口部分不依賴 #8，一開始就能另開 session 做 |
| B | #12 Firebase token 驗證 | #13 watchlist API、#15 遷移腳本；#14 前端照「認證」約定寫，一開始就能另開 session 做 |

**worktree 注意事項**
- 每個 worktree 要各自安裝依賴（`npm install`、Python venv），它們不共用 `node_modules`。
- `docker compose` 同時只跑一套（埠 8000、postgres、redis 會衝突）；要同時跑就加 `-p <名稱>` 並改對外埠。
- 兩個 worktree 都要改共用檔案（`config.py`、`requirements.txt`）時，先合併一個，另一個 rebase 後再繼續。
- 一個人最多同時 2 個 session，否則 review 跟不上。

## 專案結構

- `src/`：前端，React 19 + Vite 6。登入用 Firebase Auth（`src/hooks/useAuth.js`、`src/firebase.js`）
- `data-platform/app/`：後端，FastAPI
  - `routers/`：`auth`、`stock`、`ai`、`watchlist`、`etl`、`financial`、`chips`
  - `services/`：`db_service.py`（asyncpg、建表）、`cache_service.py`（Redis，`get_redis()`）、`etl_service.py`、`chips_service.py`、`financial_service.py`、`finmind_client.py`、`twse_service.py`、`dify_service.py`
- `data-platform/docker-compose.yml`：postgres、redis、data-platform（本週新增 worker）
- `docker-compose.yml`（根目錄）：frontend、nginx、certbot、digirunner
- `.github/workflows/`：`ci.yml`、`security.yml`
- `deploy/gcp/`：正式機（GCP VM + k3s）的部署腳本。啟用自動部署後，主機每 5 分鐘檢查 `main` 並部署新版本

## 常用指令

```bash
# 前端
npm install && npm run dev        # http://localhost:5173
npm run build                     # CI 會跑這個

# 後端（在 data-platform/）
docker compose up                 # postgres + redis + api（+ worker）
pip install -r requirements.txt -r requirements-dev.txt
pytest                            # pyproject.toml 已設 asyncio_mode=auto、testpaths=tests
```

## 本週分工與檔案所有權

改到對方負責的檔案前，先在 issue 或群組講一聲。

| 人 | 範圍 | 負責的檔案 |
|---|---|---|
| A（待定） | E2：ETL 移到 worker、對外呼叫改經 DigiRunner（#8–#11） | `app/main.py`、`app/routers/etl.py`、`app/worker.py`（新）、`app/services/events.py`（新）、`app/services/etl_service.py`、`app/services/finmind_client.py`、`app/services/twse_service.py`、`app/services/dify_service.py`、`digirunner/apis-export.json`、`data-platform/docker-compose.yml`、`deploy/gcp/` |
| B（kevinzeroCode） | E1：Firebase 身分統一（#12–#15） | `app/routers/auth.py`、`app/routers/watchlist.py`、`app/services/auth_service.py`、`db_service.py` 的 users／watchlist 段、`src/hooks/useAuth.js`、`src/utils/watchlist.js`、`src/utils/authToken.js`（新）、`src/App.jsx` |
| 共用 | — | `requirements.txt`、`app/config.py`（A 加 DigiRunner 設定、B 加 `FIREBASE_PROJECT_ID`，各加自己的欄位，合併時注意衝突） |

## 介面約定（兩人都要遵守）

### 認證
- 後端需要登入的路由一律用 `Depends(get_current_user)`（`app/routers/auth.py`）。
- `get_current_user` 驗證 Firebase ID token，回傳 `{"id": int, "email": str, "firebase_uid": str}`；`id` 是 `app_users.id`，業務資料一律存這個 `id`，不存 Firebase uid。
- 無 token 或 token 無效回 **401**。不再有「匿名寫入共用表」的分支。
- 例外：可以給未登入者看的 GET 用 `optional_current_user`（見 `routers/watchlist.py`）：沒帶 token 回未登入的結果，有帶但無效仍回 401。`GET /api/watchlist` 未登入回**空清單**。
- 前端呼叫後端時帶 `Authorization: Bearer <Firebase ID token>`，token 從 `getAuthToken()`（`src/utils/authToken.js`）取得，不要自己存進 sessionStorage。
- 舊的 `/api/auth/register`、`/api/auth/login` 已 deprecated，不要再新增呼叫。

### ETL 與事件
- **不要在 api 進程執行 ETL**：不要用 `BackgroundTasks`、不要在 `main.py` 加排程。要觸發 ETL 就 `publish_event("etl.requested", ...)`，payload 為 `{"job": "stock" | "chips" | "financial"}`。
- 排程只在 `app/worker.py`（股價 18:05、籌碼 18:30、財務每月 1 日 09:00，時區 Asia/Taipei）。
- 同一個 job 同時只能跑一個：Redis 鎖 `lock:etl:{job}`（`SET NX EX 3600`）。「是否執行中」也看這把鎖，不要看 `_last_run`（那是單一進程的記憶體）。
- 事件一律用 `app/services/events.py` 發布，信封欄位固定：

```json
{
  "event_id": "ULID 或 UUID",
  "event_type": "market.session.closed",
  "event_version": 1,
  "occurred_at": "2026-12-18T18:24:51+08:00",
  "producer": "worker",
  "trace_id": "...",
  "idempotency_key": "market.session.closed:2026-12-18",
  "payload": {}
}
```

- 消費者必須冪等：用 `idempotency_key` 去重；處理成功才 XACK。
- 目前的事件：`etl.requested`（api → worker）、`market.session.closed`（worker 發布，下週警報功能會消費）。

### DigiRunner（API gateway）
- 本週定位：**對外出口（egress）**。後端與 worker 呼叫 FinMind、TWSE、Dify 一律經 DigiRunner，不要新增直連第三方 API 的程式碼。
- 已註冊的路由（`digirunner/apis-export.json`，皆 `no_oauth`）：`/finmind/api/v4/data`、`/twse/stock/api/getStockInfo.jsp`、`/dify/v1/workflows/run`。新增外部 API 時先在這裡註冊路由，再寫程式。
- 網址一律由 `settings.digirunner_service_url` 組出；`settings.use_digirunner_egress=False` 可退回直連（除錯用）。
- DigiRunner 連不上時退回直連並記 warning，不能讓它的故障拖垮 ETL。
- 因為路由是 `no_oauth`，DigiRunner 的 31080 埠只能在 docker 內部網路可達，不能對外開放。
- 前端入口（瀏覽器 → DigiRunner → FastAPI）本週**不做**，見 #17；目前入口仍是 nginx。

### 資料庫
- 建表與改表寫在 `db_service.py` 的 `ensure_*` 函式，必須可重複執行（`IF NOT EXISTS`）。
- 寫入衝突用 `ON CONFLICT` 處理，不在應用層先查再寫。

## 分支與 PR

- 功能分支從 `dev` 開：`feat/e2-worker`、`feat/e1-firebase-auth` 這類名稱。
- PR 開到 `dev`，**必須由另一個人 review** 才能合併。PR 一開就 review（24 小時內），通過就各自合併，不用等對方的 PR。
- 共用檔案（`config.py`、`requirements.txt`）各自只新增自己的行；先合併的先合，後合併的 rebase 一次。
- 週日由兩人一起把 `dev` 合併到 `main`。⚠️ `main` 的新版本會由主機自動部署到正式機，不要直接 push `main`。
- PR 描述寫上對應的 issue（`Closes #9`）。

## 密鑰

- 不 commit `.env`、`data-platform/.env`、任何 Firebase service account JSON。
- 前端只能放公開值（`VITE_FIREBASE_*` 這類）；Dify、FinMind、DigiRunner 等金鑰只放後端環境變數。
- 新增的環境變數要同時更新 `.env.example` 或 `data-platform/.env.example`。
- 本週新增：`FIREBASE_PROJECT_ID`（後端，B）。

## 本週不做

E4 警報、指標計算、staging 環境、`queryHistory` 從 Firestore 遷移、刪除舊的帳密登入、DigiRunner 當前端入口（#17）。看到相關程式碼先不要動。
