"""Parse and validate the full spreadsheet again on confirmation."""
import csv
import io
import math
import re
from contextlib import closing

from app.core.db import connect_db
from app.schemas.experiment import ExperimentCreate
from app.services import PaperNotFoundError, check_paper_id_range, experiment_service

ALIASES = {"实验编号": "run_code", "实验设置": "setup_summary", "结论": "conclusion"}
FIELDS = {"run_code", "setup_summary", "conclusion"}


class CSVError(ValueError):
    pass


class DuplicateRuns(Exception):
    pass


def metric(text):
    if re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", text):
        number = float(text)
        if not math.isfinite(number):
            raise CSVError("指标数值超出范围")
        return int(text) if re.fullmatch(r"[+-]?\d{1,15}", text) else number
    return text


def parse(text):
    if "\x00" in text or len(text.encode()) > 1_048_576:
        raise CSVError("文件含无效字符或超过 1 MiB")
    reader = csv.reader(io.StringIO(text.lstrip("\ufeff"), newline=""), strict=True)
    try:
        headers = [s.strip() for s in next(reader, [])]
        names = [ALIASES.get(s, s) for s in headers]
        if not {"run_code", "setup_summary"} <= set(names):
            raise CSVError("必须包含 run_code、setup_summary 或中文对应列")
        if len(names) > 40 or len(set(names)) != len(names) or not all(names):
            raise CSVError("最多 40 列，表头不可为空或重复")
        if set(names) & {"paper_id", "id", "created_at", "所属论文", "论文编号"}:
            raise CSVError("请移除 ID、所属论文或时间列，导入目标由顶部项目决定")
        rows, seen = [], set()
        for raw in reader:
            if not raw:
                continue
            line = reader.line_num
            if len(rows) >= 500:
                raise CSVError("单次最多导入 500 条实验")
            if len(raw) != len(names):
                raise CSVError(f"第 {line} 行列数与表头不符")
            record = dict(zip(names, (s.strip() for s in raw)))
            code = record["run_code"]
            if not 1 <= len(code) <= 50 or not record["setup_summary"]:
                raise CSVError(f"第 {line} 行需要 1–50 字的编号和非空实验设置")
            if code in seen:
                raise CSVError(f"第 {line} 行实验编号在文件内重复")
            seen.add(code)
            metrics = {k: metric(v) for k, v in record.items() if k not in FIELDS and v}
            rows.append({"run_code": code, "setup_summary": record["setup_summary"],
                         "conclusion": record.get("conclusion", ""), "metrics": metrics})
    except csv.Error:
        raise CSVError(f"第 {reader.line_num} 行 CSV 格式有误或单元格过长") from None
    if not rows:
        raise CSVError("未找到实验记录")
    return rows


def import_rows(payload):
    check_paper_id_range(payload.paper_id)
    rows = parse(payload.text)
    with closing(connect_db()) as conn, conn, conn.cursor() as cursor:
        # 确认阶段串行化同论文导入，预览阶段不持有写锁。
        query = "SELECT id FROM papers WHERE id = %s"
        cursor.execute(query + (" FOR UPDATE" if payload.confirm else ""), (payload.paper_id,))
        if not cursor.fetchone():
            raise PaperNotFoundError
        cursor.execute("""
            SELECT DISTINCT run_code FROM experiment_logs WHERE paper_id = %s AND run_code = ANY(%s)
        """, (payload.paper_id, [r["run_code"] for r in rows]))
        conflicts = {r["run_code"] for r in cursor.fetchall()}
        if conflicts:
            indices = [str(i) for i, r in enumerate(rows, 1) if r["run_code"] in conflicts]
            raise DuplicateRuns("以下记录编号已存在（按数据顺序）：" + "、".join(indices[:10]))
        if payload.confirm:
            for row in rows:
                experiment_service.create_experiment(
                    ExperimentCreate(paper_id=payload.paper_id, **row), connection=conn
                )
        return {"total": len(rows), "imported": len(rows) if payload.confirm else 0,
                "preview": rows[:5]}
