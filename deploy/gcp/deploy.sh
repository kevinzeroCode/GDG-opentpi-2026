#!/usr/bin/env bash
# 在主機上建置目前的程式碼並部署到 k3s。更新版本時：git pull 之後再執行一次。
#   bash deploy/gcp/deploy.sh                       # 正式：網域＋HTTPS
#   OVERLAY=deploy/gcp-ip-only bash deploy/gcp/deploy.sh   # 網域還沒指過來時，先用 IP 測試
set -euo pipefail
cd "$(dirname "$0")/../.."
export KUBECONFIG="${KUBECONFIG:-$HOME/.kube/config}"
OVERLAY="${OVERLAY:-deploy/gcp}"
TAG="$(git rev-parse --short HEAD)"

for pair in "qd-data-platform data-platform" "qd-frontend ."; do
  set -- $pair
  if sudo k3s ctr images ls -q | grep -q "docker.io/library/$1:$TAG$"; then
    echo "映像 $1:$TAG 已存在，略過建置"
    continue
  fi
  sudo docker build -q --network=host -t "$1:$TAG" "$2"
  sudo docker save "$1:$TAG" | sudo k3s ctr images import -
done

kubectl kustomize "$OVERLAY" |
  sed -E "s#image: (qd-data-platform|qd-frontend):dev#image: \1:$TAG#" |
  kubectl apply -f -
for d in postgres redis data-platform worker frontend; do
  kubectl -n qd rollout status "deploy/$d" --timeout=240s
done
kubectl -n qd get pods
