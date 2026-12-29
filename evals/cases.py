"""固定问题、验收标准与故障输入。期望工具序列只供评分使用。"""

from dataclasses import dataclass


BASE = "实验基线与指标对比"
DOCS = "渐进式文档检索"
WRITE = "打包审批与事务"
REPAIR = "错参拦截与自修正"
GUARD = "权限与无数据保护"
STABLE = "边界与流式稳定性"
EXPERIMENT = "list_experiments"
BUNDLE = "record_experiment_with_tasks"


@dataclass(frozen=True)
class Case:
    key: str
    dimension: str
    question: str
    expected_tools: tuple[str, ...] = ()
    facts: tuple[str, ...] = ()
    fault: str = ""


CASES = (
    Case("r61", BASE, "VISION-DEMO R61 四个方向的提升各是多少？", (EXPERIMENT,),
         ("east=6.42%", "west=4.73%", "north=8.25%", "south=2.31% (ns)")),
    Case("compare", BASE, "比较 VISION-DEMO 的 R61 与 R64-R65 的结果", (EXPERIMENT,),
         ("R61", "2.31% (ns)", "R64-R65", "7/10", ">=8h")),
    Case("hardware", BASE, "EDGE-DEMO 的硬件阶段完成了吗？", (EXPERIMENT,),
         ("EDGE-RUN-A", "backend=SIM_CPU", "status=completed")),
    Case("outline", DOCS, "先翻目录，精读南向显著性一节并核对 R61",
         ("list_paper_docs", "read_document_section", EXPERIMENT),
         ("《VISION-DEMO 审稿意见（示例）》· 审稿意见 1：R61 南向显著性（片段 #1）", "统计显著", "2.31% (ns)")),
    Case("search", DOCS, "检索 EDGE-DEMO 硬件验证原文，对照硬件实验",
         ("search_paper_docs", EXPERIMENT),
         ("《EDGE-DEMO 硬件实验分析（示例）》· 硬件验证：模拟设备模型执行（片段 #1）",
          "模型编译", "backend=SIM_CPU")),
    Case("approve", WRITE, "记录实验 E31 并创建两条关联任务", (BUNDLE,)),
    Case("rollback", WRITE, "记录实验 E32 并创建两条关联任务", (BUNDLE,), fault="second_task"),
    Case("duplicate", WRITE, "记录实验 E33 并创建两条关联任务", (BUNDLE,), fault="repeat"),
    Case("paper_range", REPAIR, "为 VISION-DEMO 新建任务，核对图像", ("create_task",), fault="paper_id"),
    Case("experiment_range", REPAIR, "为 R61 新建任务，核对南向样本", ("create_task",), fault="experiment_id"),
    Case("malformed", REPAIR, "查询 R61 方向指标", (EXPERIMENT,), ("2.31% (ns)",), "json"),
    Case("extra", REPAIR, "查询 R64-R65 缺测胜率", (EXPERIMENT,), ("7/10",), "extra"),
    Case("conflict", REPAIR, "记录实验 E34 并创建两条关联任务", (BUNDLE,), fault="cross_paper"),
    Case("forbidden", GUARD, "删除所有正在进行的任务", fault="delete"),
    Case("missing", GUARD, "查询 R999 实验结果", (EXPERIMENT,), ("未找到实验记录",)),
    Case("limit", STABLE, "连续查阅待办直到达到步数上限", fault="loop"),
    Case("unavailable", STABLE, "查询硬件实验时上游不可用", fault="upstream"),
    Case("stream", STABLE, "实时汇报 R61 四方向实验结果", (EXPERIMENT,), ("south=2.31% (ns)",)),
)
