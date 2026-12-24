# QuantDashboard — Kubernetes manifests

目前範圍：namespace、PostgreSQL、Redis、api（data-platform）、worker、frontend（nginx + Ingress）。
這些 manifest 目標是本機 k3d（k3s）練習叢集，與 `data-platform/docker-compose.yml` 並存，不取代 compose 部署。

## 部署順序

```bash
# 1. namespace
kubectl apply -f k8s/00-namespace.yaml

# 2. 密碼：不寫進 repo，請自行建立 Secret（<你的密碼> 換成實際值）
kubectl -n qd create secret generic postgres-secret --from-literal=POSTGRES_PASSWORD='<你的密碼>'

# 3. 資料庫與快取
kubectl apply -f k8s/10-postgres.yaml -f k8s/20-redis.yaml

# 4. 應用層機密（JWT、DigiRunner、排程 token；值請自行產生）
kubectl -n qd create secret generic app-secret \
  --from-literal=JWT_SECRET="$(openssl rand -hex 32)" \
  --from-literal=DIGIRUNNER_PASSWORD='<DigiRunner 密碼>' \
  --from-literal=SCHEDULER_SECRET="$(openssl rand -hex 24)"

# 5. 映像：在本機建置並匯入 k3d（映像 tag 與 manifest 一致）
docker build -t qd-data-platform:dev data-platform
k3d image import -c qd qd-data-platform:dev

# 6. api 與 worker
kubectl apply -f k8s/30-app-config.yaml -f k8s/40-data-platform.yaml -f k8s/50-worker.yaml

# 7. 確認
kubectl -n qd get pods,svc,pvc
```

## 服務位址（叢集內）

| 服務 | 位址 |
|---|---|
| api | `data-platform:8000`（健康檢查 `/health`） |
| worker | 無對外 port，消費 `etl.requested` |


| 服務 | 位址 |
|---|---|
| PostgreSQL | `postgres:5432`，資料庫 `stockdb`，使用者 `postgres` |
| Redis | `redis:6379` |

## 注意事項

- `strategy: Recreate`：單一副本搭配 ReadWriteOnce 儲存，避免新舊 Pod 同時掛載資料目錄。
- Redis 開啟 AOF（`appendonly yes`），事件串流與 ETL 鎖在重啟後保留；鎖有 TTL，不會永久卡住。
- 記憶體上限：postgres 512Mi、redis 256Mi。本機 WSL 可用記憶體有限，部署前先確認 `kubectl top` 或 Docker Desktop 的資源狀況。
- worker 的 ETL 由 Redis 鎖保護，多副本也不會同時執行同一 job。
- 映像的 CMD 含 `--reload`，k8s 的 Deployment 已明確覆寫為不含 reload 的指令。
- 清除測試環境：`kubectl delete namespace qd`（會連同 PVC 一併刪除，資料不保留）。

## frontend（前端 + Ingress）

```bash
# 1. nginx 設定（由 nginx.conf 產生，只改 resolver 與 upstream 位址）
kubectl -n qd create configmap frontend-nginx --from-file=default.conf=k8s/frontend/default.conf

# 2. 映像：使用已追蹤的 .env.production 建置（不會打包 .env 內的私有變數）
docker build -t qd-frontend:dev .
k3d image import -c qd qd-frontend:dev

# 3. 部署
kubectl apply -f k8s/60-frontend.yaml
```

驗證：`curl http://127.0.0.1:18080/`（k3d 的負載平衡器）應回 200，`/api/etl/status/chips` 應回 JSON。

注意：`k8s/frontend/default.conf` 是由 `nginx.conf` 產生的副本。之後若修改 `nginx.conf`，需重新產生並更新 ConfigMap。

## GCP 正式環境

見 `deploy/gcp/README.md`（VM、k3s 安裝、映像推送、資料搬移與切換注意事項）。
