"""Read-only project graph built from one database snapshot. Mentions are never foreign keys."""
import json
import re
import unicodedata
from contextlib import closing

from app.core.db import connect_db
from app.services import is_int32


RECORDS = 200
CHUNKS = 4000
MAX_ENTITIES = 400
MAX_LINKS = 5000
ENTITY_FIELDS = {
    "dataset": "dataset", "data set": "dataset", "数据集": "dataset",
    "model": "method", "method": "method", "模型": "method", "方法": "method", "算法": "method",
}
DECLARED = re.compile(
    r"(?<![a-z0-9_])(数据集|模型|方法|算法|dataset|data set|model|method)\s*[:：=]\s*"
    r"([^\n,;，；。|]{1,64})(?=$|[\n,;，；。|])", re.I
)
TERMS = {
    "method": ["Transformer", "LSTM", "CNN", "GNN", "GCN", "BERT", "ResNet", "XGBoost",
               "Random Forest", "SVM", "U-Net", "ViT", "图神经网络", "随机森林", "卷积神经网络"],
    "dataset": ["ImageNet", "CIFAR-10", "CIFAR-100", "MNIST", "COCO", "ERA5", "METR-LA", "PEMS-BAY"],
    "metric": ["RMSE", "MAE", "MSE", "MAPE", "SSIM", "PSNR", "LPIPS", "AUC", "F1", "Accuracy"],
}
TERM_PATTERNS = {
    kind: re.compile(r"(?<![a-z0-9_-])(?:" + "|".join(map(re.escape, names)) + r")(?![a-z0-9_-])", re.I)
    for kind, names in TERMS.items()
}
DISPLAY = {name.casefold(): name for names in TERMS.values() for name in names}
RUN_TOKEN = re.compile(r"[a-zA-Z0-9_]+(?:[-.][a-zA-Z0-9_]+)*")


def normalized(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def excerpt(text, position):
    return text[max(0, position - 55):position + 105].strip()


class Graph:
    def __init__(self, paper):
        self.nodes = {}
        self.edges = {}
        self.limits = set()
        self.runs = {}
        self.entities = 0
        self.entity_links = set()
        self.root = self.add("paper", paper["id"], paper["code"], paper["title"],
                             state=paper["status"], version=paper["current_version"])

    def add(self, kind, identifier, label, summary="", **info):
        key = f"{kind}:{identifier}"
        self.nodes[key] = dict(id=key, kind=kind, label=label, summary=(summary or "")[:500], **info)
        return key

    def link(self, source, target, relation, inferred=False, **info):
        if source not in self.nodes or target not in self.nodes or source == target:
            return
        key = (source, target, relation, info.get("relation_id"))
        if key not in self.edges:
            if len(self.edges) >= MAX_LINKS:
                self.limits.add("edges")
                return
            self.edges[key] = dict(source=source, target=target, relation=relation, inferred=inferred, **info)

    def entity(self, source, kind, name, relation, inferred, **info):
        name = name.strip().strip(".'\"。")
        token = normalized(name)
        if not token or len(token) > 80:
            return
        key = f"{kind}:{token}"
        # Prefer structured fields over a repeated mention in the same record.
        if (source, key) in self.entity_links:
            return key
        if key not in self.nodes:
            if self.entities >= MAX_ENTITIES or len(self.edges) >= MAX_LINKS:
                self.limits.add("entities")
                return
            self.entities += 1
            self.add(kind, token, DISPLAY.get(token, name))
        self.entity_links.add((source, key))
        self.link(source, key, relation, inferred, **info)
        return key

    def extracted(self, row):
        doc = f"document:{row['document_id']}"
        evidence = {name: row[name] for name in (
            "document_id", "chunk_index", "section_title", "quote", "review", "relation_id"
        )}
        evidence["origin"] = "model"
        first = self.entity(doc, row["subject_kind"], row["subject"], "原文提及", True, **evidence)
        second = self.entity(doc, row["object_kind"], row["object_name"], "原文提及", True, **evidence)
        self.link(first, second, row["predicate"], True, document_title=self.nodes[doc]["label"], **evidence)

    def scan(self, source, text, **location):
        for match in DECLARED.finditer(text):
            self.entity(source, ENTITY_FIELDS[match[1].lower()], match[2], "文本标注", True,
                        quote=excerpt(text, match.start()), **location)
        for kind, pattern in TERM_PATTERNS.items():
            for match in pattern.finditer(text):
                self.entity(source, kind, match[0], "提及", True,
                            quote=excerpt(text, match.start()), **location)
        if "document_id" in location:
            for match in RUN_TOKEN.finditer(text):
                run = self.runs.get(match[0].lower())
                if run:
                    self.link(source, run, "提及实验", True, quote=excerpt(text, match.start()), **location)

    def experiment(self, row):
        code = row["run_code"]
        key = self.add("experiment", row["id"], code, row["setup_summary"],
                       conclusion=(row["conclusion"] or "")[:400], record_id=row["id"])
        self.link(self.root, key, "记录实验")
        if row["unique_code"]:
            self.runs[code.lower()] = key
        for field, value in (row["metrics"] or {}).items():
            kind = ENTITY_FIELDS.get(normalized(field))
            if kind and isinstance(value, str):
                self.entity(key, kind, value, "记录数据集" if kind == "dataset" else "记录方法", False)
            else:
                self.entity(key, "metric", field, "记录指标", False,
                            value=json.dumps(value, ensure_ascii=False)[:160] if not isinstance(value, str) else value[:160])
        self.scan(key, (row["setup_summary"] or "")[:3000] + "\n" + (row["conclusion"] or "")[:2000])

    def task(self, row):
        key = self.add("task", row["id"], row["title"], row["content"], record_id=row["id"],
                       state=row["status"], priority=row["priority"], due=row["due_date"])
        self.link(self.root, key, "包含任务")
        if row["experiment_id"] is not None:
            self.link(f"experiment:{row['experiment_id']}", key, "绑定任务")
        else:
            ref = (row["source_ref"] or "").strip()
            self.link(self.runs.get(ref.lower()), key, "来源备注", True, quote=ref)

    def workflow(self, row):
        data = row["data"]
        gap = data.get("gap") or {}
        key = self.add("workflow", row["id"], row["topic"], gap.get("question"),
                       state=row["status"], record_id=row["id"])
        self.link(self.root, key, "科研工作流")
        for doc in data.get("document_ids", []):
            self.link(f"document:{doc}", key, "选入流程")
        for ref in gap.get("refs", []):
            source = data.get("sources", {}).get(ref)
            if source:
                doc = source["document_id"]
                self.link(f"document:{doc}", key, "问题引用 " + ref, document_id=doc,
                          section_title=source["section_title"], chunk_index=source["chunk_index"],
                          quote=source["quote"][:160])
        for task in data.get("task_ids", []):
            self.link(key, f"task:{task}", "审批创建")

    def result(self):
        return {"root": self.root, "nodes": list(self.nodes.values()), "edges": list(self.edges.values()),
                "truncated": sorted(self.limits)}


def project_graph(paper_id: int):
    if not is_int32(paper_id):
        return None
    with closing(connect_db()) as conn, conn.cursor() as cur:
        conn.set_session(isolation_level="REPEATABLE READ", readonly=True)
        cur.execute("SELECT id, code, title, status, current_version FROM papers WHERE id=%s", (paper_id,))
        paper = cur.fetchone()
        if not paper:
            return None
        graph = Graph(paper)

        def records(group, statement):
            cur.execute(statement, (paper_id, RECORDS + 1))
            rows = cur.fetchall()
            if len(rows) > RECORDS:
                graph.limits.add(group)
            return rows[:RECORDS]

        # Check for duplicate run codes across the whole project before limiting the result.
        for row in records("experiments", """
            SELECT id, run_code, setup_summary, metrics, conclusion,
                   count(*) OVER (PARTITION BY lower(run_code))=1 AS unique_code
            FROM experiment_logs WHERE paper_id=%s ORDER BY id DESC LIMIT %s
        """):
            graph.experiment(row)
        for row in records("tasks", """
            SELECT id, title, content, priority, status, source_ref, experiment_id, due_date
            FROM tasks WHERE paper_id=%s ORDER BY id DESC LIMIT %s
        """):
            graph.task(row)
        docs = records("documents", """
            SELECT id, title, doc_type, source_doi FROM paper_documents
            WHERE paper_id=%s ORDER BY id DESC LIMIT %s
        """)
        for doc in docs:
            key = graph.add("document", doc["id"], doc["title"], doc["source_doi"],
                            doc_type=doc["doc_type"], record_id=doc["id"])
            graph.link(graph.root, key, "收录文档")
        for row in records("workflows", """
            SELECT id, topic, status, data FROM research_flows WHERE paper_id=%s
            ORDER BY id DESC LIMIT %s
        """):
            graph.workflow(row)
        # Only load chunks of the scoped documents. Send short excerpts, never full documents.
        cur.execute("""
            SELECT document_id, section_title, chunk_index, content FROM document_chunks
            WHERE paper_id=%s AND document_id=ANY(%s::integer[])
            ORDER BY document_id DESC, chunk_index LIMIT %s
        """, (paper_id, [d["id"] for d in docs], CHUNKS + 1))
        for index, row in enumerate(cur):
            if index == CHUNKS:
                graph.limits.add("chunks")
                break
            text = row["section_title"] + "\n" + row.pop("content")
            graph.scan(f"document:{row['document_id']}", text, **row)
        # Keep evidence from separate sources distinct and remove dismissed claims from Agent reads.
        cur.execute("""
            SELECT r.id AS relation_id,r.subject,r.subject_kind,r.predicate,r.object_name,r.object_kind,
                   r.review,r.quote,c.document_id,c.section_title,c.chunk_index
            FROM graph_relations r JOIN document_chunks c ON c.id=r.chunk_id
            WHERE c.paper_id=%s AND c.document_id=ANY(%s::integer[]) AND r.review<>'dismissed'
            ORDER BY (r.review='confirmed') DESC, r.id DESC LIMIT %s
        """, (paper_id, [d["id"] for d in docs], MAX_LINKS + 1))
        for index, row in enumerate(cur):
            if index == MAX_LINKS:
                graph.limits.add("edges")
                break
            graph.extracted(row)
        return graph.result()


def neighbors(paper_id: int, query: str):
    graph = project_graph(paper_id)
    if not graph:
        return None
    nodes = {n["id"]: n for n in graph["nodes"]}
    term = normalized(query)
    matches = {k for k, n in nodes.items() if normalized(n["label"]) == term}
    if not matches and not re.fullmatch(r"[a-zA-Z]+\d+(?:-[a-zA-Z]*\d+)?", term):
        # Never substitute R610 for R61 or similar numbered identifiers.
        matches = {k for k, n in nodes.items() if term in normalized(n["label"])}
    rows = []
    for e in graph["edges"]:
        if e["source"] in matches or e["target"] in matches:
            a, b = nodes[e["source"]], nodes[e["target"]]
            rows.append({"from": a["label"][:100], "to": b["label"][:100], "relation": e["relation"],
                         "inferred": e["inferred"], "source": a["id"], "target": b["id"],
                         **{k: e[k] for k in ("value", "section_title", "chunk_index", "origin",
                                                       "document_id", "document_title", "review") if k in e}})
    rows.sort(key=lambda r: (r["inferred"], graph["root"] in (r["source"], r["target"])))
    return rows[:20]
