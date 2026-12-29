import json
import os
import subprocess
import sys
from pathlib import Path
from threading import BoundedSemaphore

from app.services.document_service import split_document


MAX_BYTES = 10 * 1024**2
WORKER = Path(__file__).with_name("parse_worker.py")
SLOTS = BoundedSemaphore(2)
ERRORS = {
    "empty": "未识别到正文。扫描件请先做 OCR，再导入文本。",
    "encrypted": "无法读取加密 PDF，请先在本地解密。",
    "invalid": "文件格式不符或文件受损。TXT 和 Markdown 请使用 UTF-8 编码。",
    "limit": "文档过大，请拆分后导入（最多 150 页 PDF、30 万字）。",
}


class PreviewError(Exception):
    pass


class ParserBusy(Exception):
    pass


def preview(kind, raw):
    if not SLOTS.acquire(blocking=False):
        raise ParserBusy
    try:
        # 固定脚本和参数，不向子进程传递数据库、模型凭据或上传文件名。
        proc = subprocess.run(
            [sys.executable, "-I", "-B", str(WORKER), kind],
            env={k: os.environ[k] for k in ("SystemRoot", "TEMP", "TMP") if k in os.environ},
            input=raw, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15, check=True,
        )
        result = json.loads(proc.stdout)
    except subprocess.TimeoutExpired:
        raise PreviewError("解析超过 15 秒，请拆分文件再试。") from None
    except (OSError, subprocess.SubprocessError, ValueError):
        raise ParserBusy from None
    finally:
        SLOTS.release()
    if "error" in result:
        raise PreviewError(ERRORS[result["error"]])
    count = 0
    sections = {}
    for title, _ in split_document(result["content"]):
        count += 1
        if count > 2500:
            raise PreviewError("片段数量超过 2500，请分批导入。")
        sections[title] = None
    return {**result, "chunk_count": count, "sections": list(sections)}
