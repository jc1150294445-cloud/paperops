import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from openai import (
    APIConnectionError,
    APITimeoutError,
    InternalServerError,
    OpenAI,
    OpenAIError,
    RateLimitError,
)

from app.core import config


class LLMUnavailableError(Exception):
    pass


class TransientModelError(LLMUnavailableError):
    """允许上层在同一预算内重试一次的上游故障。"""


_limits = ContextVar("completion_limits", default=None)


@contextmanager
def completion_limits(tokens, timeout):
    # 透过评测计量器向 SDK 传递限制；不同请求不共享状态。
    token = _limits.set({"max_tokens": tokens, "timeout": timeout})
    try:
        yield
    finally:
        _limits.reset(token)


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: str

    def as_message(self):
        return {
            "id": self.id,
            "type": "function",
            "function": {"name": self.name, "arguments": self.arguments},
        }


@dataclass(frozen=True)
class Completion:
    content: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    usage: dict[str, int] = field(default_factory=dict)


TOKEN_FIELDS = ("prompt_tokens", "completion_tokens", "total_tokens")
RETRYABLE_ERRORS = (APITimeoutError, APIConnectionError, RateLimitError, InternalServerError)


class LLMClient:
    def __init__(self, sdk_client=None, *, sleep=time.sleep):
        self.sleep = sleep
        if sdk_client is None:
            if not config.LLM_API_KEY or not config.LLM_BASE_URL:
                raise LLMUnavailableError("请配置 LLM_BASE_URL 和 LLM_API_KEY 后再使用 Agent")
            try:
                sdk_client = OpenAI(
                    base_url=config.LLM_BASE_URL,
                    api_key=config.LLM_API_KEY,
                    timeout=config.LLM_TIMEOUT_SECONDS,
                    max_retries=0,
                )
            except (OpenAIError, ValueError):
                raise LLMUnavailableError("大模型配置无效，请检查连接设置") from None
        self.client = sdk_client

    def close(self):
        self.client.close()

    def complete(self, messages, tools):
        limits = _limits.get()
        for attempt in range(1 if limits else 3):
            try:
                response = self.client.chat.completions.create(
                    model=config.LLM_MODEL, messages=messages, **({"tools": tools} if tools else {}),
                    **(limits or {}),
                )
                break
            except RETRYABLE_ERRORS:
                if limits or attempt == 2:
                    raise TransientModelError("大模型服务暂时不可用，请稍后重试") from None
                self.sleep(0.5 * 2**attempt)
            except OpenAIError:
                raise LLMUnavailableError("大模型调用失败，请检查服务配置") from None

        if not response.choices:
            raise LLMUnavailableError("大模型返回了空响应，请稍后重试")
        message = response.choices[0].message
        return Completion(
            content=message.content or "",
            tool_calls=tuple(
                ToolCall(call.id, call.function.name, call.function.arguments)
                for call in (message.tool_calls or ()) if call.type == "function"
            ),
            usage={name: getattr(response.usage, name, None) or 0 for name in TOKEN_FIELDS},
        )
