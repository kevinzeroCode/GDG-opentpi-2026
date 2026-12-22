"""死信佇列（etl.requested.dlq）檢視與重送工具。

用法：
  python -m app.dlq list [--limit N]          列出 DLQ 內容（不輸出完整 payload）
  python -m app.dlq replay <entry_id> [--force]
                                              把該筆重新送回 etl.requested，成功後從 DLQ 刪除
  python -m app.dlq purge <entry_id> [--yes]  從 DLQ 刪除單筆；未加 --yes 只顯示將刪除的內容

replay 的冪等檢查：若同一 idempotency_key 的 dedupe 鍵已存在，代表事件曾經成功處理過，
預設不重送並提示；加上 --force 會先清除 dedupe 鍵再重送。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from typing import Any

from app.services.cache_service import close_redis, get_redis

STREAM = "etl.requested"
GROUP = "etl-worker"
DLQ = f"{STREAM}.dlq"

EXIT_OK = 0
EXIT_ERROR = 1


def _describe(fields: dict[str, Any]) -> dict[str, Any]:
    """只取出除錯需要的欄位，不回傳完整 payload。"""
    try:
        envelope = json.loads(fields.get("data") or "")
    except (TypeError, json.JSONDecodeError):
        envelope = {}
    if not isinstance(envelope, dict):
        envelope = {}
    payload = envelope.get("payload")
    job = payload.get("job") if isinstance(payload, dict) else None
    return {
        "original_id": fields.get("original_id"),
        "event_type": envelope.get("event_type"),
        "idempotency_key": envelope.get("idempotency_key"),
        "job": job,
    }


def _dedupe_key(idempotency_key: str) -> str:
    return f"dedupe:{STREAM}:{GROUP}:{idempotency_key}"


async def list_dlq(r, limit: int = 20) -> list[dict[str, Any]]:
    entries = await r.xrange(DLQ, count=limit)
    return [{"entry_id": eid, **_describe(fields)} for eid, fields in entries]


async def _find(r, entry_id: str):
    found = await r.xrange(DLQ, min=entry_id, max=entry_id, count=1)
    return found[0] if found else None


async def replay(r, entry_id: str, force: bool = False) -> tuple[int, str]:
    """回傳 (exit_code, 訊息)。"""
    found = await _find(r, entry_id)
    if found is None:
        return EXIT_ERROR, f"找不到 DLQ 項目 {entry_id}"
    _, fields = found
    data = fields.get("data")
    if not data:
        return EXIT_ERROR, f"DLQ 項目 {entry_id} 沒有 data 欄位，無法重送"

    info = _describe(fields)
    key = info["idempotency_key"]
    if key:
        dedupe = _dedupe_key(key)
        if await r.exists(dedupe):
            if not force:
                return EXIT_ERROR, (
                    f"idempotency_key {key} 已被成功處理過（dedupe 鍵存在），未重送。"
                    "若確定要再次執行，請加上 --force"
                )
            await r.delete(dedupe)

    new_id = await r.xadd(STREAM, {"data": data})
    await r.xdel(DLQ, entry_id)
    return EXIT_OK, f"已重送為 {STREAM} 的 {new_id}，並從 DLQ 刪除 {entry_id}"


async def purge(r, entry_id: str, yes: bool = False) -> tuple[int, str]:
    """回傳 (exit_code, 訊息)。未加 yes 時只顯示內容，不刪除。"""
    found = await _find(r, entry_id)
    if found is None:
        return EXIT_ERROR, f"找不到 DLQ 項目 {entry_id}"
    _, fields = found
    desc = _describe(fields)
    summary = (
        f"entry_id={entry_id} original_id={desc['original_id']} "
        f"event_type={desc['event_type']} idempotency_key={desc['idempotency_key']} job={desc['job']}"
    )
    if not yes:
        return EXIT_OK, f"[預覽] 將刪除：{summary}\n未加 --yes，未實際刪除"
    await r.xdel(DLQ, entry_id)
    return EXIT_OK, f"已刪除：{summary}"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.dlq", description="etl.requested 死信佇列工具")
    sub = parser.add_subparsers(dest="command", required=True)

    p_list = sub.add_parser("list", help="列出 DLQ 內容")
    p_list.add_argument("--limit", type=int, default=20)

    p_replay = sub.add_parser("replay", help="重送單筆 DLQ 事件")
    p_replay.add_argument("entry_id")
    p_replay.add_argument("--force", action="store_true", help="略過 dedupe 檢查並清除 dedupe 鍵")

    p_purge = sub.add_parser("purge", help="刪除單筆 DLQ 事件")
    p_purge.add_argument("entry_id")
    p_purge.add_argument("--yes", action="store_true", help="確認實際刪除")
    return parser


async def _run(args: argparse.Namespace) -> int:
    r = await get_redis()
    try:
        if args.command == "list":
            rows = await list_dlq(r, limit=args.limit)
            if not rows:
                print("DLQ 是空的")
                return EXIT_OK
            for row in rows:
                print(
                    f"entry_id={row['entry_id']} original_id={row['original_id']} "
                    f"event_type={row['event_type']} idempotency_key={row['idempotency_key']} job={row['job']}"
                )
            return EXIT_OK
        if args.command == "replay":
            code, msg = await replay(r, args.entry_id, force=args.force)
        else:
            code, msg = await purge(r, args.entry_id, yes=args.yes)
        print(msg)
        return code
    finally:
        await close_redis()


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    return asyncio.run(_run(args))


if __name__ == "__main__":
    sys.exit(main())
