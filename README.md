# PaperOps · 论文修订与实验复核工作台

[![PaperOps CI](https://github.com/jc1150294445-cloud/paperops/actions/workflows/ci.yml/badge.svg)](https://github.com/jc1150294445-cloud/paperops/actions/workflows/ci.yml)

审稿人问「南向预测的提升是否显著？」时，PaperOps 帮你把审稿原文、实验指标和相关段落放到一起。你可以核对引用和实验条件，把还缺的证据交给同学复查，最后追踪修订任务。适合个人研究者和小型课题组在本地使用。

[三分钟演示](PROJECT_SHOWCASE.md) · [安装和使用指南](GUIDE.md) · [52 个开发实例](docs/project_history.md) · [Word 手册](docs/PaperOps-history.docx) · [检索性能实验](docs/retrieval_optimized.md)

![使用演示数据的项目总览](docs/overview.png)

[实验对比](docs/runs.png) · [文献矩阵](docs/matrix.png) · [知识图谱](docs/graph.png) · [科研工作流](docs/workflow.png)

## 本地启动

在项目根目录用 PowerShell 运行以下命令。需要 Docker Compose 和 Linux 容器。首次构建需要网络。默认部署提供关键词检索，管理论文、实验和任务无需模型密钥。

```powershell
$env:COMPOSE_DISABLE_ENV_FILE = "1"
docker compose up -d --build --wait
docker compose exec api python -m app.bootstrap_admin
```

首次启动时用最后一条命令创建管理员，然后打开[工作台](http://127.0.0.1:18000/console/)。新建演示项目，录入两次实验，导入一条审稿意见，试着搜索实验编号，再创建复核任务。测试资料和私人论文请分开存放。

- [模型配置与本地运行](GUIDE.md)涵盖可选的对话模型、E5 向量召回、BGE 精排与本地核验。Docker 镜像不含模型权重。
- 暂停用 `docker compose stop`，恢复用 `docker compose up -d --wait`。升级前备份数据库和密钥卷。此次升级更换了文档版本机制，旧版 API 和 worker 要一起停止并更新，避免继续使用旧缓存。
- 详细指南中的本机 Python 方案默认用端口 8000。使用 Docker 时请将演示链接中的端口换为 18000。

## 一条审稿意见如何变成任务

1. **找到原文。** FastAPI 按项目权限限定可见资料。检索服务融合 BM25、双语概念匹配和可选的 pgvector 结果，返回可追溯的文档与片段编号。
2. **检查证据。** 接入对话模型后，Agent 可以查实验、核对数值和引用、提出修订建议。证据不足时留给研究者复查。实验本身在外部训练环境运行。
3. **确认写入。** Agent 提出的写入先进入待审批列表。确认时 PostgreSQL 对审批记录加锁，业务写入失败时回滚。任务编辑可带版本号，冲突时返回 HTTP 409。

| 工程问题 | 处理方法 | 代码与复测 |
|---|---|---|
| 同一个请求反复连接数据库 | API 进程复用连接，等待超时返回 503，归还时清理事务 | [连接池](app/core/db_pool.py) · [对照实验](docs/db_pool.md) |
| 修改甲论文使乙论文缓存失效 | 事务内按论文更新版本，结合可见范围检查本地或 Redis 缓存 | [触发器](app/core/document_revisions.py) · [验证步骤](docs/document_revisions.md) |
| 换问题就要重新遍历正文 | 复用进程内倒排索引，先找候选编号再读原文 | [索引](app/services/lexical_index.py) · [检索流程](app/services/document_service.py) |
| 导入中断后如何恢复 | PostgreSQL 保存任务及认领状态，Docker 部署由 Celery 和独立 Redis 队列派发 | [任务服务](app/services/import_service.py) · [后台处理](app/worker.py) |

## 十万条模拟片段上的检索表现

下表为本机 5 个问题的耗时中位数。检索索引已经建好，每题均未命中结果缓存。计时不含 HTTP 和回答生成。

| 检索策略 | 原路径 | 优化后 |
|---|---:|---:|
| 关键词 | 3,865 ms | 74 ms |
| 纯向量 | 751 ms | 147 ms |
| 混合检索 | 3,973 ms | 214 ms |
| 混合检索加精排 | 4,274 ms | 433 ms |

主实验重复使用 128 个模板。另用带不同测站编号和观测值的十万条正文补测，同题首次查询含建索引从 4.20 秒增加到 7.10 秒。两组共 90 次配对的前五条结果、顺序和分数一致。这项检查衡量改造前后的一致性，真实论文的相关性仍需独立评估。

[复测命令和实验限制](docs/retrieval_optimized.md) · [逐题数据](docs/retrieval_optimized_results.json) · [补测数据](docs/retrieval_distinct_results.json) · [交互报告，下载后在浏览器打开](docs/retrieval_optimized.html)

## 验证与适用范围

[自动化检查](.github/workflows/ci.yml)在独立 PostgreSQL 和 pgvector 环境执行 pytest 和离线 Agent 评测。按[测试说明](GUIDE.md#测试与离线评测)准备 Python 3.12、开发依赖和专用的 `paperops_test` 库。测试会重置该库的业务表，请勿在其中保存资料。

```powershell
.\.venv\Scripts\pytest.exe -v
.\.venv\Scripts\python.exe evals/run_eval.py
```

目前按单 API 进程部署。后台轮询、登录失败计数和倒排索引都含进程内状态。向量检索仍做精确距离计算。若计划扩展到多副本或更大语料，先测并发、内存与召回率，再决定是否拆出调度服务或引入近似索引。
