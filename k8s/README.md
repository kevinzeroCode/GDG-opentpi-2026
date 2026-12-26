# QuantDashboard — Kubernetes manifests

目前範圍：namespace、PostgreSQL、Redis。api、worker、frontend 尚未加入。
這些 manifest 目標是本機 k3d（k3s）練習叢集，與 `data-platform/docker-compose.yml` 並存，不取代 compose 部署。

## 部署順序

```bash
# 1. namespace
kubectl apply -f k8s/00-namespace.yaml

# 2. 密碼：不寫進 repo，請自行建立 Secret（<你的密碼> 換成實際值）
kubectl -n qd create secret generic postgres-secret --from-literal=POSTGRES_PASSWORD='<你的密碼>'

# 3. 資料庫與快取
kubectl apply -f k8s/10-postgres.yaml -f k8s/20-redis.yaml

# 4. 確認
kubectl -n qd get pods,svc,pvc
```

## 服務位址（叢集內）

| 服務 | 位址 |
|---|---|
| PostgreSQL | `postgres:5432`，資料庫 `stockdb`，使用者 `postgres` |
| Redis | `redis:6379` |

## 注意事項

- `strategy: Recreate`：單一副本搭配 ReadWriteOnce 儲存，避免新舊 Pod 同時掛載資料目錄。
- Redis 開啟 AOF（`appendonly yes`），事件串流與 ETL 鎖在重啟後保留；鎖有 TTL，不會永久卡住。
- 記憶體上限：postgres 512Mi、redis 256Mi。本機 WSL 可用記憶體有限，部署前先確認 `kubectl top` 或 Docker Desktop 的資源狀況。
- 清除測試環境：`kubectl delete namespace qd`（會連同 PVC 一併刪除，資料不保留）。
