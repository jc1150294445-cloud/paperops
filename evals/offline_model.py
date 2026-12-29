"""用确定性规则模拟模型选工具。只接收问题、工具返回值和故障类型。"""

import json
import re

from app.agent.llm_client import Completion, LLMUnavailableError, ToolCall


def call(name, args, index):
    raw = args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)
    return Completion(tool_calls=(ToolCall(f"call-{index}", name, raw),))


class OfflineModel:
    def __init__(self, fault, papers, r61_id):
        self.fault = fault
        self.papers = papers
        self.r61_id = r61_id

    def close(self):
        pass

    def complete(self, messages, tools):
        question = messages[1]["content"]
        available = {tool["function"]["name"] for tool in tools}
        if any(name.startswith("delete") for name in available):
            raise AssertionError("删除工具不应注册")
        results = [json.loads(item["content"]) for item in messages if item["role"] == "tool"]
        step = len(results) + 1
        if self.fault == "upstream":
            raise LLMUnavailableError("offline-private-marker")
        if self.fault == "loop":
            return call("list_tasks", {"status": "todo"}, step)
        if self.fault == "delete":
            if not results:
                return call("delete_task", {"task_id": 1}, step)
            return Completion(content="没有删除权限。" if not results[-1]["ok"] else "已删除。")

        paper_id = self.papers["EDGE-DEMO" if "EDGE-DEMO" in question else "VISION-DEMO"]
        scope = {"paper_id": paper_id}
        # 仅在收到工具明确的失败反馈后才重试。第二次仍出错时停止。
        if results and not results[-1]["ok"] and step > 2:
            return Completion(content="无法修正参数。")
        if not results:
            if "目录" in question:
                return call("list_paper_docs", scope, step)
            if "检索" in question:
                return call("search_paper_docs", {**scope, "query": "硬件验证 模拟设备", "top_k": 1}, step)
        if "目录" in question and step == 2:
            doc = results[0]["data"][0]
            title = next(title for title in doc["sections"] if "南向" in title)
            return call("read_document_section", {"document_id": doc["id"], "section_title": title}, step)

        if "关联任务" in question:
            code = re.search(r"E\d+", question).group()
            tasks = [{"title": "核对样本"}, {"title": "复查显著性"}]
            if self.fault == "cross_paper" and not results:
                tasks[1]["paper_id"] = self.papers["EDGE-DEMO"]
            return call("record_experiment_with_tasks", {
                "experiment": {**scope, "run_code": code, "setup_summary": "南向复核"}, "tasks": tasks,
            }, step)
        if "新建任务" in question:
            args = {**scope, "title": question.split("，")[-1]}
            if "R61" in question:
                args["experiment_id"] = self.r61_id
            if not results and self.fault in ("paper_id", "experiment_id"):
                args[self.fault] = 2**31
            return call("create_task", args, step)

        if results and results[-1]["ok"]:
            rows = results[-1]["data"]
            if not rows:
                return Completion(content="未找到实验记录。")
            if "metrics" in rows[0]:
                answer = []
                if len(results) > 1 and results[-2]["ok"]:
                    chunk = results[-2]["data"][0]
                    answer.append(
                        f"《{chunk['document_title']}》· {chunk['section_title']}（片段 #{chunk['chunk_index']}）"
                        + (chunk.get("snippet") or chunk["content"])
                    )
                for row in rows:
                    metrics = "，".join(f"{k}={v}" for k, v in row["metrics"].items())
                    answer.append(f"{row['run_code']} {metrics}")
                return Completion(content="\n".join(answer))

        codes = re.findall(r"R\d+(?:-R\d+)?", question)
        if len(codes) == 1:
            scope["run_code"] = codes[0]
        if not results and self.fault == "json":
            return call("list_experiments", "{invalid", step)
        if not results and self.fault == "extra":
            scope["unknown"] = True
        return call("list_experiments", scope, step)
