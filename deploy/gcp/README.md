# GCP 部署手冊（單台 VM + k3s）

對應路線圖：**GCP VM 上安裝原生 k3s**，應用 manifest 沿用 `k8s/`，本 overlay 只替換映像位址。

> 本文件的指令需要在你的 GCP 專案中執行（我無法存取你的專案與帳單）。下列 `<...>` 需替換為實際值，且不要把實際值寫回 repo。

## 0. 規格建議

- 機型：`e2-standard-2`（2 vCPU / 8 GB）。目前 PostgreSQL、Redis、API、worker、frontend 的 requests 合計約 0.7 GB（postgres 256Mi、redis 64Mi、api 192Mi、worker 192Mi、frontend 32Mi），8 GB 留有餘裕。
- 系統：Ubuntu 22.04 LTS，開機碟 30 GB。
- 區域：建議 `asia-east1`（台灣彰化）。

## 1. 建立 VM 與防火牆

```bash
export PROJECT_ID=<PROJECT_ID>
export ZONE=asia-east1-b
gcloud config set project $PROJECT_ID
gcloud services enable compute.googleapis.com artifactregistry.googleapis.com

gcloud compute instances create qd-k3s \
  --zone=$ZONE --machine-type=e2-standard-2 \
  --image-family=ubuntu-2204-lts --image-project=ubuntu-os-cloud \
  --boot-disk-size=30GB --tags=qd-web

# 只開放 80/443 給公開網路；22 限制來源 IP；6443（k8s API）不對外開放
gcloud compute firewall-rules create qd-allow-web \
  --allow=tcp:80,tcp:443 --target-tags=qd-web --source-ranges=0.0.0.0/0
gcloud compute firewall-rules create qd-allow-ssh \
  --allow=tcp:22 --target-tags=qd-web --source-ranges=<YOUR_IP>/32
```

## 2. 在 VM 上安裝 k3s

```bash
gcloud compute scp k8s/install-k3s.sh qd-k3s:~ --zone=$ZONE
gcloud compute ssh qd-k3s --zone=$ZONE
bash ~/install-k3s.sh      # 完成後 kubectl get nodes 應為 Ready
```

k3s 內建 Traefik（Ingress）與 local-path 儲存，與本機 k3d 相同，因此 manifest 不需修改。

## 3. 映像推送到 Artifact Registry

```bash
export REGION=asia-east1
export REPO=qd
export TAG=$(git rev-parse --short HEAD)

gcloud artifacts repositories create $REPO --repository-format=docker --location=$REGION
gcloud auth configure-docker $REGION-docker.pkg.dev

docker build -t $REGION-docker.pkg.dev/$PROJECT_ID/$REPO/data-platform:$TAG data-platform
docker build -t $REGION-docker.pkg.dev/$PROJECT_ID/$REPO/frontend:$TAG .
docker push $REGION-docker.pkg.dev/$PROJECT_ID/$REPO/data-platform:$TAG
docker push $REGION-docker.pkg.dev/$PROJECT_ID/$REPO/frontend:$TAG
```

前端映像建置使用已追蹤的 `.env.production`（不含私有金鑰）。

## 4. 建立機密（在 VM 上，不寫入 repo）

```bash
kubectl apply -f k8s/00-namespace.yaml
kubectl -n qd create secret generic postgres-secret --from-literal=POSTGRES_PASSWORD="$(openssl rand -hex 24)"
kubectl -n qd create secret generic app-secret \
  --from-literal=JWT_SECRET="$(openssl rand -hex 32)" \
  --from-literal=DIGIRUNNER_PASSWORD='<DigiRunner 實際密碼>' \
  --from-literal=SCHEDULER_SECRET="$(openssl rand -hex 24)"
```

正式機密之後可改用 Secret Manager，目前先用 Secret。

## 5. 替換映像並部署

在 VM 上的 repo 副本中，把 `deploy/gcp/kustomization.yaml` 裡的 `<REGION>`、`<PROJECT_ID>`、`<REPO>`、`<GIT_SHA>` 換成實際值，然後：

```bash
kubectl apply -k deploy/gcp
kubectl -n qd get pods
```

## 6. 搬移既有資料（從 compose 切換時必做）

k8s 的 PostgreSQL 是空的。切換前先把 compose 的資料搬過來，否則歷史資料會遺失：

```bash
# 在仍在執行 compose 的機器上
docker compose -f data-platform/docker-compose.yml exec -T postgres pg_dump -U postgres stockdb > stockdb.sql

# 傳到 k8s 節點後
kubectl -n qd exec -i deploy/postgres -- psql -U postgres -d stockdb < stockdb.sql
```

## 7. 切換注意事項（避免雙重執行）

- **不可同時讓 compose 與 k8s 的 worker 執行**：兩邊各有自己的 Redis，鎖不互通，ETL 會被執行兩次。切換時先停止 compose 的 `worker` 與 `data-platform`，再啟動 k8s。
- 切換後 `deploy.yml` 仍是 compose 流程（SSH 後 `docker compose restart`）。在改為 k8s 部署流程之前，**不要**讓 push 到 `main` 觸發的部署覆蓋 k8s 的資源。這需要你決定切換時程後再改。
- 排程由 k8s 的 worker 負責（18:05 / 18:30 / 每月 1 日 09:00），**不需要**另外建立 Cloud Scheduler 工作；否則會重複執行。`/api/etl/tasks/*` 端點保留給手動或外部觸發。

## 8. 對外網域與 HTTPS（需要你決定）

- 目前前端只有 HTTP。正式上線需要網域（A 記錄指向 VM 外部 IP）與 TLS 憑證（例如 cert-manager + Let's Encrypt，或前面加 GCP Load Balancer）。
- 這需要你的網域，我無法代為決定。

## 9. 驗證清單

- [ ] `kubectl get nodes` 為 Ready
- [ ] `kubectl -n qd get pods` 全部 Running
- [ ] `curl -I http://<VM_EXTERNAL_IP>/` 回 200
- [ ] `curl http://<VM_EXTERNAL_IP>/api/etl/status/chips` 回 JSON
- [ ] 手動觸發 `POST /api/etl/sync/chips`，`etl_runs` 有新紀錄
- [ ] `kubectl -n qd logs deploy/worker` 顯示排程已註冊並開始消費
