#!/usr/bin/env bash
# 查看與還原資料庫備份（在主機上執行）。
#   bash deploy/gcp/restore-db.sh                    # 列出備份
#   bash deploy/gcp/restore-db.sh <檔名>             # 試還原到臨時資料庫並列出筆數，不影響正式資料
#   bash deploy/gcp/restore-db.sh <檔名> --replace   # 取代正式資料；原本的資料庫會改名保留
# 立刻備份一次：kubectl -n qd create job --from=cronjob/postgres-backup backup-now
set -euo pipefail
export KUBECONFIG="${KUBECONFIG:-$HOME/.kube/config}"
DB="${DB:-stockdb}"

pv="$(kubectl -n qd get pvc postgres-backup -o jsonpath='{.spec.volumeName}')"
[ -n "$pv" ] || { echo "還沒有任何備份。" >&2; exit 1; }
dir="$(kubectl get pv "$pv" -o jsonpath='{.spec.hostPath.path}{.spec.local.path}')"

if [ $# -eq 0 ]; then
  sudo find "$dir" -name '*.dump' -printf '%f  %kK\n' | sort -r
  exit 0
fi

file="$dir/$(basename "$1")"
sudo test -f "$file" || { echo "找不到備份：$1" >&2; exit 1; }

pg() { kubectl -n qd exec -i deploy/postgres -- "$@"; }
restore_into() {
  pg createdb -U postgres "$1"
  sudo cat "$file" | pg pg_restore -U postgres -d "$1" --no-owner --exit-on-error
}
counts() {
  for t in $(pg psql -U postgres -d "$1" -Atc "select tablename from pg_tables where schemaname='public' order by 1" </dev/null); do
    printf '  %-28s %s\n' "$t" "$(pg psql -U postgres -d "$1" -Atc "select count(*) from \"$t\"" </dev/null)"
  done
}

if [ "${2:-}" != "--replace" ]; then
  tmp="restore_check_$(date +%s)"
  trap 'pg dropdb -U postgres --if-exists "$tmp" </dev/null' EXIT
  restore_into "$tmp"
  echo "試還原成功，備份內容："
  counts "$tmp"
  exit 0
fi

old="${DB}_before_$(date +%Y%m%d_%H%M%S)"
read -r -p "會用 $(basename "$file") 取代 $DB，原本的資料庫改名為 $old。輸入 yes 繼續：" ans
[ "$ans" = yes ] || { echo "已取消，沒有變更。"; exit 0; }

# 先還原到新的資料庫，成功後才切換；中途失敗時正式資料不受影響
pg dropdb -U postgres --if-exists "${DB}_new" </dev/null
restore_into "${DB}_new"
if [ "$DB" = stockdb ]; then
  trap 'kubectl -n qd scale deploy/data-platform deploy/worker --replicas=1' EXIT
  kubectl -n qd scale deploy/data-platform deploy/worker --replicas=0
  kubectl -n qd wait --for=delete pod -l 'app in (data-platform,worker)' --timeout=90s
fi
pg psql -U postgres -d postgres -v ON_ERROR_STOP=1 -q <<SQL
select pg_terminate_backend(pid) from pg_stat_activity where datname = '$DB';
alter database "$DB" rename to "$old";
alter database "${DB}_new" rename to "$DB";
SQL
echo "已還原。原本的資料庫保留為 $old，確認無誤後可用 dropdb 刪除。"
counts "$DB"
