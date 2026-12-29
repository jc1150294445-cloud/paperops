"""独立解析进程。仅读 stdin，输出 JSON，不导入应用配置或连接数据库。"""
import json
import re
import sys
from io import BytesIO
from zipfile import ZipFile

from defusedxml.ElementTree import fromstring
from pypdf import PdfReader


MAX_CHARS = 300_000
WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


class LimitError(Exception):
    pass


def pdf_text(raw):
    if not raw.startswith(b"%PDF-"):
        raise ValueError
    pdf = PdfReader(BytesIO(raw))
    if pdf.is_encrypted:
        raise PermissionError
    if len(pdf.pages) > 150:
        raise LimitError
    pages = []
    skipped = []
    size = 0
    for number, page in enumerate(pdf.pages, 1):
        text = page.extract_text().strip()
        size += len(text)
        if size > MAX_CHARS:
            raise LimitError
        if text:
            pages.append(f"## 第 {number} 页\n\n{text}")
        else:
            skipped.append(number)
    return "\n\n".join(pages), skipped


def word_text(raw):
    with ZipFile(BytesIO(raw)) as archive:
        if len(archive.infolist()) > 1500 or archive.getinfo("word/document.xml").file_size > 8 * 1024**2:
            raise LimitError
        xml = archive.read("word/document.xml")
    root = fromstring(xml, forbid_dtd=True)
    if root.tag != WORD + "document":
        raise ValueError
    paragraphs = []
    for paragraph in root.iter(WORD + "p"):
        text = "".join(node.text or "" for node in paragraph.iter(WORD + "t")).strip()
        if not text:
            continue
        style = paragraph.find(f"{WORD}pPr/{WORD}pStyle")
        if style is not None:
            match = re.fullmatch(r"(?:heading|标题)\s*([123])", style.get(WORD + "val", ""), re.I)
            if match:
                text = "#" * int(match[1]) + " " + text
        paragraphs.append(text)
    return "\n\n".join(paragraphs)


def parse(kind, raw):
    skipped = []
    if kind == "pdf":
        text, skipped = pdf_text(raw)
    elif kind == "docx":
        text = word_text(raw)
    else:
        text = raw.decode("utf-8-sig")
    text = text.strip()
    if len(text) > MAX_CHARS:
        raise LimitError
    if not text or "\x00" in text:
        return {"error": "empty"}
    return {"content": text, "skipped_pages": skipped}


if __name__ == "__main__":
    try:
        result = parse(sys.argv[1], sys.stdin.buffer.read())
    except LimitError:
        result = {"error": "limit"}
    except PermissionError:
        result = {"error": "encrypted"}
    except Exception:
        result = {"error": "invalid"}
    sys.stdout.buffer.write(json.dumps(result).encode("ascii"))
