# DigiRunner API Gateway 整合說明

本專案使用 [DigiRunner Open Source](https://github.com/TPIsoftwareOSPO/digiRunner-Open-Source) 作為 API Gateway。
官方文件：https://docs.tpi.dev/ ｜ 官方 README 的預設帳號與 base64 規格，皆已於本機容器實測確認（2026-12-18）。

> **一句話說明**：DigiRunner 是放在後端與第三方資料源之間的一道閘門。它負責「對外呼叫 FinMind 的額度備援」，並且只存在於 Docker 內部網路，不直接面對瀏覽器。

---

## 1. 在本專案中的角色

| 項目 | 說明 |
|---|---|
| 目前實際用途 | FinMind 日 K 線額度超過門檻（550/600）時，後端改走 DigiRunner 的 `finmind-stock` 路由 |
| 不經過 DigiRunner 的呼叫 | TWSE 即時行情（`twse_service.py` 直連）、Dify AI 分析（`dify_service.py` 直連）、Google News（nginx `/gnews/`） |
| 對外暴露 | **無**。管理台只綁定 `127.0.0.1:31080`，不是公開服務 |
| 服務帳號 | `manager`（官方預設管理員），由後端以環境變數 `DIGIRUNNER_USERNAME` / `DIGIRUNNER_PASSWORD` 設定 |

### 架構圖

```mermaid
flowchart LR
    B["瀏覽器"] -->|"HTTPS"| N["nginx（前端容器）"]
    N -->|"/api/"| API["data-platform（FastAPI）"]
    N -->|"/gnews/"| GN["Google News RSS"]
    API -->|"直連"| TW["TWSE 即時行情"]
    API -->|"直連"| DY["Dify 分析"]
    API -->|"額度 ≥ 550 時"| DGR["DigiRunner :18080<br/>（Docker 內部網路）"]
    DGR -->|"finmind-stock"| FM["FinMind API"]
    ADMIN["管理者（本機）"] -.->|"127.0.0.1:31080"| DGR
```

- 內部網路位址：`digirunner:18080`（compose 服務名）。後端的 `DIGIRUNNER_SERVICE_URL` 必須指向實際容器名稱，**預設值 `http://quantdashboardai-digirunner-1:18080` 是本機專案名稱**，部署時請用環境變數覆寫。
- 本機管理台：`http://127.0.0.1:31080/dgrv4/login`

---

## 2. 安全模型

| 面向 | 做法 | 驗證狀態 |
|---|---|---|
| 管理台不對外 | `docker-compose.yml` 設定 `127.0.0.1:31080:18080` | 設定已修改，**正式機需確認 31080 沒有被防火牆以外的方式對外** |
| 不使用預設密碼 | 上線前必須在管理台更換 `manager` 密碼，並同步 `DIGIRUNNER_PASSWORD` | 官方文件記載預設為 `manager / manager123`，**正式機是否已更換需人工確認** |
| 密碼以 base64 傳送 | `auth_service.get_digirunner_token()` 已實作 | ✅ 本機實測：明文回 `invalid_grant / Bad credentials`，base64 成功取得 `access_token` |
| token 不外洩 | `/api/auth/*` 不再回傳 `dgr_token`；token 只存在後端記憶體快取 | ✅ 單元測試 `test_login_response_never_contains_gateway_token` |
| 公開代理收斂 | 移除 nginx 的 `/finmind/`、`/twse/`、`/dify/`；前端未使用這些路徑 | ✅ 容器實測 `/.env`、`/.git/config` 回 404 |
| 第三方金鑰只在後端 | 前端不再有 `VITE_DIFY_*`；Vite 開發代理也已移除 | ✅ build 產物掃描不含 `api.dify.ai` |
| FinMind 路由驗證 | 目前 `finmind-stock` 的 `no_oauth = "1"`（路由不要求 token） | ⚠️ **尚未開啟**，見第 6 節 |

**威脅模型重點**：目前 DigiRunner 只有內部網路可達。因此即使路由不要求 token，外部人員也無法直接利用它消耗 FinMind 額度。真正的風險在於「同一台機器上的其他容器」或「未來誤把 31080 或 nginx 路徑開出去」。

---

## 3. 路由清單（`apis-export.json`）

| API 名稱 | Proxy Path | 目標 URL | Method | 誰使用 | 驗證 |
|---|---|---|---|---|---|
| `finmind-stock` | `/finmind/api/v4/data` | `https://api.finmindtrade.com/api/v4/data` | GET | 後端 `finmind_client.py` 額度備援 | 目前不要求（`no_oauth=1`） |

已從匯出檔移除的路由：

- `dify-workflow`：後端直接呼叫 Dify（`dify_service.py`），沒有任何路徑經過 DigiRunner。
- `twse-live`：`twse_service.py` 明確直連 TWSE。

> **注意**：匯入新的 `apis-export.json` **不會自動刪除**舊路由。若你的 DigiRunner 是舊版設定，請到「API 管理 → API 列表」手動刪除 `dify-workflow`、`twse-live`。

---

## 4. 操作手冊

### 4.1 啟動

```bash
docker compose up -d digirunner
```

啟動後約 30–40 秒可用。確認可連線：

```bash
curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:31080/dgrv4/login   # 應為 200
```

### 4.2 匯入路由

1. 登入管理台（`http://127.0.0.1:31080/dgrv4/login`）
2. **API 管理 → API 列表 → 匯入註冊/組合API檔案**
3. 選擇 `digirunner/apis-export.json`
4. 全選 → **啟動**

### 4.3 驗證 token 端點

```bash
# 預設帳密 manager / manager123 的 base64 為 bWFuYWdlcjEyMw==
curl -s -X POST http://127.0.0.1:31080/dgrv4/tptoken/oauth/token \
  -F grant_type=password \
  -F username=manager \
  -F password="$(printf 'manager123' | base64)"
```

- 成功：回傳含 `access_token` 的 JSON
- 失敗（`invalid_grant`）：通常是密碼錯誤，或忘了 base64

反過來，用明文密碼一定會失敗，這是預期行為。

### 4.4 更換管理員密碼（正式機必做）

1. 登入管理台，在管理者設定中更換 `manager` 的密碼（確切路徑請以官方文件為準）
2. 更新伺服器上的環境變數 `DIGIRUNNER_PASSWORD`（**明文**，後端會自行轉成 base64）
3. 重新啟動 data-platform：`docker compose restart data-platform`
4. 用第 4.3 節的 base64 方式驗證舊密碼已失效、新密碼可用

### 4.5 本地設定後端

```bash
cp data-platform/.env.example data-platform/.env
# 填入 DIGIRUNNER_SERVICE_URL（容器內網址）、DIGIRUNNER_USERNAME、DIGIRUNNER_PASSWORD
```

### 4.6 執行測試

```bash
cd data-platform
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest -q
```

測試環境的 `JWT_SECRET` 與 `DIGIRUNNER_PASSWORD` 由 `tests/conftest.py` 自動提供預設值，不需要額外設定。

---

## 5. 故障排除

| 症狀 | 可能原因 | 處理方式 |
|---|---|---|
| 後端 log 出現 `DigiRunner token 取得失敗，HTTP 401` | 密碼錯誤，或管理台密碼已更換但環境變數沒更新 | 第 4.4 節 |
| 後端 log 出現 `DIGIRUNNER_PASSWORD 未設定` | 環境變數缺失 | 設定後重啟 data-platform |
| 後端 log 出現 `DigiRunner token 請求失敗（網路錯誤）` | `DIGIRUNNER_SERVICE_URL` 指向錯誤的容器名稱 | 確認 `docker ps` 中的實際名稱 |
| FinMind 額度超過門檻後，K 線請求失敗 | `finmind-stock` 路由沒有啟動，或 DigiRunner 尚未就緒 | 管理台確認 API 狀態為「啟動」 |
| 管理台打不開 | 容器尚未啟動完成（約 30–40 秒） | 等待後重試 |

---

## 6. 已知限制與下一步

1. **`finmind-stock` 尚未要求 OAuth**（`no_oauth = "1"`）。
   - 下一步：在管理台將該路由改為需要 OAuth 驗證，並讓 `finmind_client.py` 在備援時帶上 `Authorization: Bearer <token>`。`auth_service.get_digirunner_token()` 已具備快取，可直接重用。
   - **必須先在本機實際驗證**：若路由開啟驗證但後端沒帶 token，備援會直接失效。
2. **正式機的密碼是否已更換**需要人工確認（見第 2 節）。
3. **匯出檔格式**：`apis-export.json` 是在 DigiRunner 管理台匯出的格式，若官方版本升級，匯入時可能需要重新匯出。
4. **映像版本未鎖定**：`docker-compose.yml` 使用 `tpisoftwareopensource/digirunner-open-source`（隱含 `latest`）。正式部署前建議鎖定特定版本號。

---

## 7. 本機驗證紀錄（2026-12-18）

- 使用 `tpisoftwareopensource/digirunner-open-source` 於 `127.0.0.1:31090` 啟動獨立測試容器。
- 管理台可於約 34 秒後連線（HTTP 200）。
- 明文密碼 → `invalid_grant / Bad credentials`。
- base64 密碼 → 成功取得 RS256 簽章的 `access_token`（claims 內 `user_name=manager`、`authorities=["1000"]`）。
- 結論：後端 `get_digirunner_token()` 的 base64 實作與官方端點行為一致。

本次**未驗證**：路由 OAuth 開關的確切操作步驟、匯入 `apis-export.json` 後的實際路由行為（需要在管理台操作）。
