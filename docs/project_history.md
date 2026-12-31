# PaperOps 从任务清单到科研工作台

共 13 节，每节 4 个例子。第 1 节依据早期练习和最初需求，第 2 至 7 节按首个 Git 快照拆解，第 8 至 10 节按后续提交顺序整理，第 11 节是两次本地改造，第 12 节是检索规模实验，第 13 节记录正式检索改造。

[连接池学习笔记](db_pool.md)　[论文缓存学习笔记](document_revisions.md)　[检索规模实验](retrieval_scale.md)　[检索优化笔记](retrieval_optimized.md)　[新版交互报告](retrieval_optimized.html)

## 01  从一句问候到能保存的任务清单

在 PyCharm 打开 E:\fastapi\paperops。按两次 Shift 搜文件名，再按 Ctrl+F 找函数或关键词。最早的单文件练习位于旁边的 pythonProject1，阅读时无需运行它。

### 01   让浏览器和 Python 说上话

FastAPI 让网址对应到 Python 函数。Uvicorn 等待浏览器发来请求。

**举例**　早期练习里访问 /hello/小李?times=2，会收到两次“你好，小李！”。改名字和次数，就能看出哪部分来自网址。

打开 `../pythonProject1/main.py`，搜 `say_hello`。

### 02   用一张清单管理五种操作

最初把任务存在 tasks_db 列表里，用 next_id 发编号。新建、列出、看一条、改一部分、删除，各有一个接口。

**举例**　新建“核对南向实验”，按编号点开，只把状态改成 done，标题应该保留。关掉 Python 后，内存里的修改会丢。

打开 [app/routers/tasks.py](../app/routers/tasks.py)，搜 `create_task`、`list_tasks`、`get_task`、`update_task`、`delete_task`。

### 03   把填错的表单拦在门口

Pydantic 规定哪些字段能填、可以填什么。创建时要有标题，局部修改时可以只发一个状态。

**举例**　给优先级填 5，或把状态写成 finished，接口会拒绝。改成 1 到 3 之间的值和 todo 或 done 即可。

打开 [app/schemas/task.py](../app/schemas/task.py)，搜 `TaskCreate`、`TaskUpdate`。

### 04   让任务在重启后还在

psycopg2 连接 PostgreSQL。启动时建表，空表才插入五条中文示例。数据库分配编号，RealDictCursor 按字段名返回结果。

**举例**　把任务改成已完成，重启后再查。只要表里还有记录，就能看到原来的修改，也不会再多出五条示例。

打开 `../pythonProject1/main.py`，搜 `connect_db`、`init_db`、`lifespan`。

**核对依据**　内存版依据早期需求整理。磁盘上的练习已接入数据库，第 2、3 步指向现版实现。

## 02  让任务跟着论文和实验走

最早的 Git 提交 ec58376 已包含完整工作台。下面六节按代码之间的依赖拆开讲，便于从头学。它们没有逐项的提交时间记录。

### 05   把一个大文件拆成几层

接口负责接收请求，表单负责检查输入，服务负责具体操作，数据库配置放在 core。前端通过 HTTP 调用后端。

**举例**　点开任务详情，先在 routers/tasks.py 找 get_task，再看 services/task_service.py 里的同名函数。后者才会查数据库。

打开 [app/routers/tasks.py](../app/routers/tasks.py)、[app/services/task_service.py](../app/services/task_service.py)，搜 `get_task`。

### 06   给每篇论文一个独立编号

论文表保存代号、标题和进度。文档、任务、实验通过 paper_id 说明自己属于哪篇论文。

**举例**　VISION-DEMO 和 EDGE-DEMO 都可以有“补充实验”。切换项目后，按论文编号筛选就能分开两份待办。

打开 [app/services/paper_service.py](../app/services/paper_service.py)、[app/core/db.py](../app/core/db.py)，搜 `create_paper`、`paper_id`。

### 07   让实验记录和待办能互相找到

实验记录保存设置、指标和结论。任务可以绑定实验，系统会检查它们属于同一篇论文。打包录入时，相关写入一起成功或一起撤销。

**举例**　保存 R61 并安排“复核南向显著性”。如果打包中的任务保存失败，不应留下只有一半的记录。

打开 [app/services/experiment_service.py](../app/services/experiment_service.py)、[app/services/task_service.py](../app/services/task_service.py)，搜 `check_binding`、`write_transaction`。

### 08   安排截止日并防止覆盖别人的修改

任务加上排期和版本号。保存时可以带上打开页面时的版本，数据库只有在版本仍相同时才接受修改。

**举例**　两人同时打开第 3 版。甲保存后变成第 4 版，乙带第 3 版提交会收到 409，先对照最新内容再改。

打开 [app/services/task_service.py](../app/services/task_service.py)、[app/routers/tasks.py](../app/routers/tasks.py)，搜 `expected_version`。

**自己试一次**　在测试数据中查看同一实验关联的任务，想一想 paper_id 负责区分哪篇论文，experiment_id 又负责区分什么。

## 03  从散落的文件找到一段原文

审稿人问“南向结果是否显著”。第一件事是找到原文，接着核对实验记录。这里用 VISION-DEMO 的模拟数据演示。

### 09   导入前先看解析结果

PDF、DOCX、TXT 和 Markdown 的内部格式不同。程序统一提取文字，先预览，再由用户决定是否保存。PDF 使用 pypdf 解析。

**举例**　一篇双栏 PDF 可能把左右栏拼错。先看预览中数字和单位有没有错位，避免把错误内容带进搜索。

打开 [app/services/file_service.py](../app/services/file_service.py)、[app/services/parse_worker.py](../app/services/parse_worker.py)，搜 `preview`。

### 10   按章节切开长文

保存原文时，程序也记下每个片段的顺序和章节标题。查资料时可以先看目录，再沿着编号读需要的部分。

**举例**　先找到“审稿意见 1”，再看里面关于 R61 的两句话。想复核时，可以从片段号回到原文。

打开 [app/services/document_service.py](../app/services/document_service.py)，搜 `split_document`、`read_document_section`。

### 11   让关键词能找到不同写法

BM25 根据词语匹配情况给段落排序。早期混合检索还用中英文词表，把明确的同义表达放在一起比较。

**举例**　中文写“降雨”，英文材料写 rainfall。词表可以把它们关联起来。遇到没收录的术语，仍可能找不到。

打开 [app/services/document_service.py](../app/services/document_service.py)、[app/services/hybrid.py](../app/services/hybrid.py)，搜 `rank_chunks`、`ALIASES`。

### 12   并排比较参考文献

选同一项目的 2 至 5 篇参考文献，程序按方法、数据、结果、贡献和局限定位原文，生成能回查出处的对照表。

**举例**　论文甲按城市划分训练集，乙按年份划分。先读两篇的数据设置再看分数。空白格表示未定位到对应文字。

打开 [app/services/comparison_service.py](../app/services/comparison_service.py)、[frontend/documents.js](../frontend/documents.js)，搜 `reference_matrix`。

**自己试一次**　先查 R61 的南向，再查 R999 的南向。两次都出现“南向”时，为什么还要核对实验编号？

## 04  让 AI 查资料，把写入留给人确认

把查论文、查实验、改任务这些现有能力交给对话框使用。模型负责理解问题，程序仍然负责检查参数、权限和实际写入。

### 13   让模型选择已有工具

OpenAI Python 客户端负责和已配置的模型通信。模型提出调用哪一个工具，程序检查参数后复用原有服务。

**举例**　问“有哪些高优先级待办”，程序可以按优先级 3 和 todo 查任务。实际列表来自数据库。

打开 [app/agent/tools.py](../app/agent/tools.py)、[app/agent/orchestrator.py](../app/agent/orchestrator.py)，搜 `execute_read`、`run_agent`。

### 14   在对话里接着问，随时看进展

上下文保存本轮关注的论文和近期对话。SSE 让页面在请求结束前收到步骤、工具结果和回答片段。

**举例**　先问“查 R61”，接着问“南向呢”。观察页面的检索步骤，再从运行详情确认它实际用了哪条记录。

打开 [app/agent/context.py](../app/agent/context.py)、[app/routers/agent.py](../app/routers/agent.py)，搜 `remember`、`stream_chat`。

### 15   给 AI 提议的修改加确认按钮

助手先保存待审批内容。批准时锁定这条申请，拦住重复点击。批量操作遇到错误，可以撤销本批改动并记录失败。

**举例**　让助手加两条复核任务。批准前先检查任务表，拒绝后应保持原样。重复批准同一申请也不应多写一次。

打开 [app/services/agent_service.py](../app/services/agent_service.py)、[app/routers/agent.py](../app/routers/agent.py)，搜 `FOR UPDATE`、`SAVEPOINT`、`confirm`。

### 16   让其他客户端只读查询

通过 MCP 把选定的读取工具提供给本地客户端。启动时绑定项目，客户端不能自行换项目或调用删除操作。

**举例**　在编辑器里查这篇论文的实验结果。若要新建复核任务，回到工作台核对申请。后续账号版还会检查访问身份。

打开 [app/mcp_server.py](../app/mcp_server.py)，搜 `READERS`、`authorized_read`。

**自己试一次**　在项目里找到 confirm_action，再找真正写数据库的代码。两人同时按下批准时，哪一行让第二次请求等一等？

## 05  把模糊问题变成可检查的科研计划

同一句话可能同时要求查资料、核对数字和安排后续工作。下面四步说明系统怎样拆开这些要求。

### 17   先判断应该查什么

自动模式先选择路线，预览计划可在实际执行前查看意图。已有明确实验编号时，会按编号读取记录。

**举例**　“置信区间是什么”可以直接解释。“R61 的南向如何”则需要查实验。预览时还没有向任务表写任何东西。

打开 [app/agent/routing.py](../app/agent/routing.py)、[app/agent/orchestrator.py](../app/agent/orchestrator.py)，搜 `choose`、`preview_plan`。

### 18   让不同角色分头阅读

多 Agent 模式可把审稿原文、实验和待办分给不同角色并行查看，再由核验角色对照原材料整理。简单问题可以只用单 Agent。

**举例**　一位找审稿人要求，一位读 R61，一位查有没有重复待办。最后对照三份材料，判断还缺什么。

打开 [app/agent/team.py](../app/agent/team.py)，搜 `dispatch`、`collaborate`。

### 19   检查数字和计划约束

提计划时先提取用户要求，检查任务数量、方向和数值。独立审查可以提出问题，修订、重试和复审共用调用预算。

**举例**　只要求一项南向复核，就不能交付四项。把南向 2.31% 写成东向 6.42% 也需要纠正。反复失败时停止尝试。

打开 [app/agent/facts.py](../app/agent/facts.py)、[app/agent/plan_contract.py](../app/agent/plan_contract.py)、[app/agent/critic.py](../app/agent/critic.py)、[app/agent/plan_budget.py](../app/agent/plan_budget.py)，搜 `inspect`、`PlanBudget`。

### 20   生成可回查的多篇综述

每篇文献单独选片段，让不同角色比较方法和实验，再检查引用编号及数值。保留来源，读者能自己复核。

**举例**　综述说“方法甲误差更低”，先找这句话的引用，再确认两篇论文用了相同单位和测试条件。

打开 [app/agent/review.py](../app/agent/review.py)、[app/services/document_service.py](../app/services/document_service.py)，搜 `check_refs`、`review_sources`。

**自己试一次**　试着区分“记录里确实写了 2.31%”和“实验结论显著”。有了数字，还缺哪一条证据？

## 06  把每天重复的科研工作交给工作台

这一节仍属于首个 Git 快照已有的功能。联网导入、模型调用和本地数据分析有不同的运行条件，演示时可以先选不依赖外部服务的步骤。

### 21   找文献，确认后导入开放全文

httpx 调用 Crossref 查题录，DOI 帮助辨认同一篇论文。用户确认后通过 OpenAlex 等来源定位开放全文。

**举例**　输入研究方向，看到一篇标题合适的论文。先确认 DOI 和来源，只有题录时不能把摘要当成全文。

打开 [app/services/literature_service.py](../app/services/literature_service.py)、[app/services/fulltext_service.py](../app/services/fulltext_service.py)，搜 `search_literature`、`locate`。

### 22   把慢下载交给后台

PostgreSQL 记录任务状态。后台领取一条任务时跳过别人正在处理的记录。可选 Celery 配合 Redis 传递消息，领取令牌用来判断结果是否仍有效。

**举例**　提交几篇文献后关掉网页。稍后回来仍可看进度。旧的下载任务迟到时，不能覆盖新一轮处理结果。

打开 [app/services/import_service.py](../app/services/import_service.py)、[app/worker.py](../app/worker.py)，搜 `reserve`、`finish`。

### 23   保存常用检索结果

cachetools 在进程内短暂保存结果，可选 Redis 让不同进程共享。重复查询可以省去重新排序的工作。之前所有论文共用一个版本号。

**举例**　今天连续搜三次“南向”，后两次有机会直接复用。最初另一篇论文更新也会影响它，这就引出了最后一节的改造。

打开 [app/core/cache.py](../app/core/cache.py)，搜 `DocumentCache`、`read`。

### 24   从表格到实验图表、记忆和周报

CSV 先预览再确认。工作台按单位比较实验，可保存项目决策、按周汇总任务和实验，并导出 Markdown。

**举例**　基线误差 3.1，新实验 2.8，差值是 −0.3。把“下周复查数据划分”写成项目记忆，随后核对周报中的进度。

打开 [app/services/csv_service.py](../app/services/csv_service.py)、[frontend/charts.js](../frontend/charts.js)、[app/services/workspace_service.py](../app/services/workspace_service.py)，搜 `CSV`、`weekly`。

**自己试一次**　打开工作台首页，先查本周待办，再查实验快照。项目记忆需要明确授权才能跨对话使用，录入实验记录也不会自动启动训练。

## 07  从能点开页面到能复查结果

首个 Git 快照还包含控制台、运行记录和多种评测脚本。用同一个问题走一遍页面，比单独记住每个文件名更容易。

### 25   把接口变成能操作的页面

HTML 摆放表单，JavaScript 请求后端数据并更新界面。工作台把项目总览、论文资料、实验和待办串起来。

**举例**　选中 VISION-DEMO，在总览找到待办，再去实验页看 R61 的四个方向。空指标不会自动变成零。

打开 [frontend/index.html](../frontend/index.html)、[frontend/api.js](../frontend/api.js)、[frontend/charts.js](../frontend/charts.js)，搜 `R61`、`fetch`。

### 26   把一次对话留下来复查

系统把问题、工具参数、执行结果和待审批动作关联到运行记录。在开发者视图里可以看过程，再核对数据库里实际发生了什么。

**举例**　助手说“已安排复核”，先看运行记录里是待审批还是已批准，再看任务列表。两处对照能发现回答和实际操作的差异。

打开 [app/routers/agent.py](../app/routers/agent.py)、[app/services/agent_service.py](../app/services/agent_service.py)，搜 `list_runs`、`get_run`、`save_run`。

### 27   用固定案例重演出错过程

离线脚本用预设的模型回答，代替每次都联网调用。可以安排同样的错误反复出现，比较不同处理办法。

**举例**　让模型第一次返回不合要求的参数，或者让第二项任务写入失败。检查系统能否给出明确反馈，并且不留下半批数据。

打开 [evals/run_eval.py](../evals/run_eval.py)、[evals/offline_model.py](../evals/offline_model.py)，搜 `replay`、`verify_bundle`。

### 28   区分答对、纠正和放弃

配对评测把同一题交给不同方案，再看结果、耗时和调用次数。真实模型专项另有脚本，需要显式启用，可能产生费用。

**举例**　R61 南向正确值是 2.31%。如果第一稿写错，第二稿改对，算纠正。如果因为证据不足而没提交，说明拦住了错误，但不能记成答对。

打开 [evals/compare.py](../evals/compare.py)、[evals/repeat.py](../evals/repeat.py)、[evals/live.py](../evals/live.py)，搜 `compare`、`verdict`、`correct`。

**自己试一次**　在 PyCharm 中打开 tests/test_evals.py，找 test_offline_smoke_isolated。观察它如何确认评测结束后原来的任务和对话没有改变。

## 08  从关键词匹配到核对证据

从这里开始可以按 Git 提交追踪变化。三个检索相关提交依次是 9931549、310ef66、1127c67。它们回答三个问题，怎么找到原文、要不要采用、回答是否符合原意。

### 29   让含义相近的表述也能相遇

本地 E5 模型把段落变成一串数字，pgvector 在 PostgreSQL 里比较它们的相似程度。RRF 合并关键词和向量两份排名，BGE 再细读候选段落。

**举例**　搜“如何划分样本”，原文可能只写了“训练集与测试集按年份分开”。即使字面不同，也有机会找到它。

打开 [app/core/semantic.py](../app/core/semantic.py)、[app/services/vector_service.py](../app/services/vector_service.py)，搜 `embed`、`nearest`、`combine`。

### 30   找不到证据时先停下来

系统可以检查实验编号、原话和关键词，必要时换一种问法再搜。回答生成后，程序还会对照出处检查数字和引用。

**举例**　问 R999 的南向提升时，最接近的段落可能在讲 R61。严格筛选应保留“证据不足”这个结果。

打开 [app/services/quality.py](../app/services/quality.py)、[app/agent/citations.py](../app/agent/citations.py)，搜 `verify`、`unsupported`。

### 31   跨语言找证据，再看结论是否说反了

跨语种匹配增加了专门的筛选条件。可选本地 NLI 模型比较引用原句和回答，标记支持、待核实或可能冲突。

**举例**　原文写“差异未达显著”，回答却写“显著改善”。即便数字和引用编号都对，也需要复核这句话。

打开 [app/agent/entailment.py](../app/agent/entailment.py)、[app/services/quality.py](../app/services/quality.py)，搜 `assess`、`cross_candidate`。

### 32   用独立问题看放宽筛选的代价

固定问题和参考答案，分别记录找对了多少、有答案却被拒多少、无答案仍返回多少。这样能区分找错和过滤太严。

**举例**　项目已有的跨语种模拟集里，自适应筛选首位命中 9/12，无答案误召回 0/12。取消筛选后变成 11/12 和 10/12。

打开 [evals/semantic_eval.py](../evals/semantic_eval.py)、[frontend/multilingual.json](../frontend/multilingual.json)，搜 `multilingual`、`adaptive`。

**核对依据**　这些数字来自仓库已有的小样本记录。它们衡量检索候选，无法据此推断真实论文问答的准确率。可对照 evals/run_eval.py 看离线流程怎么测。

## 09  把查资料、复核、协作连起来

这一节依次对应 317b2fe、bb1eeb3、2f69bdd、e81dc22。它们让一件跨多天的工作能接着做，还能看清谁可以查看或修改哪些内容。

### 33   把长任务拆成能继续的步骤

科研工作流会把进度、材料和待确认事项写进数据库。后台领取可继续的步骤，遇到需要人选择的地方先停下。

**举例**　已经选好文献，第二天回来还能接着核对证据、提出实验任务。最终写入仍需核对和批准。

打开 [app/agent/workflow.py](../app/agent/workflow.py)、[app/services/workflow_service.py](../app/services/workflow_service.py)，搜 `advance`、`claim`、`finish`。

### 34   从一条实验记录找到相关资料

项目图谱把论文、实验、文档、任务和工作流之间的关系画出来。系统还能沿着已有连接查附近的记录。

**举例**　点开 R61，看看有哪些任务绑定这次实验，再回到论文中心找原文。图中的连线表示有关联，不能直接说明因果。

打开 [app/services/graph_service.py](../app/services/graph_service.py)、[frontend/graph.js](../frontend/graph.js)，搜 `project_graph`、`neighbors`。

### 35   从原文提取待核对的关系

用户授权后，后台可在预算内请模型提取关系，保存对应原句。原文改变时，数据库触发器会清掉相关旧提取结果。

**举例**　模型提出“方法甲使用数据集乙”。先打开引文核对，再决定是否接受。原文没有提到乙时，不能凭常识补上。

打开 [app/agent/extraction.py](../app/agent/extraction.py)、[app/services/extraction_service.py](../app/services/extraction_service.py)、[app/core/db.py](../app/core/db.py)，搜 `extract`、`invalidate_graph_extraction`。

### 36   给每位成员一张有范围的通行证

PyJWT 处理登录凭证，服务端还会检查会话是否有效。按项目分配查看、编辑、负责人权限，个人对话和审批另按账号隔离。

**举例**　小李能编辑论文甲，只能读论文乙。即使直接提交修改乙的请求，系统仍会按登录身份拒绝写入。退出后原会话失效。

打开 [app/services/auth_service.py](../app/services/auth_service.py)、[app/services/access.py](../app/services/access.py)，搜 `authenticate`、`require`、`resource`。

**自己试一次**　从一个任务的编号出发，依次回答它属于哪篇论文、引用哪次实验、当前登录者能不能修改它。

## 10  让项目能部署、能排查、能重复验证

最后三次已提交的变化是 129be79、a9f02ac、557f2a1。前两步同属一次部署改造。这里把服务怎样启动和出现问题怎样查分开讲。

### 37   把需要一起运行的服务写在一处

Docker Compose 描述后端、带向量扩展的 PostgreSQL、缓存和消息服务之间的连接。文档缓存和后台消息各用独立 Redis 实例。

**举例**　缓存空间不够时，可以淘汰一条旧搜索。等待下载的任务消息不能跟着被淘汰，所以两边使用不同存储策略。

打开 [compose.yaml](../compose.yaml)、[app/worker.py](../app/worker.py)，搜 `cache`、`broker`。

### 38   查清一次请求慢在哪里

中间件给请求分配编号。Prometheus 收集耗时和错误等统计，Grafana 负责展示趋势。监控需要启用对应服务。

**举例**　页面偶尔很慢，先看哪个接口的耗时升高，再用请求编号对照日志。只看平均值，可能忽略少数等待特别久的人。

打开 [app/core/middleware.py](../app/core/middleware.py)、[app/core/metrics.py](../app/core/metrics.py)，搜 `X-Request-ID`、`record_http`。

### 39   把五类科研要求变成可选技能

工作台提供学术润色、审稿回复、模拟审稿、消融分析和文献综述。PyYAML 读取随项目提供的技能说明，技能本身不会新增写权限。

**举例**　写回复信时，现有实验只支持“有改善趋势”。核验有问题时，保留可核对的记录和原问题，避免把草稿里的断言当成事实。

打开 [app/agent/skills.py](../app/agent/skills.py)、[app/agent/grounded_reply.py](../app/agent/grounded_reply.py)、[skills/](../skills/)，搜 `catalog`、`select`、`compose`。

### 40   把检查步骤写进仓库

GitHub Actions 配置在独立 PostgreSQL 环境里编译检查、跑 pytest，再跑离线 Agent 样例。固定的模拟回答能重复触发异常分支。

**举例**　改完审批逻辑，既要试批准一次，也要试同时批准两次。想对比多角色流程，还可以用同一批问题逐项比较。

打开 [.github/workflows/ci.yml](../.github/workflows/ci.yml)、[evals/run_eval.py](../evals/run_eval.py)、[evals/compare.py](../evals/compare.py)，搜 `pytest`、`evaluate`。

**核对依据**　本地有 CI 配置不代表远端已经运行成功。用 PyCharm 的 Git 日志查提交号，能看到每次提交实际包含哪些文件。

## 11  最近的两次改造，连接和缓存分别省了什么

这两项是工作区中的后续改动。连接池省去反复接通数据库的时间。文档缓存省去同一批材料的重复检索和排序。两者可以一起工作。

### 41   先借一条已经连好的线路

服务启动时用 psycopg2 自带的 ThreadedConnectionPool 建立 4 条连接。用完归还，借出前重置只读等设置。默认每次排队最多等 2 秒。

**举例**　普通成员看任务要查身份、查权限、读任务。之前 100 次请求建了 300 条连接。启用固定池后，预热后的 100 次请求没有额外建连接。

打开 [app/core/db_pool.py](../app/core/db_pool.py)、[app/main.py](../app/main.py)、[scripts/bench_db_pool.py](../scripts/bench_db_pool.py)，搜 `start_pool`、`connection`。

### 42   给每篇论文单独记一个版本

数据库新增 paper_document_revisions 表。文档或片段变化时，触发器自动更新对应论文的版本。保存失败撤销时，版本也一起恢复。

**举例**　同一书架上，甲换了新版，乙没有变。现在只要替换甲的标签。复制或移动材料时，要看实际改到了哪些论文。

打开 [app/core/document_revisions.py](../app/core/document_revisions.py)、[app/core/db.py](../app/core/db.py)，搜 `refresh_paper_revisions`。

### 43   跨论文搜索只核对有权看到的论文

单篇只查自己的版本。跨论文查询把当前可见论文的编号和版本按顺序组合。检索结果仍按问题、类型、策略等条件分开保存。

**举例**　你能看甲、乙，看不到丙。丙更新不会影响搜索。甲更新或你失去甲的权限时，下一次搜索会重新核对版本。

打开 [app/services/document_service.py](../app/services/document_service.py)、[app/core/cache.py](../app/core/cache.py)，搜 `cached_read`、`read`。

### 44   让旧查询晚到也不会覆盖新结果

一次读取始终查看同一时刻的数据。旧请求即使稍后才写入缓存，也只会放到旧版本名下。新请求只会取当前版本。

**举例**　只更新甲，连续做 20 轮。乙的重复搜索从 0 次命中变成 20 次命中。甲和同时包含甲乙的查询仍每轮重算。

打开 [scripts/bench_document_revisions.py](../scripts/bench_document_revisions.py)、[tests/test_document_revisions.py](../tests/test_document_revisions.py)，搜 `measure`、`test_late_fill`。

**自己试一次**　拿一张纸分别画出“打开任务详情”和“搜论文乙”的过程。前者看连接怎么借还，后者看数据库如何决定旧结果还能不能用。

## 12  优化前，十万个片段里找五条要多久

这节记录改造前的基准。用 128 段模拟材料重复生成四档数据，每档查相同的 5 个问题。第 13 节对照新版，检索质量还需真实论文验证。

### 45   先弄清缓存放在哪里

在 PyCharm 直接运行时，默认用 cachetools 把结果存在当前 Python 进程里。Docker Compose 默认用 Redis，让几个进程共用结果。

**举例**　像个人笔记和课题组共享笔记。无论用哪一本，都要先找 PostgreSQL 核对论文版本。Redis 暂时连不上时，程序可以退回个人笔记。

打开 [app/core/cache.py](../app/core/cache.py)、[app/core/config.py](../app/core/config.py)、[compose.yaml](../compose.yaml)，搜 `DocumentCache`、`REDIS_ENABLED`。

### 46   把第一次查和重复查分开计时

每个问题先用空的结果缓存查一次，随后连查五次。脚本会检查每一次内容是否一致。模型已经预热，计时也不含生成回答。

**举例**　10 万片段下，混合检索加精排首次中位耗时约 4.16 秒，命中本地缓存约 0.51 毫秒。只测重复问题，容易高估系统速度。

打开 [scripts/bench_retrieval_scale.py](../scripts/bench_retrieval_scale.py)，搜 `measure`、`summarize`。

### 47   只展示五条，程序实际读了多少

旧版关键词、纯向量、混合、混合加精排四条路径都会先读取范围内的全部片段。关键词还要逐段计算词频和分数。

**举例**　纯向量检索像是先搬回十万页纸，再查目录。读回正文约用 592 毫秒，数据库里查最接近的向量约用 133 毫秒。

打开 [app/services/document_service.py](../app/services/document_service.py)、[app/services/vector_service.py](../app/services/vector_service.py)，搜 `_search_documents`、`nearest`。

### 48   试一次先查目录，再取正文

先在独立实验里换顺序。先用向量取编号，再按前五名的编号取原文。两种方法用相同材料，逐条核对结果。

**举例**　10 万片段下，从 803 毫秒降至 136 毫秒。四档共 20 组的前五条内容、次序和分数都相同。下一步是接入正式接口。

打开 [scripts/bench_vector_candidates.py](../scripts/bench_vector_candidates.py)，搜 `baseline`、`compare`。

**自己试一次**　用浏览器打开 docs/retrieval_scale.html，选 10 万片段，再切换到“降雨预报 误差”。对比关键词和纯向量耗时，观察缓存命中后还剩多少差别。

## 13  让检索引擎只取需要的原文

本次调整接入文档检索接口。先判断是否有可用的现成结果。没有时，按检索方式决定要查哪份目录、读哪些片段。

### 49   纯向量检索先查编号

pgvector 在授权范围内排出最接近的片段编号。Python 只取前几条正文，再按原排名返回。取正文时再检查论文、文档类型和权限。

**举例**　搜 R61 只要 5 条，10 万条中只读回 5 条正文。配对测试的中位耗时从 751 毫秒降至 147 毫秒。

打开 [app/services/document_service.py](../app/services/document_service.py)、[app/services/vector_service.py](../app/services/vector_service.py)，搜 `_read_chunks`、`combine`。

### 50   关键词先建一份倒排索引

就像书后的索引页，程序记下每个词在哪些段落出现、出现几次、是否在标题中。换一个问题时可以直接找到相关段落打分。

**举例**　搜过“降雨误差”，再搜“降雨预报”。问题变了，旧答案不能直接用，但两个问题都能查“降雨”这条索引。

打开 [app/services/lexical_index.py](../app/services/lexical_index.py)，搜 `get_or_build`、`postings`、`search`。

### 51   混合检索合并两份名单

关键词和向量分别给出候选。已读过的正文无需再取。索引按论文版本和文档类型区分，资料变化后会重新建立。

**举例**　关键词选出 16 条，向量也选出 16 条。如果有 5 条相同，向量这一步只需再读 11 条。

打开 [app/services/hybrid.py](../app/services/hybrid.py)、[app/services/vector_service.py](../app/services/vector_service.py)，搜 `fuse`、`missing`。

### 52   算清建目录的时间

首次建立索引需要额外计算。索引只在当前进程复用，默认有效期 10 分钟。超出预算时，程序回到逐条检索。

**举例**　10 万条不同正文的模拟实验中，首次查询用 7.10 秒，旧方法同题约 4.20 秒。索引建好后，5 个问题的中位耗时约 75 毫秒。

打开 [scripts/bench_retrieval_scale.py](../scripts/bench_retrieval_scale.py)，搜 `distinct_keywords`、`cold`。

**自己试一次**　打开 docs/retrieval_optimized.html，切换问题和规模。区分首次建索引、换题复用索引、同题命中结果缓存这三种等待时间。
