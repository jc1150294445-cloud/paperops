# 第三次实验　十万个片段里找五条

[打开离线交互报告](retrieval_scale.html)　[四种方法逐条数据](retrieval_scale_results.json)　[两条向量路径的配对数据](vector_candidate_results.json)　[回到开发手册](project_history.md)

**本页保留优化前的数据。** 当时纯向量检索先读回全部原文，独立配对实验尝试先找编号再读前 5 条。现在该方案已接入检索服务，见[新版实验与源码说明](retrieval_optimized.md)和[新旧路径对照](retrieval_optimized.html)。

## 缓存一定要用 Redis 吗

缓存就是把可能再次使用的结果暂存起来。你可以记在自己的笔记本上，也可以放进课题组的共享笔记。PaperOps 支持这两种做法，数据库另外负责标记内容有没有变化。

| 位置 | PaperOps 怎么用 | 在 PyCharm 里看哪里 |
|---|---|---|
| 个人笔记 | 直接运行 `run.py` 默认使用 Python 的 `cachetools.TTLCache`，只供当前进程使用，重启即清空。默认有效期 180 秒，本地按估算大小限制在 16 MiB。 | [app/core/cache.py](../app/core/cache.py) 里的 `DocumentCache` |
| 共享笔记 | [compose.yaml](../compose.yaml) 给 API 开启 Redis 缓存。多个进程可共享结果。网络读写异常时回退到本地，15 秒后再试 Redis。平时优先查 Redis，不会每次把两边都查一遍。 | [app/core/config.py](../app/core/config.py) 搜 `REDIS_ENABLED`，再看 `DocumentCache.read` |
| 版本登记 | PostgreSQL 存论文和片段，也维护每篇论文的版本。即便命中缓存，仍会读取版本。论文或可见范围变化后，旧结果不会被当成当前结果。 | [app/core/document_revisions.py](../app/core/document_revisions.py) 和 [cached_read](../app/services/document_service.py) |
| 连接复用 | 连接池让程序少做重复连接，查数据时依然要执行 SQL。缓存命中则能跳过耗时的正文读取、分词和排序。 | [app/core/db_pool.py](../app/core/db_pool.py) 里的 `connection` |

例如，两位同学在不同的服务进程搜索同一篇论文的“南向误差”。本地模式下，各自第一次都要查。共享模式下，若版本、检索范围、策略和参数都相同，后一位有机会从 Redis 复用结果。两人同时第一次查询时，跨进程仍可能各算一次。

在已登录的工作台查看开发者设置，或请求 `GET /health/cache`。看 `mode` 和计数变化，`local` 为本地，`redis` 为启用远端，`fallback` 为暂时回退。只有 `redis_hits` 增长才能说明读到了远端已有结果。Compose 中名为 `broker` 的另一台 Redis 供 Celery 传递下载任务，与名为 `cache` 的文档缓存分开。

## 实验一　材料增多后，哪一步变慢

每份材料放 100 个片段。选择同一篇论文项目下的参考文献，查 5 个固定问题，每题返回前 5 条。总共 4 档规模 × 4 种方法 × 5 个问题，每个组合第一次使用空的结果缓存，再连查 5 次。共 80 次首次查询和 400 次本地命中。脚本逐次对比结果，命中次数、范围或方法不符时会停止。

首次指本轮没有现成检索结果。数据库连接已经建立，模型已预热。下表每格为 5 个问题各查一次的中位数，单位毫秒。最右列是该规模下整轮独立 Python 进程的内存峰值，包括模型，未计 PostgreSQL 进程。

| 片段数 | 关键词 | 纯向量 | 混合 | 混合加精排 | 峰值 MiB |
|---:|---:|---:|---:|---:|---:|
| 1,000 | 36.494 | 10.456 | 38.122 | 245.612 | 1,018.0 |
| 10,000 | 380.519 | 79.698 | 375.204 | 608.818 | 1,072.9 |
| 50,000 | 1,843.389 | 355.956 | 1,926.096 | 2,100.909 | 1,330.1 |
| 100,000 | 3,881.781 | 792.774 | 3,881.092 | 4,158.050 | 1,634.1 |

10 万片段时，重复问题的本地缓存命中中位数依次为 0.321、0.394、0.395、0.514 毫秒，每种方式统计 25 次。本轮没有运行真实 Redis 性能测试。更换问题、材料更新、缓存过期后，查询可能重新经历第一次的等待。

### 把一次检索拆开看

- **关键词。** 当前在 Python 里逐条分词、计算 BM25 分数，并在命中双语概念时做额外匹配。10 万条时，`rank_chunks` 中位耗时 3,213.783 毫秒。“降雨预报 误差”这道题的总耗时约 11.96 秒，其中这一环节占约 11.36 秒。它触发了双语词表匹配。要把额外耗时精确归因到词表，需要单独关闭这一步做对照。
- **纯向量。** E5 把问题转成数字，pgvector 根据相似程度找片段。10 万条时，程序先把候选正文全部读回，花了约 592 毫秒。随后查向量近邻约用 133 毫秒。仅仅把最后显示数量从 5 改成 3，仍会读取前面的 10 万条。
- **混合。** 同时使用关键词和向量的排名。这里还能看到逐段计算词频的成本，纯向量方式的提速不能直接套用。
- **混合加精排。** BGE 再仔细比较少量候选。10 万条时，精排本身用时中位数约 207 毫秒，远小于逐段分词和排序的时间。

各环节分别取中位数，不能直接相加。测试在服务函数内部计时，不含网页、HTTP 传输、账号认证、生成模型回答或向量入库。使用同一条测试库连接和会话临时表，跳过普通连接池的借还开销。

## 实验二　查目录之后再搬书

想象要从 10 万页材料里找 5 页。原来的纯向量路径先把每页内容都搬回桌上，再查目录。实验路径先让数据库查目录，按最相近的 5 个编号去取对应原文。两种方式都执行相同的 pgvector 精确近邻查询，没有新增近似向量索引。

| 片段数 | 先读全部正文，毫秒 | 先查编号再取 5 条，毫秒 | 前 5 条完全一致 |
|---:|---:|---:|---:|
| 1,000 | 8.466 | 3.767 | 5/5 |
| 10,000 | 79.072 | 17.727 | 5/5 |
| 50,000 | 394.141 | 71.339 | 5/5 |
| 100,000 | 803.386 | 135.897 | 5/5 |

10 万条时，两组中位数相差约 83.1%。每题都交替安排先执行哪种方法，检查五条记录的字段、顺序和分数。两条路径都跳过结果缓存，共用同一份带 `(document_id, chunk_index)` 唯一索引的临时表。此处直接计时检索函数，第一组实验从上层服务开始计时，表和预热条件也有差异，请在各自的表内比较。

当时的实验只处理固定项目、参考文献类型和前五条。后续改造已覆盖权限范围、文档类型、返回数量、无结果和模型故障，也为关键词和混合检索增加了可复用索引。

## 在 PyCharm 中从哪里开始看

1. [scripts/bench_retrieval_scale.py](../scripts/bench_retrieval_scale.py) 是新增的主脚本。找 `corpus` 看材料如何构造，`prepare` 看数据如何进入测试库，`measure` 看计时方式，`summarize` 看中位数。
2. [app/services/document_service.py](../app/services/document_service.py) 搜 `_search_documents`，看 `fetchall()` 怎样先读回所有片段。再看 `rank_chunks` 和 [hybrid.py](../app/services/hybrid.py) 的 `fuse`。
3. [app/services/vector_service.py](../app/services/vector_service.py) 搜 `nearest` 和 `combine`，查看按编号获取原文的逻辑。[纯向量对照脚本](../scripts/bench_vector_candidates.py) 现在会用正式实现与原来的全量读取做比较。
4. [tests/test_retrieval_scale.py](../tests/test_retrieval_scale.py) 检查测试库限制、重复结果、异常降级和中位数计算。正常 CI 只跑小型样例，不要求下载模型或每次建 10 万条数据。

### 新版复测命令（结果文件含原路径和新版）

在 PyCharm 的 Terminal 中进入项目根目录。以下是 PowerShell 命令。脚本只允许本机 `paperops_test`，只创建会话临时表并在连接关闭后释放。输出文件使用新文件名，已存在时不会覆盖。

```powershell
# 先用关键词跑 1 千条，不需要本地模型
.\.venv\Scripts\python.exe scripts\bench_retrieval_scale.py --paired --keyword-only --sizes 1000

# 四档规模、四种方法。测试库须已启用 pgvector，本机须有 E5 和 BGE
.\.venv\Scripts\python.exe scripts\bench_retrieval_scale.py --paired --output docs\scale-retest.json

# 单独复测先取编号的方案
.\.venv\Scripts\python.exe scripts\bench_vector_candidates.py --output docs\candidate-retest.json
```

运行环境为 Windows、Python 3.12.16、PostgreSQL 18.7、pgvector 0.8.7 和 ONNX Runtime CPU。本次沿用已有依赖，没有新增安装包。结果文件记录模型标识和各题耗时。交互报告是本次数据的离线快照，重新跑脚本不会覆盖它。

### 这组实验能说明多少

为了控制复测时间，使用 128 段合成中文模板，按相同顺序重复铺到各个规模，向量也按模板复用。10 万条是片段行数，内容并不各自独立。模板重复会产生大量同分结果，临时表、短文本、单人串行查询也与真实文献库有差别。这些数据适合定位当前代码的耗时来源，无法证明真实论文检索质量、线上并发容量或 Redis 吞吐量。
