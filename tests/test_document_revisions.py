"""项目级缓存的可见范围、升级、事务和并发检查。"""
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import fakeredis
import pytest

from app.core import cache, db, db_pool
from app.schemas.document import DocumentCreate
from app.schemas.paper import PaperCreate
from app.services import access, document_service as docs, paper_service, write_transaction


@pytest.fixture
def local(monkeypatch):
    backend = cache.DocumentCache()
    monkeypatch.setattr(cache, "documents", backend)
    return backend


def add(pid=1, text="柠檬薄荷"):
    return docs.create_document(DocumentCreate(paper_id=pid, title=text, content=text, doc_type="reference"))


def versions():
    with db_pool.connection() as conn, conn.cursor() as cur:
        cur.execute("SELECT paper_id,version::text AS v FROM paper_document_revisions")
        return {r["paper_id"]: r["v"] for r in cur.fetchall()}


@pytest.mark.parametrize("shared", [False, True])
def test_scoped_cache_and_global_search(client, monkeypatch, shared):
    remote = fakeredis.FakeRedis() if shared else None
    backend = cache.DocumentCache(remote)
    monkeypatch.setattr(cache, "documents", backend)
    ids = [add(2, text)["id"] for text in ("降雨观测", "降雨结果")]

    def read_b():
        return (docs.list_documents(2), docs.search_documents("降雨", 2), docs.review_sources(2, ids, "降雨"))

    before = read_b()
    assert all(before)
    assert not docs.search_documents("柠檬薄荷", 1)
    assert not docs.search_documents("柠檬薄荷")
    count = len(docs.list_documents())
    new = add()
    if shared:
        backend = cache.DocumentCache(remote)
        monkeypatch.setattr(cache, "documents", backend)
    assert read_b() == before
    assert backend.snapshot()["redis_hits" if shared else "local_hits"] == 3
    assert len(docs.list_documents()) == count + 1
    for pid in (1, None):
        assert docs.search_documents("柠檬薄荷", pid)[0]["document_id"] == new["id"]


def test_scope_follows_membership_and_denies_unrelated_review(local):
    ids = [add(2, t)["id"] for t in ("柠檬一", "柠檬二")]
    assert docs.review_sources(2, ids, "柠檬")
    token = access.current.set(access.Principal(9, "reader", False, {1: "viewer"}, "test"))
    try:
        own = docs.list_documents()
        assert {r["paper_id"] for r in own} == {1}
        add(2)
        assert docs.list_documents() == own and local.snapshot()["local_hits"] == 1
        assert docs.list_documents(2) == docs.review_sources(2, ids, "柠檬") == []
        access.current.set(access.Principal(9, "reader", False, {1: "viewer", 2: "viewer"}, "test"))
        assert {r["paper_id"] for r in docs.list_documents()} == {1, 2}
        access.current.set(access.Principal(9, "reader", False, {}, "test"))
        assert docs.list_documents() == []
    finally:
        access.current.reset(token)


def test_rollback_and_zero_row_write_leave_versions_unchanged(local):
    original = versions()
    before = docs.list_documents(1)
    with db_pool.connection() as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM paper_documents WHERE paper_id=%s", (1,))
        conn.rollback()
    with write_transaction() as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM document_chunks WHERE paper_id=%s", (-1,))
    assert versions() == original
    assert docs.list_documents(1) == before and local.snapshot()["local_hits"] == 1


def test_parallel_writes_to_different_projects_do_not_block(client):
    before = versions()
    with db_pool.connection() as a, a.cursor() as first:
        first.execute("UPDATE document_chunks SET content=%s WHERE paper_id=1", ("项目甲",))
        with write_transaction() as b, b.cursor() as second:
            second.execute("SET LOCAL lock_timeout = '1s'")
            second.execute("UPDATE document_chunks SET content=%s WHERE paper_id=2", ("项目乙",))
        assert versions()[1] == before[1]
        a.commit()
    assert all(versions()[pid] != before[pid] for pid in (1, 2))


def test_late_fill_never_overwrites_current_result(client, local, monkeypatch):
    entered, resume = Event(), Event()
    original = docs._list_documents

    def slow(cur, *args):
        entered.set()
        assert resume.wait(8)
        return original(cur, *args)

    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            with monkeypatch.context() as changes:
                changes.setattr(docs, "_list_documents", slow)
                old = pool.submit(docs.list_documents, 1)
                assert entered.wait(5)
            added = add()
        finally:
            resume.set()
        assert added["id"] not in {r["id"] for r in old.result(timeout=5)}
    latest = docs.list_documents(1)
    assert added["id"] in {r["id"] for r in latest}
    assert docs.list_documents(1) == latest and local.snapshot()["local_hits"] == 1


def test_move_and_delete_refresh_only_affected_projects(local):
    third = paper_service.create_paper(PaperCreate(code="EXTRA", title="第三篇"))["id"]
    item = add()
    before = versions()
    for pid in (1, 2, third):
        docs.list_documents(pid)
    with write_transaction() as conn, conn.cursor() as cur:
        cur.execute("UPDATE paper_documents SET paper_id=2 WHERE id=%s", (item["id"],))
        cur.execute("UPDATE document_chunks SET paper_id=2 WHERE document_id=%s", (item["id"],))
    after = versions()
    assert {pid for pid in before if before[pid] != after[pid]} == {1, 2}
    assert not docs.search_documents("柠檬薄荷", 1)
    assert docs.search_documents("柠檬薄荷", 2)[0]["document_id"] == item["id"]
    assert docs.list_documents(third) == [] and local.snapshot()["local_hits"] == 1
    add(third)
    assert docs.list_documents(third)
    with write_transaction() as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM papers WHERE id=%s", (third,))
    assert third not in versions() and docs.list_documents(third) == []


def test_bulk_update_truncate_and_restart(local):
    before = versions()
    with write_transaction() as conn, conn.cursor() as cur:
        cur.execute("UPDATE document_chunks SET content=%s", ("统一测试",))
    after = versions()
    assert all(before[k] != after[k] for k in (1, 2))
    db.init_db()
    assert versions() == after
    assert docs.search_documents("统一测试")
    with write_transaction() as conn, conn.cursor() as cur:
        cur.execute("TRUNCATE document_chunks CASCADE")
    assert all(versions()[k] != after[k] for k in (1, 2))
    assert not docs.search_documents("统一测试")


def test_upgrade_fills_missing_revisions_and_removes_legacy_trigger(local):
    before = versions()
    with write_transaction() as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM paper_document_revisions WHERE paper_id=1")
        cur.execute("""
            CREATE OR REPLACE FUNCTION legacy_test_trigger() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION 'old trigger fired'; END $$
        """)
        cur.execute("""
            CREATE TRIGGER bump_docs AFTER INSERT ON paper_documents
            FOR EACH STATEMENT EXECUTE FUNCTION legacy_test_trigger()
        """)
    db.init_db()
    assert set(versions()) == {1, 2} and versions()[2] == before[2]
    assert add()["id"]
    with write_transaction() as conn, conn.cursor() as cur:
        cur.execute("DROP FUNCTION legacy_test_trigger()")
