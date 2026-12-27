# GCP 部署手冊（單台 VM + k3s）

一台 VM 跑原生 k3s。應用的 manifest 沿用 `k8s/`，本 overlay 只加上正式環境需要的部分：網域與 HTTPS、DigiRunner、正式設定值。

映像直接在主機上建置並匯入 k3s，不需要映像倉庫。`<...>` 請換成實際值，不要把實際值寫回 repo。

## 檔案

| 檔案 | 用途 | 在哪裡執行 |
|---|---|---|
| `create-vm.sh` | 建立網路、防火牆、固定 IP 與 VM | Cloud Shell |
| `setup-vm.sh` | 安裝 k3s 與建置用的 Docker，產生機密 | VM（一次） |
| `traefik.yaml` | 真實訪客 IP、自動申請與更新 HTTPS 憑證 | VM（一次） |
| `deploy.sh` | 建置映像並部署目前的 commit | VM（每次更新） |
| `auto-deploy.sh` | `main` 有新版本時自動部署 | VM（安裝一次） |
| `set-secret.sh` | 設定 Dify、FinMind 等金鑰 | VM |
| `backup.yaml`、`restore-db.sh` | 資料庫每日備份、查看與還原 | VM |
| `import-digirunner-routes.py` | 把 `digirunner/apis-export.json` 匯入 DigiRunner | 見第 5 節 |
| `kustomization.yaml`、`digirunner.yaml`、`https-redirect.yaml` | overlay 內容，由 `deploy.sh` 套用 | — |
| `../gcp-ip-only/` | 網域還沒指過來時，先用 IP 測試 | — |

## 1. 建立 VM

在 GCP Console 右上角的 Cloud Shell 執行。先用 `DRY_RUN=1` 看會建立什麼：

```bash
gcloud config set project <PROJECT_ID>
DRY_RUN=1 bash deploy/gcp/create-vm.sh
bash deploy/gcp/create-vm.sh
```

- 預設 `e2-standard-2`（2 vCPU / 8 GB）、Ubuntu 22.04、30 GB。**建立後開始計費**，不用時請停機。
- 對外只開 80、443。SSH 只能經由 Google IAP 連線，k8s API（6443）不對外開放。
- 使用固定 IP，重開機後不會變。

## 2. 準備主機

```bash
gcloud compute ssh qd-k3s --zone=asia-east1-b --tunnel-through-iap
git clone --branch dev https://github.com/kevinzeroCode/GDG-opentpi-2026.git app && cd app
bash deploy/gcp/setup-vm.sh
kubectl apply -f deploy/gcp/traefik.yaml
```

資料庫密碼與 JWT 等機密在主機上隨機產生，不寫檔也不顯示。重跑 `setup-vm.sh` 不會覆蓋既有機密。

## 3. 部署

先把網域的 A 記錄指到主機的固定 IP，再執行：

```bash
bash deploy/gcp/deploy.sh
```

憑證由 Traefik 向 Let's Encrypt 自動申請，約一分鐘內完成。**網域還沒指過來之前不要跑正式 overlay**，否則憑證會申請失敗，重試太多次會被 Let's Encrypt 限流。這時先用 IP 測試（沒有 HTTPS，請勿登入）：

```bash
OVERLAY=deploy/gcp-ip-only bash deploy/gcp/deploy.sh
```

換網域時要一起改：`kustomization.yaml`（Ingress 的 host、`CORS_ORIGINS`）、`https-redirect.yaml`，以及**雲端 Dify 工作流的「HTTP 請求」節點**。該節點是透過這個網域抓股價，沒改的話 AI 查詢會等到逾時並回 502。

## 4. 設定金鑰

```bash
bash deploy/gcp/set-secret.sh DIFY_API_KEY
```

輸入時畫面不會顯示，完成後會自動重啟後端與 worker。

| 名稱 | 必要性 |
|---|---|
| `DIFY_API_KEY` | 必要，沒有就無法使用 AI 查詢 |
| `DIFY_CHAT_API_KEY` | 選填，一般問答改用多輪對話；沒設定時由上面的工作流回答 |
| `FINMIND_TOKEN` | 選填，提高 FinMind 的用量上限 |
| `DIGIRUNNER_PASSWORD` | 選填 |

## 5. DigiRunner

只在叢集內使用（FinMind 用量偏高時的備援出口），沒有對外開放，請維持這樣：它的路由不需要驗證。

首次部署後匯入路由，指令寫在 `import-digirunner-routes.py` 開頭。

## 6. 更新版本

自動：在主機上安裝一次，之後每 5 分鐘檢查 `main`，有新版本就部署。

```bash
bash deploy/gcp/auto-deploy.sh --install   # 停用：--remove
journalctl -u qd-auto-deploy -n 50         # 查看紀錄
```

- 由主機主動檢查，GitHub 上不需要存放主機的金鑰，SSH 也不必對外開放。
- 部署失敗會退回前一個版本，同一個版本不會重試。
- 主機上的版本比 `main` 新時（例如正在測試 `dev`）不會退回舊版；主機上有未提交的修改時會略過。

手動：

```bash
cd ~/app && git pull && bash deploy/gcp/deploy.sh
```

## 7. 搬移既有資料（從舊主機切換時）

| 資料 | 原本在哪裡 | 怎麼處理 |
|---|---|---|
| 登入帳號 | Firebase Auth | 不用搬，同一組帳號密碼可直接登入 |
| 自選股清單 | Firestore（登入時）與瀏覽器 | 用 `data-platform/scripts/migrate_firestore_watchlist.py` 匯入，說明在檔案開頭 |
| 持股數與成本 | 只在使用者的瀏覽器 | 沒有搬移工具。新版登入後改用新的欄位，舊資料仍在，但登入時看不到 |
| 股價、籌碼、財報 | 舊主機的 PostgreSQL | 重新跑 ETL |

若要保留舊資料庫的完整歷史，請在**第一次啟動後端之前**匯入，資料表已存在時匯入會衝突：

```bash
# 在仍在執行 compose 的機器上
docker compose -f data-platform/docker-compose.yml exec -T postgres pg_dump -U postgres stockdb > stockdb.sql

# 傳到 k8s 節點後
kubectl -n qd exec -i deploy/postgres -- psql -U postgres -d stockdb < stockdb.sql
```

## 8. 備份與還原

每天 03:30 自動備份資料庫，保留最近 7 份。

```bash
kubectl -n qd create job --from=cronjob/postgres-backup backup-now   # 立刻備份一次
bash deploy/gcp/restore-db.sh                      # 列出備份
bash deploy/gcp/restore-db.sh <檔名>               # 試還原，不影響正式資料
bash deploy/gcp/restore-db.sh <檔名> --replace     # 取代正式資料，原本的資料庫會改名保留
```

**備份與資料庫在同一顆硬碟上**：可以救回誤刪或改壞的資料，但主機或硬碟整個不見時救不回來。需要的話，另外在 GCP 設定磁碟快照排程（會產生少量費用）。

## 9. 注意事項

- **compose 與 k8s 的 worker 不可同時對同一份資料執行**：兩邊各有自己的 Redis，鎖不互通，ETL 會重複執行。
- 排程由 worker 負責（18:05 / 18:30 / 每月 1 日 09:00），不需要另外建立 Cloud Scheduler 工作。

## 10. 驗證清單

- [ ] `kubectl -n qd get pods` 全部 Running
- [ ] `curl -I https://<網域>/` 回 200，且 `http://` 會轉到 `https://`
- [ ] `curl https://<網域>/api/etl/status` 回 JSON
- [ ] 查詢 2330 有指標與解說
- [ ] 未登入時 `POST /api/watchlist` 回 401
- [ ] 手動備份一次，並試還原成功
- [ ] `kubectl -n kube-system rollout restart deploy/traefik` 後 HTTPS 仍正常
