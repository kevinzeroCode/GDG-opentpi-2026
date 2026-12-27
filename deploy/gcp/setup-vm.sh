#!/usr/bin/env bash
# 在新主機上執行一次：安裝 k3s、建置映像用的 Docker，並產生機密。可重複執行。
#   bash deploy/gcp/setup-vm.sh
set -euo pipefail
cd "$(dirname "$0")/../.."

if ! command -v docker >/dev/null; then
  # Docker 只拿來建置映像；關閉它的 iptables 與橋接網路，避免干擾 k3s 的網路
  sudo mkdir -p /etc/docker
  echo '{"iptables": false, "bridge": "none"}' | sudo tee /etc/docker/daemon.json >/dev/null
  sudo apt-get update -qq
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq docker.io docker-buildx git >/dev/null
fi

bash k8s/install-k3s.sh
export KUBECONFIG="$HOME/.kube/config"
kubectl apply -f k8s/00-namespace.yaml

# 機密只在主機上產生，不寫檔、不顯示；已存在就保留（重設資料庫密碼會連不上舊資料）
kubectl -n qd get secret postgres-secret >/dev/null 2>&1 ||
  kubectl -n qd create secret generic postgres-secret --from-literal=POSTGRES_PASSWORD="$(openssl rand -hex 24)"
kubectl -n qd get secret app-secret >/dev/null 2>&1 ||
  kubectl -n qd create secret generic app-secret \
    --from-literal=JWT_SECRET="$(openssl rand -hex 32)" \
    --from-literal=SCHEDULER_SECRET="$(openssl rand -hex 24)"
echo "主機準備完成。下一步：bash deploy/gcp/deploy.sh"
