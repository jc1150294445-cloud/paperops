"""Project-scoped notes and on-demand weekly reports. No external model requests."""
import json
import re
from contextlib import closing
from datetime import date, timedelta

from app.core.db import connect_db, timestamp
from app.services import is_int32, write_transaction


def memories(paper_id, enabled_only=False):
    if not is_int32(paper_id):
        return []
    with closing(connect_db()) as conn, conn.cursor() as cursor:
        cursor.execute("""
            SELECT * FROM project_memories WHERE paper_id = %s AND (NOT %s OR enabled)
            ORDER BY id DESC
        """, (paper_id, enabled_only))
        return cursor.fetchall()


def change_memory(paper_id, entry, memory_id=None):
    if not is_int32(paper_id) or (memory_id is not None and not is_int32(memory_id)):
        return None
    with write_transaction() as conn, conn.cursor() as cursor:
        if entry is None:
            cursor.execute("DELETE FROM project_memories WHERE paper_id=%s AND id=%s RETURNING id",
                           (paper_id, memory_id))
        elif memory_id is None:
            cursor.execute("""
                INSERT INTO project_memories(paper_id, category, content, enabled, created_at)
                SELECT id, %s, %s, %s, %s FROM papers WHERE id=%s RETURNING *
            """, (entry.category, entry.content, entry.enabled, timestamp(), paper_id))
        else:
            cursor.execute("""
                UPDATE project_memories SET category=%s, content=%s, enabled=%s
                WHERE paper_id=%s AND id=%s RETURNING *
            """, (entry.category, entry.content, entry.enabled, paper_id, memory_id))
        return cursor.fetchone()


def _terms(text):
    words = re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]+", text.lower())
    return {term for word in words for term in (
        [word] if word.isascii() else [word[i:i+2] for i in range(len(word)-1)]
    )}


def recall(paper_id, message):
    query = _terms(message)
    entries = memories(paper_id, enabled_only=True)
    entries.sort(key=lambda row: len(query & _terms(row["content"])), reverse=True)
    return [{k: item[k] for k in ("id", "category", "content")} for item in entries[:5]]


def _line(value):
    return " ".join(str(value).split()).replace("&", "&amp;").replace("<", "&lt;").replace(
        "[", "&#91;").replace("]", "&#93;")


def weekly(paper_id, day):
    if not is_int32(paper_id) or not date(1900, 1, 1) <= day <= date(9998, 12, 31):
        return None
    start = day - timedelta(days=day.weekday())
    end = start + timedelta(days=7)
    params = (paper_id, start.isoformat(), end.isoformat())
    with closing(connect_db()) as conn, conn.cursor() as cursor:
        conn.set_session(isolation_level="REPEATABLE READ", readonly=True)
        cursor.execute("SELECT code, title FROM papers WHERE id=%s", (paper_id,))
        paper = cursor.fetchone()
        if not paper:
            return None
        cursor.execute("""
            SELECT id, run_code, setup_summary, metrics, conclusion FROM experiment_logs
            WHERE paper_id=%s AND created_at >= %s AND created_at < %s ORDER BY id
        """, params)
        runs = cursor.fetchall()
        cursor.execute("""
            SELECT id, title FROM paper_documents
            WHERE paper_id=%s AND created_at >= %s AND created_at < %s ORDER BY id
        """, params)
        docs = cursor.fetchall()
        cursor.execute("""
            SELECT id, title, completed_on FROM tasks
            WHERE paper_id=%s AND completed_on >= %s AND completed_on < %s AND status='done'
            ORDER BY completed_on, id
        """, (paper_id, start, end))
        done = cursor.fetchall()
        cursor.execute("""
            SELECT id, title, priority, due_date FROM tasks WHERE paper_id=%s AND status='todo'
            ORDER BY due_date NULLS LAST, priority DESC, id
        """, (paper_id,))
        todo = cursor.fetchall()
    through = end - timedelta(days=1)
    lines = [f"# 科研周报 · {_line(paper['code'])}", f"{start} 至 {through} · {_line(paper['title'])}",
             "", f"新增 {len(runs)} 次实验，归档 {len(docs)} 份资料，完成 {len(done)} 项任务。"]

    def section(title, rows):
        lines.extend(["", "## " + title, ""])
        lines.extend(["- " + r for r in rows] or ["暂无记录"])

    def experiment(r):
        metrics = "，".join(f"{k}={json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v}"
                            for k, v in (r["metrics"] or {}).items())
        return _line(" · ".join(filter(None, [f"{r['run_code']} (#{r['id']})", r["setup_summary"],
                                               metrics, r["conclusion"]])))

    def task(t):
        return f"P{t['priority']} {_line(t['title'])}（#{t['id']} · {t['due_date'] or '未排期'}）"

    section("本周实验与已记录结论", map(experiment, runs))
    section("新增资料", (f"#{d['id']} {_line(d['title'])}" for d in docs))
    section("本周完成", (f"{t['completed_on']} · #{t['id']} {_line(t['title'])}" for t in done))
    section("截至周末应完成、当前仍未完成", (task(t) for t in todo if t["due_date"] and t["due_date"] < end))
    section("下周计划", (task(t) for t in todo if t["due_date"] and end <= t["due_date"] < end + timedelta(days=7)))
    section("待排期", (task(t) for t in todo if not t["due_date"]))
    lines.extend(["", "按当前项目记录生成。完成项按最后一次完成日期统计，旧记录无完成日期时不计。"])
    return {"start": start, "end": through, "markdown": "\n".join(lines),
            "counts": {"experiments": len(runs), "documents": len(docs), "completed": len(done)}}
