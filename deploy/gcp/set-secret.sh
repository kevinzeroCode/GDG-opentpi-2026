#!/usr/bin/env bash
# 設定後端金鑰。輸入時畫面不會顯示，也不會留在指令紀錄裡。
#   bash deploy/gcp/set-secret.sh DIFY_API_KEY
set -euo pipefail
export KUBECONFIG="${KUBECONFIG:-$HOME/.kube/config}"
KEY="${1:?用法：bash set-secret.sh <DIFY_API_KEY｜DIFY_CHAT_API_KEY｜FINMIND_TOKEN｜DIGIRUNNER_PASSWORD>}"
case "$KEY" in
  DIFY_API_KEY | DIFY_CHAT_API_KEY | FINMIND_TOKEN | DIGIRUNNER_PASSWORD) ;;
  *) echo "不支援的名稱：$KEY" >&2; exit 1 ;;
esac
read -r -s -p "貼上 $KEY 後按 Enter（畫面不會顯示）：" VALUE
echo
[ -n "$VALUE" ] || { echo "沒有輸入，未變更。"; exit 1; }
# 經由標準輸入傳遞，避免金鑰出現在程序列表
printf '{"data":{"%s":"%s"}}' "$KEY" "$(printf %s "$VALUE" | base64 -w0)" |
  kubectl -n qd patch secret app-secret --type=merge --patch-file=/dev/stdin
kubectl -n qd rollout restart deploy/data-platform deploy/worker
kubectl -n qd rollout status deploy/data-platform --timeout=180s
echo "$KEY 已更新。"
