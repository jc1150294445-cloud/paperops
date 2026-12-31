import math
import re
import unicodedata
from collections import Counter

from psycopg2 import errors, sql
from psycopg2.extras import execute_values

from app.core import cache, db_pool
from app.core.db import timestamp
from app.schemas.document import DocumentCreate
from app.services import access, hybrid, lexical_index, quality, vector_service
from app.services import (
    PaperNotFoundError,
    check_paper_id_range,
    filtered_query,
    is_int32,
    write_transaction,
)


WINDOW = 480
OVERLAP = 80


MARKDOWN = re.compile(r"^#{1,3}\s+(.+?)(?:\s+#+)?$")
HEADING = re.compile(
    r"(?:第[一二三四五六七八九十百零〇\d]+(?:章|节|部分)|[一二三四五六七八九十]+[、.]"
    r"|\d+(?:\.\d+)*(?:、|\.(?!\d)|\s+(?![%％]))"
    r"|(?:审稿意见|审稿人意见|Reviewer comments?)\s*[:：]"
    r"|(?:审稿意见|审稿人|意见|问题|建议|Reviewer|Comment|Section)\s*#?\s*[一二三四五六七八九十\d]+)"
    r"[^。！？!?]*|摘要|引言|前言|相关工作|研究方法|方法|实验设置|实验结果|结果|讨论|结论|参考文献"
    r"|审稿意见|审稿人意见|Abstract|Introduction|Methods?|Results?|Discussion|Conclusion|References",
    re.IGNORECASE,
)


def heading_title(line: str):
    match = MARKDOWN.fullmatch(line)
    if match:
        return match[1].strip()[:200]
    if len(line) <= 200 and HEADING.fullmatch(line):
        return line
    return None


def split_section(lines):
    """保留节内的换行，优先在自然段边界换块，超长段落才使用重叠窗口。"""
    pending = ""
    for line in lines:
        if len(pending) + 1 + len(line) > WINDOW and pending:
            yield pending.rstrip()
            pending = ""
        if len(line) <= WINDOW:
            pending = f"{pending}\n{line}" if pending else line
            continue
        for start in range(0, len(line), WINDOW - OVERLAP):
            yield line[start:start + WINDOW]
            if start + WINDOW >= len(line):
                break
    if pending:
        yield pending.rstrip()


def split_document(content: str):
    title = None
    lines = []
    for line in content.splitlines():
        heading = heading_title(line.strip())
        if heading is None:
            if lines or line.strip():
                lines.append(line.rstrip())
            continue
        if title or lines:
            for text in split_section(lines or [title]):
                yield title or "正文", text
        title = heading
        lines = []
    if title or lines:
        for text in split_section(lines or [title]):
            yield title or "正文", text


def backfill_section_titles(cursor, example_titles):
    # 旧版本按行切分。只补空标题，历史引用的片段编号和原文保持有效。
    cursor.execute("""
        SELECT id, document_id, content FROM document_chunks
        WHERE section_title = '' ORDER BY document_id, chunk_index
    """)
    previous_id = None
    updates = []
    for row in cursor.fetchall():
        if row["document_id"] != previous_id:
            previous_id = row["document_id"]
            title = "正文"
        text = row["content"].strip()
        title = heading_title(text) or example_titles.get(text) or title
        updates.append((row["id"], title))
    if updates:
        execute_values(cursor, """
            UPDATE document_chunks AS c SET section_title = v.title
            FROM (VALUES %s) AS v(id, title) WHERE c.id = v.id
        """, updates)


def create_document(document: DocumentCreate, *, connection=None):
    check_paper_id_range(document.paper_id)
    created_at = timestamp()
    try:
        with write_transaction(connection) as conn, conn.cursor() as cursor:
            # 原文和全部片段共用事务，任一批次失败时一起回滚。
            cursor.execute("""
                INSERT INTO paper_documents (paper_id, title, doc_type, content, created_at)
                VALUES (%s, %s, %s, %s, %s) RETURNING *
            """, (document.paper_id, document.title, document.doc_type, document.content, created_at))
            row = cursor.fetchone()
            chunks = [
                (row["id"], row["paper_id"], index, title, text, created_at)
                for index, (title, text) in enumerate(split_document(document.content), start=1)
            ]
            execute_values(cursor, """
                INSERT INTO document_chunks (document_id, paper_id, chunk_index, section_title, content, created_at)
                VALUES %s
            """, chunks)
            return {**row, "chunk_count": len(chunks)}
    except errors.ForeignKeyViolation as error:
        raise PaperNotFoundError from error


def list_documents(paper_id: int | None = None, doc_type: str | None = None):
    if paper_id is not None and not is_int32(paper_id):
        return []
    return cached_read("list", [paper_id, doc_type], _list_documents, paper_id=paper_id)


def cached_read(operation, arguments, load, *, paper_id):
    allowed = access.projects()
    if paper_id is not None:
        if allowed is not None and paper_id not in allowed:
            return []
        scope = [paper_id]
    else:
        scope = allowed
    if scope == []:
        return []

    with db_pool.connection() as conn, conn.cursor() as cursor:
        # 版本、正文和检索片段使用同一个快照。旧请求晚写入也只会写到旧键。
        conn.set_session(readonly=True, isolation_level="REPEATABLE READ")
        query = "SELECT paper_id, version::text AS version FROM paper_document_revisions"
        if scope is None:
            cursor.execute(query + " ORDER BY paper_id")
        else:
            cursor.execute(query + " WHERE paper_id = ANY(%s::integer[]) ORDER BY paper_id", (scope,))
        versions = [(r["paper_id"], r["version"]) for r in cursor.fetchall()]
        if not versions:
            return []
        revision = ["paper-v2", versions]
        if operation in ("search-e5-v1", "review-e5-v1"):
            revision.append(vector_service.cache_version(arguments[-1]))

        def read():
            if operation == "search-e5-v1":
                return load(cursor, *arguments, versions=versions)
            return load(cursor, *arguments)

        return cache.documents.read(revision, operation, arguments, read)


def _list_documents(cursor, paper_id, doc_type):
    # 列表只返回元数据，打开详情时再读取正文。
    query, params = filtered_query(sql.SQL("""
        SELECT id, paper_id, title, doc_type, created_at, source_doi, source_url,
               (SELECT COUNT(*) FROM document_chunks WHERE document_id = d.id) AS chunk_count,
               ARRAY(SELECT section_title FROM document_chunks WHERE document_id = d.id
                     GROUP BY section_title ORDER BY MIN(chunk_index)) AS sections
        FROM paper_documents d
    """), {"paper_id": paper_id, "doc_type": doc_type})
    cursor.execute(query, params)
    return cursor.fetchall()


def get_document(doc_id: int):
    if not is_int32(doc_id):
        return None
    with db_pool.connection() as conn, conn.cursor() as cursor:
        # 单条查询同时返回原文和实际片段数量。
        cursor.execute("""
            SELECT d.*, (SELECT COUNT(*) FROM document_chunks WHERE document_id = d.id) AS chunk_count
            FROM paper_documents d WHERE id = %s
        """, (doc_id,))
        return cursor.fetchone()


def get_document_outline(doc_id: int):
    if not is_int32(doc_id):
        return None
    # 只取预览和定位字段，保留分散在不同位置的同名章节。
    with db_pool.connection() as conn, conn.cursor() as cursor:
        cursor.execute("""
            SELECT d.id, d.title, d.paper_id, d.doc_type, d.created_at,
                   c.section_title, c.chunk_index, LEFT(c.content, 120) AS preview
            FROM paper_documents d LEFT JOIN document_chunks c ON c.document_id = d.id
            WHERE d.id = %s ORDER BY c.chunk_index
        """, (doc_id,))
        rows = cursor.fetchall()
    if not rows:
        return None
    info = {key: rows[0][key] for key in ("id", "title", "paper_id", "doc_type", "created_at")}
    sections = []
    for row in rows:
        index = row["chunk_index"]
        if index is None:
            continue
        title = row["section_title"] or "正文"
        if not sections or sections[-1]["section_title"] != title:
            sections.append({
                "section_title": title, "start_chunk": index, "end_chunk": index,
                "chunk_count": 1, "preview": row["preview"],
            })
        else:
            sections[-1]["end_chunk"] = index
            sections[-1]["chunk_count"] += 1
    return {**info, "sections": sections, "chunk_count": sum(s["chunk_count"] for s in sections)}


def read_document_section(
    document_id: int, section_title: str | None = None,
    start_chunk: int | None = None, end_chunk: int | None = None,
):
    if not is_int32(document_id):
        return None
    for index in (start_chunk, end_chunk):
        if index is not None and (not is_int32(index) or index < 1):
            return None
    # 编号是文档内的闭区间。数据库端截断，避免大段正文进入模型上下文。
    statement = """
        SELECT d.id AS document_id, d.title AS document_title, d.paper_id, d.doc_type,
               c.section_title, c.chunk_index, c.content
        FROM document_chunks c JOIN paper_documents d ON d.id = c.document_id
        WHERE c.document_id = %s
    """
    params = [document_id]
    if section_title is not None:
        statement += " AND c.section_title = %s"
        params.append(section_title)
    if start_chunk is not None:
        statement += " AND c.chunk_index >= %s"
        params.append(start_chunk)
    if end_chunk is not None:
        statement += " AND c.chunk_index <= %s"
        params.append(end_chunk)
    with db_pool.connection() as conn, conn.cursor() as cursor:
        cursor.execute(statement + " ORDER BY c.chunk_index LIMIT 10", params)
        return cursor.fetchall() or None


def delete_document(doc_id: int):
    if not is_int32(doc_id):
        return None
    with write_transaction() as conn, conn.cursor() as cursor:
        # 外键负责级联清理片段。
        cursor.execute("DELETE FROM paper_documents WHERE id = %s RETURNING id", (doc_id,))
        row = cursor.fetchone()
        return row["id"] if row else None


def tokenize(text: str, single_chars: set[str]):
    """英文和实验编号保留完整词，中文按相邻双字匹配，长英文词补充三元组。"""
    normalized = unicodedata.normalize("NFKC", text).casefold()
    for word in re.findall(r"[\u3400-\u9fff]+|[a-z0-9]+", normalized):
        if word[0].isascii():
            yield word
            if len(word) >= 4 and word.isalpha():
                for i in range(len(word) - 2):
                    yield "~" + word[i:i + 3]
        else:
            for i in range(len(word) - 1):
                yield word[i:i + 2]
            for char in word:
                if char in single_chars:
                    yield char


def rank_chunks(rows, query: str, top_k: int, *, lexical_only=False):
    if not rows:
        return []
    normalized = unicodedata.normalize("NFKC", query).casefold()
    single_chars = {normalized} if len(normalized) == 1 else set()
    terms = sorted(set(tokenize(query, single_chars)))
    if not terms:
        return []

    # 仅在本次 SQL 筛选出的语料内统计词频、文档频率和平均长度。
    frequencies = []
    document_frequency = Counter()
    for row in rows:
        counts = Counter(tokenize(row["snippet"], single_chars))
        title_terms = set(tokenize(row["section_title"], single_chars))
        frequencies.append((counts, title_terms))
        document_frequency.update(counts.keys() | title_terms)

    size = len(rows)
    average = sum(counts.total() for counts, _ in frequencies) / size or 1
    k1, b = 1.5, 0.75
    hits = []
    for row, (counts, title_terms) in zip(rows, frequencies):
        length_factor = k1 * (1 - b + b * counts.total() / average)
        score = 0.0
        for term in terms:
            frequency = counts[term]
            if not frequency and term not in title_terms:
                continue
            df = document_frequency[term]
            idf = math.log1p((size - df + 0.5) / (df + 0.5))
            weight = 0.25 if term.startswith("~") else 1.0
            score += weight * idf * frequency * (k1 + 1) / (frequency + length_factor)
            if term in title_terms:
                score += 2 * weight * idf
        if score:
            hits.append({**row, "score": round(score, 6)})
    hits.sort(key=lambda hit: (-hit["score"], hit["document_id"], hit["chunk_index"]))
    if lexical_only:
        return hits[:top_k]
    return hybrid.fuse(rows, query, hits, top_k)


def search_documents(query: str, paper_id: int | None = None, top_k: int = 5, doc_type=None, strategy="auto"):
    if paper_id is not None and not is_int32(paper_id):
        return []
    if not is_int32(top_k) or not 1 <= top_k <= 10:
        raise ValueError("top_k 必须在 1 到 10 之间")
    selected = vector_service.mode(strategy)
    return cached_read("search-e5-v1", [query, paper_id, top_k, doc_type, selected],
                       _search_documents, paper_id=paper_id)


def verified_search(query, paper_id=None, top_k=5, doc_type=None, strategy="auto"):
    if not is_int32(top_k) or not 1 <= top_k <= 10:
        raise ValueError("top_k 必须在 1 到 10 之间")

    def candidates(text):
        return search_documents(text, paper_id, 10, doc_type, strategy)

    return quality.verify(query, top_k, candidates)


def _read_chunks(cursor, paper_id, doc_type, keys=None):
    if keys is not None and not keys:
        return []
    # 回表时仍由 SQL 检查项目权限、指定论文和类型，不能仅凭命中的编号取正文。
    statement = """
        SELECT c.document_id, c.paper_id, d.title AS document_title, d.doc_type,
               c.section_title, c.chunk_index, c.content AS snippet
        FROM document_chunks c JOIN paper_documents d
          ON d.id = c.document_id AND d.paper_id = c.paper_id
    """
    conditions, params = [], []
    allowed = access.projects()
    if allowed is not None:
        conditions.append("c.paper_id=ANY(%s::integer[])")
        params.append(allowed)
    if paper_id is not None:
        conditions.append("c.paper_id = %s")
        params.append(paper_id)
    if doc_type is not None:
        conditions.append("d.doc_type = %s")
        params.append(doc_type)
    if keys is not None:
        conditions.append("(c.document_id,c.chunk_index) IN %s")
        params.append(tuple(keys))
    if conditions:
        statement += " WHERE " + " AND ".join(conditions)
    cursor.execute(statement, params)
    return cursor.fetchall()


def _search_documents(cursor, query, paper_id, top_k, doc_type, strategy, *, versions=None):
    def fetch(keys=None):
        return _read_chunks(cursor, paper_id, doc_type, keys)

    rows, sparse = None, []
    if strategy != "vector":
        limit = top_k if strategy == "keyword" else vector_service.DEPTH
        text = unicodedata.normalize("NFKC", query).casefold()
        # 单字中文查询会改变整库的分词长度，沿用原始算法。无版本的离线评测也不共享索引。
        if versions and len(text) > 1:
            scope = (tuple(versions), paper_id, doc_type)
            index, rows = lexical_index.get_or_build(scope, fetch, tokenize)
        else:
            index, rows = None, fetch()
        if index is not None:
            terms = sorted(set(tokenize(query, set())))
            if terms:
                sparse = index.search(query, terms, limit, fetch)
        else:
            sparse = rank_chunks(rows, query, limit)
    return vector_service.combine(cursor, rows, sparse, query, top_k, strategy, paper_id, doc_type,
                                  fetch=fetch)


def review_sources(paper_id, document_ids, query):
    """按篇独立取证。只允许同一项目下的参考文献，避免草稿和审稿意见混入。"""
    if (paper_id is None or not is_int32(paper_id) or not 2 <= len(document_ids) <= 5
            or len(set(document_ids)) != len(document_ids)
            or not all(is_int32(i) for i in document_ids)):
        return []
    return cached_read("review-e5-v1", [paper_id, document_ids, query, vector_service.mode()],
                       _review_sources, paper_id=paper_id)


def _review_sources(cursor, paper_id, document_ids, query, strategy):
    cursor.execute("""
        SELECT c.document_id, d.title AS document_title, d.source_doi, c.section_title,
               c.chunk_index, c.content AS snippet
        FROM document_chunks c JOIN paper_documents d
          ON d.id = c.document_id AND d.paper_id = c.paper_id
        WHERE d.paper_id = %s AND d.doc_type = %s AND d.id = ANY(%s)
        ORDER BY c.document_id, c.chunk_index
    """, (paper_id, "reference", document_ids))
    groups = {i: [] for i in document_ids}
    for row in cursor.fetchall():
        groups[row["document_id"]].append(row)
    if not all(groups.values()):
        return []
    evidence = []
    for document_id, rows in groups.items():
        selected = {}
        sparse = rank_chunks(rows, query, vector_service.DEPTH)
        for hit in vector_service.combine(cursor, rows, sparse, query, 2, strategy, paper_id,
                                          "reference", document_id):
            selected[hit["chunk_index"]] = hit
        for prompt, count in [("Abstract 摘要 研究方法", 1),
                              ("数据集 基线 实验结果 消融实验 评价指标", 2), ("局限性 conclusion 结论", 1)]:
            for hit in rank_chunks(rows, prompt, count):
                selected[hit["chunk_index"]] = hit
        if not selected:
            selected[1] = rows[0]
        evidence.extend(selected.values())
    return evidence
