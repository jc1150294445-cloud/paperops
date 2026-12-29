"""Explicit local sync for the PaperOps Compose API. Never print configuration values."""
import json
import logging
import os
import subprocess
from urllib.parse import urlsplit


# The temporary writer has no network and never receives the host environment.
WRITER = """
import os, sys, tempfile
from pathlib import Path

folder = Path('/model')
with tempfile.NamedTemporaryFile(dir=folder, delete=False) as tmp:
    tmp.write(sys.stdin.buffer.read())
    os.fchmod(tmp.fileno(), 0o400)
    os.fchown(tmp.fileno(), 10001, 10001)
os.replace(tmp.name, folder / 'settings.json')
"""


def main():
    # Capture the Docker context before the application loads its own settings.
    env = dict(os.environ, COMPOSE_DISABLE_ENV_FILE="1")
    docker = ["docker", "--context", "desktop-linux"]

    def run(*args, payload=b""):
        return subprocess.run([*docker, *args], env=env, input=payload, capture_output=True,
                              check=True, timeout=30).stdout.decode().strip()

    if run("context", "inspect", "desktop-linux", "--format", "{{.Endpoints.docker.Host}}") != (
        "npipe:////./pipe/dockerDesktopLinuxEngine"
    ):
        raise SystemExit("需要使用本机 Windows Docker Desktop。")
    mounts = json.loads(run("inspect", "paperops-api-1", "--format", "{{json .Mounts}}"))
    if not any(m.get("Name") == "paperops_model-config" and not m["RW"]
               and m["Destination"] == "/run/model-config" for m in mounts):
        raise SystemExit("请先在项目根目录启动新版 API 容器。")

    from app.core import config

    endpoint = urlsplit(config.LLM_BASE_URL)
    if not (config.LLM_API_KEY and config.LLM_MODEL and endpoint.scheme == "https"
            and (endpoint.hostname or "").endswith(".aliyuncs.com")
            and endpoint.port in (443, None) and not endpoint.username and not endpoint.password
            and not endpoint.fragment and not endpoint.query):
        raise SystemExit("请检查本机百炼模型、密钥和 HTTPS 服务地址。")
    data = {key: getattr(config, key) for key in ("LLM_MODEL", "LLM_BASE_URL", "LLM_API_KEY")}
    run("run", "--pull=never", "--rm", "-i", "--network=none", "--log-driver=none", "--read-only",
        "--mount", "type=volume,src=paperops_model-config,dst=/model",
        "python:3.12-slim", "python", "-I", "-c", WRITER, payload=json.dumps(data).encode())
    print("已同步模型配置，重启 API 后生效。")


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    try:
        main()
    except Exception:
        raise SystemExit("同步失败，请检查本机配置、Docker Desktop 和 Python 基础镜像。") from None
