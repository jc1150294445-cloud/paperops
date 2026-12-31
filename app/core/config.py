import json
import os
from math import isfinite
from pathlib import Path

from dotenv import load_dotenv


load_dotenv(Path(__file__).resolve().parents[2] / ".env")

CORS_ORIGINS = [
    origin.strip().rstrip("/")
    for origin in os.getenv(
        "CORS_ORIGINS", "http://127.0.0.1:5173,http://localhost:5173"
    ).split(",")
    if origin.strip()
]

password_file = os.getenv("DB_PASSWORD_FILE")
DB_CONFIG = {
    "host": os.getenv("DB_HOST", "localhost"),
    "port": int(os.getenv("DB_PORT", "5432")),
    "dbname": os.getenv("DB_NAME", "task_manager"),
    "user": os.getenv("DB_USER", "postgres"),
    "password": (Path(password_file).read_text(encoding="utf-8").strip()
                 if password_file and os.getenv("DB_NAME") != "paperops_test"
                 else os.getenv("DB_PASSWORD", "")),
}


def positive_setting(name, default):
    try:
        value = type(default)(os.getenv(name, str(default)))
    except ValueError:
        return default
    if value <= 0 or (isinstance(value, float) and not isfinite(value)):
        return default
    return value


# 每个 API 进程各有一个池，等待时间单位为秒。
DB_POOL_SIZE = positive_setting("PAPEROPS_DB_POOL_SIZE", 4)
DB_POOL_WAIT = positive_setting("PAPEROPS_DB_POOL_WAIT", 2.0)


# 独立监听，仅 Compose 的 API 服务启用。测试进程默认不开放端口。
METRICS_HOST = os.getenv("PAPEROPS_METRICS_HOST", "127.0.0.1")
METRICS_PORT = (0 if DB_CONFIG["dbname"] == "paperops_test"
                else min(65535, positive_setting("PAPEROPS_METRICS_PORT", 0)))

def model_settings():
    # Read a single, atomic snapshot. Never mix a stored key with another endpoint.
    source = os.getenv("PAPEROPS_MODEL_CONFIG")
    if source and DB_CONFIG["dbname"] != "paperops_test":
        try:
            values = json.loads(Path(source).read_text(encoding="utf-8"))
            settings = tuple(values[k].strip() for k in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL"))
            if not all(settings):
                raise ValueError
            return settings
        except FileNotFoundError:
            pass  # Fresh installations can run without a model.
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            raise RuntimeError("无法加载容器模型配置，请重新同步。") from None
    return (os.getenv("LLM_BASE_URL", "").strip(), os.getenv("LLM_API_KEY", "").strip(),
            os.getenv("LLM_MODEL", "").strip() or "deepseek-v4.1-flash-1017")


LLM_BASE_URL, LLM_API_KEY, LLM_MODEL = model_settings()
LLM_TIMEOUT_SECONDS = positive_setting("LLM_TIMEOUT_SECONDS", 30.0)
AGENT_MAX_STEPS = positive_setting("AGENT_MAX_STEPS", 6)
PLAN_OUTPUT_TOKENS = positive_setting("PLAN_OUTPUT_TOKENS", 6400)
PLAN_TIMEOUT_SECONDS = positive_setting("PLAN_TIMEOUT_SECONDS", 75.0)


# 默认只在应用进程内缓存。显式启用时连接本机 PaperOps 专用 Redis。
REDIS_ENABLED = os.getenv("PAPEROPS_REDIS", "0") == "1" and DB_CONFIG["dbname"] != "paperops_test"
REDIS_HOST = os.getenv("PAPEROPS_REDIS_HOST", "127.0.0.1")
REDIS_PORT = min(65535, positive_setting("PAPEROPS_REDIS_PORT", 6389))
SEARCH_INDEX_MIB = min(512, positive_setting("PAPEROPS_SEARCH_INDEX_MIB", 128))
CACHE_TTL = min(3600, positive_setting("PAPEROPS_CACHE_TTL", 180))

IMPORT_MODE = "celery" if os.getenv("PAPEROPS_IMPORT_MODE") == "celery" else "local"
BROKER_HOST = os.getenv("PAPEROPS_BROKER_HOST", "127.0.0.1")
BROKER_PORT = min(65535, positive_setting("PAPEROPS_BROKER_PORT", 6390))

# 只从本地读取固定版本的模型；安装文件后重启生效。
MODEL_DIR = Path(os.getenv("PAPEROPS_MODEL_DIR", "E:/AI-Tools/Models/paperops-v1" if os.name == "nt"
                          else str(Path.home() / ".cache/paperops-v1")))
VECTOR_ENABLED = os.getenv("PAPEROPS_VECTOR", "auto") != "0" and DB_CONFIG["dbname"] != "paperops_test"
RERANK_ENABLED = os.getenv("PAPEROPS_RERANK", "1") != "0"

NLI_ENABLED = os.getenv("PAPEROPS_NLI", "1") != "0" and DB_CONFIG["dbname"] != "paperops_test"
