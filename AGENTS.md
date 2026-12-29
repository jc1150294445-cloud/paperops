# PaperOps 工程护栏

- 使用项目根目录的 `.venv\Scripts\python.exe`（Python 3.12）运行 Python 命令。安装依赖时将安装目标显式指定为该解释器。业务依赖放在 `requirements.txt`，开发和测试依赖放在 `requirements-dev.txt`。
- `app/routers/` 只接收参数、调用服务或编排器并映射 HTTP 状态码，禁止写 SQL。`app/schemas/` 只负责 Pydantic 校验。
- `app/services/` 负责业务逻辑、SQL 和事务，禁止抛出 `HTTPException`。`app/core/` 负责配置、数据库连接和中间件等基础设施。
- `app/agent/` 工具直接复用 `app/services/`，禁止调用本应用的 HTTP 接口或重复编写业务 SQL。Agent 新增或修改业务数据必须先取得人工确认，禁止向 Agent 暴露删除工具。
- 禁止提交 `.env`，禁止在日志或报错中输出 API Key、数据库密码和完整的敏感异常文本。所有整数 ID 和整数筛选参数必须沿用 `is_int32` 范围保护。
- pytest 的业务数据操作仅限 `paperops_test`。允许通过 `postgres` 维护库检查和创建测试库，严禁连接 `task_manager`。Agent 测试必须 Mock LLM 客户端，禁止请求真实公网模型接口。
- 每次改动完成后在根目录运行 `.\.venv\Scripts\pytest.exe -v`，确保全部测试通过。
