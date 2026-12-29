"""按 DOI 查开放版本。仅向固定源请求 PDF，不接受用户或模型提供的下载地址。"""
import re
from contextlib import closing
from threading import BoundedSemaphore
from time import monotonic
from urllib.parse import quote

import httpx
from psycopg2.errors import UniqueViolation

from app.core.db import connect_db
from app.schemas.document import DocumentCreate
from app.services import (PaperNotFoundError, check_paper_id_range, document_service,
                          file_service, paper_service, write_transaction)
from app.services.literature_service import clean


SLOTS = BoundedSemaphore(2)
PDF = re.compile(
    r"https://(?:arxiv\.org/pdf/(?:[0-9]{4}\.[0-9]{4,5}|[a-z-]+/[0-9]{7})(?:v[0-9]+)?(?:\.pdf)?"
    r"|aclanthology\.org/[a-zA-Z0-9._-]+\.pdf"
    r"|openreview\.net/pdf\?id=[a-zA-Z0-9_-]+"
    r"|proceedings\.mlr\.press/v[0-9]+/[\w-]+/[\w-]+\.pdf"
    r"|proceedings\.neurips\.cc/paper(?:_files)?/[0-9]+/file/[\w-]+\.pdf"
    r"|www\.nature\.com/articles/[a-zA-Z0-9-]+\.pdf"
    r"|link\.springer\.com/content/pdf/10\.[0-9]+/[a-zA-Z0-9._-]+\.pdf)"
)


class ImportFailure(Exception):
    pass


class TemporaryFailure(ImportFailure):
    pass


def locate(client, doi):
    response = client.get("https://api.openalex.org/works/https://doi.org/" + quote(doi),
                          params={"select": "doi,title,locations"})
    if response.status_code == 404:
        raise ImportFailure("OpenAlex 暂未收录该 DOI，请手动导入全文。")
    response.raise_for_status()
    work = response.json()
    title = clean(work.get("title"))
    if not title or str(work.get("doi")).lower() != "https://doi.org/" + doi.lower():
        raise ImportFailure("题录与 DOI 未能核对，已停止导入。")
    urls = []
    for entry in work.get("locations") or []:
        link = entry.get("pdf_url")
        if entry.get("is_oa") is True and isinstance(link, str) and PDF.fullmatch(link):
            urls.append(link)
    if not urls:
        raise ImportFailure("没有受支持的开放 PDF。可通过 DOI 获取授权全文后手动导入。")
    return title[:200], list(dict.fromkeys(urls))[:2]


def download(client, url):
    data = bytearray()
    deadline = monotonic() + 18
    with client.stream("GET", url, headers={"Accept-Encoding": "identity"}) as response:
        response.raise_for_status()
        if response.status_code != 200 or response.headers.get("content-encoding", "identity") != "identity":
            raise ImportFailure("全文响应不完整或编码不支持。")
        for chunk in response.iter_bytes():
            if monotonic() > deadline or len(data) + len(chunk) > file_service.MAX_BYTES:
                raise ImportFailure("下载超时或 PDF 超过 10 MiB，建议手动导入。")
            data.extend(chunk)
    if not data.startswith(b"%PDF-"):
        raise ImportFailure("来源没有返回 PDF，未入库。")
    return bytes(data)


def fetch_text(doi):
    if not SLOTS.acquire(blocking=False):
        raise TemporaryFailure("导入队列繁忙，请稍后重试。")
    try:
        with httpx.Client(timeout=8, follow_redirects=False, trust_env=False) as client:
            title, urls = locate(client, doi)
            failure = None
            for url in urls:
                try:
                    result = file_service.preview("pdf", download(client, url))
                    return title, url, result
                except (ImportFailure, file_service.PreviewError) as error:
                    failure = str(error)
                except httpx.HTTPError:
                    continue
            if failure:
                raise ImportFailure(failure)
            raise TemporaryFailure("开放全文暂时无法下载，请稍后重试或手动导入。")
    except (httpx.HTTPError, ValueError, TypeError, AttributeError, file_service.ParserBusy):
        raise TemporaryFailure("题录服务或解析器暂时不可用，请稍后重试。") from None
    finally:
        SLOTS.release()


def existing(paper_id, doi):
    with closing(connect_db()) as conn, conn.cursor() as cursor:
        cursor.execute("""
            SELECT id, title, source_url, (SELECT COUNT(*) FROM document_chunks
                WHERE document_id = d.id) AS chunk_count
            FROM paper_documents d WHERE paper_id = %s AND lower(source_doi) = lower(%s)
        """, (paper_id, doi))
        row = cursor.fetchone()
        if row:
            return {**row, "created": False}


def import_work(paper_id, doi):
    check_paper_id_range(paper_id)
    if not paper_service.get_paper(paper_id):
        raise PaperNotFoundError
    saved = existing(paper_id, doi)
    if saved:
        return saved
    # 下载和解析在事务外完成。并发写冲突时回滚本次原文及片段，返回已提交的文档。
    title, url, preview = fetch_text(doi)
    doc = DocumentCreate(paper_id=paper_id, title=title, doc_type="reference", content=preview["content"])
    try:
        with write_transaction() as conn, conn.cursor() as cursor:
            row = document_service.create_document(doc, connection=conn)
            cursor.execute("UPDATE paper_documents SET source_doi = %s, source_url = %s WHERE id = %s",
                           (doi, url, row["id"]))
            return {"created": True, "id": row["id"], "title": title, "source_url": url,
                    "chunk_count": row["chunk_count"], "skipped_pages": preview["skipped_pages"]}
    except UniqueViolation:
        saved = existing(paper_id, doi)
        if saved:
            return saved
        raise
