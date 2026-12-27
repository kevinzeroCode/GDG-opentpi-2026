#!/usr/bin/env bash
# 在 GCP 建立一台全新的主機（之後在上面裝 k3s）。請在 GCP Console 右上角的 Cloud Shell 執行。
#
#   bash create-vm.sh                          # 預設 e2-standard-2（2 vCPU / 8 GB）
#   MACHINE=e2-medium bash create-vm.sh        # 較便宜（4 GB，記憶體較緊）
#   DRY_RUN=1 bash create-vm.sh                # 只列出會執行的指令，不建立任何東西
#
# 可重複執行：已存在的資源會略過，不會刪除或修改任何既有資源。
set -euo pipefail

NAME="${NAME:-qd-k3s}"
REGION="${REGION:-asia-east1}"
ZONE="${ZONE:-asia-east1-b}"
MACHINE="${MACHINE:-e2-standard-2}"
DISK_GB="${DISK_GB:-30}"
NET=qd-net
SUBNET=qd-subnet
IP_NAME=qd-web-ip
DRY_RUN="${DRY_RUN:-0}"

PROJECT="${PROJECT_ID:-$(gcloud config get-value project 2>/dev/null || true)}"
if [ -z "$PROJECT" ] || [ "$PROJECT" = "(unset)" ]; then
  echo "還沒選專案。請先執行：gcloud config set project <你的專案 ID>" >&2
  exit 1
fi

run() { if [ "$DRY_RUN" = 1 ]; then echo "[只列出] $*"; else "$@"; fi; }
exists() { gcloud "$@" --project="$PROJECT" >/dev/null 2>&1; }

echo "專案：$PROJECT"
echo "主機：$NAME（$MACHINE、${DISK_GB} GB 硬碟、$ZONE）"
echo "網路：對外只開 80、443；SSH 只能經由 Google 的 IAP 連線"
echo "注意：建立後開始計費，不用時請停機或刪除。"
if [ "$DRY_RUN" != 1 ]; then
  read -r -p "確定要建立嗎？輸入 yes 繼續：" ans
  [ "$ans" = yes ] || { echo "已取消，沒有建立任何東西。"; exit 0; }
fi

if [ "$(gcloud billing projects describe "$PROJECT" --format='value(billingEnabled)' 2>/dev/null || true)" = "False" ]; then
  echo "這個專案沒有啟用帳單，無法建立主機。請到 Console 的「帳單」連結帳單帳戶。" >&2
  exit 1
fi

run gcloud services enable compute.googleapis.com iap.googleapis.com --project="$PROJECT"

# 獨立網路：不使用 default 網路，因為它預設對全世界開放 SSH
exists compute networks describe "$NET" ||
  run gcloud compute networks create "$NET" --subnet-mode=custom --project="$PROJECT"
exists compute networks subnets describe "$SUBNET" --region="$REGION" ||
  run gcloud compute networks subnets create "$SUBNET" --network="$NET" --region="$REGION" \
    --range=10.10.0.0/24 --project="$PROJECT"

exists compute firewall-rules describe qd-allow-web ||
  run gcloud compute firewall-rules create qd-allow-web --network="$NET" --allow=tcp:80,tcp:443 \
    --source-ranges=0.0.0.0/0 --target-tags=qd-web --project="$PROJECT"
# 35.235.240.0/20 是 Google IAP 的固定來源範圍
exists compute firewall-rules describe qd-allow-iap-ssh ||
  run gcloud compute firewall-rules create qd-allow-iap-ssh --network="$NET" --allow=tcp:22 \
    --source-ranges=35.235.240.0/20 --target-tags=qd-web --project="$PROJECT"

# 固定 IP：重開機後位址不變，網域才不用一直改
exists compute addresses describe "$IP_NAME" --region="$REGION" ||
  run gcloud compute addresses create "$IP_NAME" --region="$REGION" --project="$PROJECT"

if exists compute instances describe "$NAME" --zone="$ZONE"; then
  echo "主機 $NAME 已存在，略過建立。"
else
  run gcloud compute instances create "$NAME" --project="$PROJECT" --zone="$ZONE" \
    --machine-type="$MACHINE" --image-family=ubuntu-2204-lts --image-project=ubuntu-os-cloud \
    --boot-disk-size="${DISK_GB}GB" --boot-disk-type=pd-balanced \
    --network="$NET" --subnet="$SUBNET" --address="$IP_NAME" --tags=qd-web \
    --shielded-secure-boot --no-service-account --no-scopes
fi

[ "$DRY_RUN" = 1 ] && { echo "以上只是列出，沒有建立任何東西。"; exit 0; }

echo
echo "完成。主機的對外 IP："
gcloud compute addresses describe "$IP_NAME" --region="$REGION" --project="$PROJECT" --format='value(address)'
echo "連線：gcloud compute ssh $NAME --zone=$ZONE --project=$PROJECT --tunnel-through-iap"
echo "停機：gcloud compute instances stop $NAME --zone=$ZONE --project=$PROJECT"
