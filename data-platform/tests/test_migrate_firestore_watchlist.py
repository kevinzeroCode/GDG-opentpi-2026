"""#15：Firestore 自選股遷移腳本。"""
import os
import uuid
from types import SimpleNamespace

import pytest

from app.services import db_service
from scripts import migrate_firestore_watchlist as m


# ── 假的 Firestore ─────────────────────────────────────────────────────────

def _doc(path: str, data: dict | None):
    return SimpleNamespace(
        reference=SimpleNamespace(path=path),
        id=path.rsplit("/", 1)[-1],
        to_dict=lambda: data,
    )


class FakeFirestore:
    def __init__(self, docs):
        self._docs = docs

    def collection_group(self, name):
        assert name == "watchlist"
        return SimpleNamespace(stream=lambda: iter(self._docs))


def test_read_groups_by_uid_and_ignores_other_paths():
    client = FakeFirestore([
        _doc("users/u1/watchlist/2330", {"ticker": "2330"}),
        _doc("users/u1/watchlist/0050", {"ticker": "0050"}),
        _doc("users/u2/watchlist/2317", None),            # 沒有欄位 → 用文件 id
        _doc("users/u2/watchlist/blank", {"ticker": " "}),  # 空白 ticker → 用文件 id
        _doc("teams/t1/watchlist/2330", {"ticker": "2330"}),  # 不是 users 底下 → 略過
        _doc("users/u3/watchlist/x/sub/y", {"ticker": "9999"}),  # 更深層 → 略過
    ])
    assert m.read_firestore_watchlists(client) == {
        "u1": {"2330", "0050"},
        "u2": {"2317", "blank"},
    }


# ── migrate：用記憶體模擬 db_service（ON CONFLICT DO NOTHING 語意）─────────

class FakeDB:
    def __init__(self):
        self.users: dict[str, int] = {}
        self.rows: set[tuple[int, str]] = set()
        self.conflict_uids: set[str] = set()
        self.fail_tickers: set[str] = set()

    async def get_or_create(self, uid, email, email_verified=False):
        if uid in self.conflict_uids:
            raise db_service.EmailConflictError(email)
        uid_id = self.users.setdefault(uid, len(self.users) + 1)
        return {"id": uid_id, "email": email, "firebase_uid": uid}

    async def add(self, user_id, ticker, name=None):
        if ticker in self.fail_tickers:
            raise RuntimeError("db down")
        self.rows.add((user_id, ticker))

    async def get(self, user_id):
        return [{"ticker": t, "name": None} for (u, t) in sorted(self.rows) if u == user_id]

    async def existing_user_id(self, uid):
        return self.users.get(uid)


@pytest.fixture
def fake_db(monkeypatch):
    fdb = FakeDB()
    monkeypatch.setattr(db_service, "get_or_create_user_by_firebase_uid", fdb.get_or_create)
    monkeypatch.setattr(db_service, "add_to_watchlist_for_user", fdb.add)
    monkeypatch.setattr(db_service, "get_watchlist_for_user", fdb.get)
    monkeypatch.setattr(m, "_existing_user_id", fdb.existing_user_id)
    return fdb


def _lookup(identities: dict):
    async def lookup(uid):
        return identities.get(uid)
    return lookup


IDS = {"u1": ("a@example.com", True), "u2": ("b@example.com", False)}
WATCHLISTS = {"u1": {"2330", "0050"}, "u2": {"2330"}}


async def test_migrate_writes_rows_and_reports_counts(fake_db):
    results = await m.migrate(WATCHLISTS, _lookup(IDS))
    by_uid = {r.uid: r for r in results}
    assert by_uid["u1"].firestore == by_uid["u1"].postgres == {"2330", "0050"}
    assert by_uid["u2"].postgres == {"2330"}
    assert not any(r.failed for r in results)
    assert len(fake_db.users) == 2


async def test_migrate_is_idempotent(fake_db):
    await m.migrate(WATCHLISTS, _lookup(IDS))
    rows_after_first = set(fake_db.rows)
    results = await m.migrate(WATCHLISTS, _lookup(IDS))
    assert fake_db.rows == rows_after_first
    assert len(fake_db.users) == 2
    assert not any(r.failed for r in results)


async def test_one_user_failing_does_not_stop_others(fake_db):
    fake_db.conflict_uids.add("u1")
    results = await m.migrate(WATCHLISTS, _lookup(IDS))
    by_uid = {r.uid: r for r in results}
    assert by_uid["u1"].failed and "Email" in by_uid["u1"].status
    assert by_uid["u2"].postgres == {"2330"} and not by_uid["u2"].failed


async def test_partial_write_is_reported_as_failure(fake_db):
    fake_db.fail_tickers.add("0050")
    results = await m.migrate({"u1": {"0050"}}, _lookup(IDS))
    assert results[0].failed and "RuntimeError" in results[0].status


async def test_missing_firebase_user_is_skipped(fake_db):
    results = await m.migrate({"gone": {"2330"}}, _lookup({}))
    assert results[0].status.startswith("skipped")
    assert results[0].failed
    assert fake_db.rows == set() and fake_db.users == {}


async def test_dry_run_writes_nothing(fake_db):
    results = await m.migrate(WATCHLISTS, _lookup(IDS), dry_run=True)
    assert fake_db.rows == set() and fake_db.users == {}
    assert all(r.missing == r.firestore for r in results)


def test_report_prints_counts(capsys):
    r = m.UserResult(uid="u1", email="a@example.com", firestore={"2330", "0050"}, postgres={"2330"})
    m.print_report([r], dry_run=False)
    out = capsys.readouterr().out
    assert "u1" in out and "缺 ['0050']" in out
    assert "Firestore 2 筆，PostgreSQL 1 筆" in out


def test_main_requires_credentials(monkeypatch):
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
    with pytest.raises(SystemExit):
        m.main([])


# ── 真的 PostgreSQL（設定 TEST_DATABASE_DSN 才執行）────────────────────────

needs_db = pytest.mark.skipif(not os.environ.get("TEST_DATABASE_DSN"), reason="未設定 TEST_DATABASE_DSN")


@pytest.fixture
async def db(monkeypatch):
    import asyncpg
    pool = await asyncpg.create_pool(os.environ["TEST_DATABASE_DSN"], min_size=1, max_size=4)
    monkeypatch.setattr(db_service, "_pool", pool)
    await db_service.ensure_watchlist_table()
    await db_service.create_users_table()
    await db_service.ensure_user_watchlist_schema()
    uids: list[str] = []
    yield pool, uids
    # watchlist.user_id 是 ON DELETE CASCADE
    await pool.execute("DELETE FROM app_users WHERE firebase_uid = ANY($1::text[])", uids)
    await pool.close()


@needs_db
async def test_real_db_rerun_keeps_counts_equal(db):
    pool, uids = db
    uid = f"test-{uuid.uuid4().hex[:12]}"
    uids.append(uid)
    tickers = {f"T{uuid.uuid4().hex[:6]}" for _ in range(3)}
    lookup = _lookup({uid: (f"{uid}@example.com", True)})

    first = await m.migrate({uid: tickers}, lookup)
    second = await m.migrate({uid: tickers}, lookup)

    assert first[0].postgres == second[0].postgres == tickers
    user_id = await pool.fetchval("SELECT id FROM app_users WHERE firebase_uid=$1", uid)
    assert await pool.fetchval("SELECT count(*) FROM watchlist WHERE user_id=$1", user_id) == 3


@needs_db
async def test_real_db_schema_check(db):
    pool, _ = db
    problems = await m.check_schema(pool)
    # 在 #13 合併前，watchlist 主鍵仍是 ticker，這條會被擋下；其餘條件應已滿足
    assert all("#13" in p for p in problems)
