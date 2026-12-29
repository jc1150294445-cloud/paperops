"""一个规划请求的模型预算，包含重试、修复和复审。"""
from time import monotonic

from app.agent.llm_client import TOKEN_FIELDS, TransientModelError, completion_limits
from app.core import config


class BudgetStop(Exception):
    pass


class PlanBudget:
    def __init__(self, meta, usage, focused):
        self.meta = meta
        self.usage = usage
        self.limit = min(config.AGENT_MAX_STEPS, 3 if focused else 4)
        self.started = monotonic()
        self.seconds = min(config.PLAN_TIMEOUT_SECONDS, 35) if focused else config.PLAN_TIMEOUT_SECONDS
        self.tokens = min(config.PLAN_OUTPUT_TOKENS, 3000) if focused else config.PLAN_OUTPUT_TOKENS
        self.cap = min(self.tokens, 1000 if focused else 1600)
        self.retried = False
        self.report = meta["budget"] = dict(max_calls=self.limit, max_output=self.tokens,
                                            seconds=self.seconds, charged=0, calls=[])

    def stop(self, reason):
        self.report["stop"] = reason
        raise BudgetStop(reason)

    def remaining(self):
        left = self.seconds - (monotonic() - self.started)
        if left <= 0:
            self.stop("规划时间已用尽")
        if self.report["charged"] > self.tokens:
            self.stop("模型输出超过预算")
        return left

    def complete(self, client, messages, tool, reserve=0):
        stage = tool["function"]["name"]
        while True:
            step = self.meta.get("attempts", 0) + 1
            if step + reserve > self.limit:
                self.stop("剩余调用次数不足")
            self.remaining()
            tokens = min(self.cap, (self.tokens - self.report["charged"]) // (1 + reserve))
            if tokens < 64:
                self.stop("剩余输出预算不足")
            yield "step", {"step": step}
            if stage == "review_plan":
                yield "critic", {"label": "正在独立审查引用、实验指标和可执行性"}
            timeout = min(config.LLM_TIMEOUT_SECONDS, self.remaining())
            self.meta["attempts"] = step
            entry = dict(stage=stage, max_output=tokens, timeout=round(timeout, 3), status="failed")
            self.report["calls"].append(entry)
            start = monotonic()
            try:
                with completion_limits(tokens, timeout):
                    result = client.complete(messages, [tool])
            except TransientModelError:
                entry["status"] = "transient"
                self.report["charged"] += tokens
                self.remaining()
                if self.retried or step + reserve >= self.limit:
                    raise TransientModelError("模型暂时不可用，已停止自动重试。") from None
                self.retried = True
                self.meta.setdefault("recovery", []).append("仅重试临时失败的模型步骤")
                yield "recovery", {"label": "模型暂时不可用，仅重试当前步骤"}
                continue
            finally:
                entry["ms"] = round((monotonic()-start)*1000, 2)
            for key in TOKEN_FIELDS:
                self.usage[key] += result.usage.get(key, 0)
            used = result.usage.get("completion_tokens", 0)
            entry.update(status="returned", output=used or None)
            # 计量缺失时按本次上限保守扣减，不伪造 SDK 返回的实际 Token。
            self.report["charged"] += used or tokens
            if used > tokens:
                self.stop("模型输出超过单次上限")
            self.remaining()
            return result
