#!/usr/bin/env bash
# 在 GCP VM（Ubuntu 22.04+）上安裝單節點 k3s。可重複執行（已安裝則略過）。
#
# 用法（在 VM 上以一般使用者執行，會用 sudo）：
#   bash install-k3s.sh
set -euo pipefail

if command -v k3s >/dev/null 2>&1; then
  echo "k3s 已安裝：$(k3s --version | head -1)"
else
  # 固定 kubeconfig 權限，讓一般使用者可以用 kubectl
  curl -sfL https://get.k3s.io | sudo sh -s - server --write-kubeconfig-mode 644
fi

# 讓一般使用者的 kubectl 指向本機 k3s
mkdir -p "$HOME/.kube"
sudo cat /etc/rancher/k3s/k3s.yaml > "$HOME/.kube/config"
chmod 600 "$HOME/.kube/config"

# 等待節點 Ready
for _ in $(seq 1 30); do
  if kubectl get nodes 2>/dev/null | grep -q " Ready "; then
    kubectl get nodes
    echo "k3s 就緒。"
    exit 0
  fi
  sleep 5
done

echo "等待 k3s 節點 Ready 逾時，請檢查：sudo systemctl status k3s" >&2
exit 1
