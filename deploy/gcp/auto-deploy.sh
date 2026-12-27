#!/usr/bin/env bash
# main 有新版本時自動部署。由主機自己定時檢查，不需要在 GitHub 存放主機的金鑰。
#   bash deploy/gcp/auto-deploy.sh             # 檢查一次
#   bash deploy/gcp/auto-deploy.sh --install   # 安裝定時檢查（每 5 分鐘）
#   bash deploy/gcp/auto-deploy.sh --remove    # 停用
# 紀錄：journalctl -u qd-auto-deploy
set -euo pipefail
cd "$(dirname "$0")/../.."
BRANCH="${BRANCH:-main}"
UNIT=/etc/systemd/system/qd-auto-deploy

case "${1:-}" in
  --install)
    sudo tee "$UNIT.service" >/dev/null <<EOF
[Unit]
Description=QuantDashboard auto deploy
After=network-online.target k3s.service

[Service]
Type=oneshot
User=$USER
WorkingDirectory=$PWD
ExecStart=/usr/bin/env bash deploy/gcp/auto-deploy.sh
TimeoutStartSec=30min
EOF
    sudo tee "$UNIT.timer" >/dev/null <<EOF
[Unit]
Description=QuantDashboard auto deploy timer

[Timer]
OnBootSec=5min
OnUnitInactiveSec=5min

[Install]
WantedBy=timers.target
EOF
    sudo systemctl daemon-reload
    sudo systemctl enable --now qd-auto-deploy.timer
    echo "已啟用：每 5 分鐘檢查 $BRANCH。"
    exit 0 ;;
  --remove)
    sudo systemctl disable --now qd-auto-deploy.timer
    sudo rm -f "$UNIT.service" "$UNIT.timer"
    sudo systemctl daemon-reload
    echo "已停用自動部署。"
    exit 0 ;;
esac

git fetch -q origin "$BRANCH"
new="$(git rev-parse "origin/$BRANCH")"
cur="$(git rev-parse HEAD)"
failed="$(git rev-parse --git-dir)/auto-deploy-failed"

[ "$new" != "$cur" ] || exit 0
# 主機上的版本比較新（例如正在測試 dev）時不退回舊版
if git merge-base --is-ancestor "$new" "$cur"; then exit 0; fi
# 這個版本還沒有 k3s 部署檔，不能部署到這台主機
git cat-file -e "$new:deploy/gcp/deploy.sh" 2>/dev/null || exit 0
# 同一個版本失敗過就不再重試，等下一個版本
if [ "$(cat "$failed" 2>/dev/null)" = "$new" ]; then exit 0; fi
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  echo "主機上有未提交的修改，略過自動部署。" >&2
  exit 1
fi

echo "部署 ${cur:0:7} → ${new:0:7}"
if git checkout -q --detach "$new" && bash deploy/gcp/deploy.sh; then
  rm -f "$failed"
  echo "部署完成：${new:0:7}"
else
  echo "$new" > "$failed"
  echo "部署失敗，退回 ${cur:0:7}" >&2
  git checkout -q --detach "$cur" && bash deploy/gcp/deploy.sh
  exit 1
fi
