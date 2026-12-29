import json
from dataclasses import dataclass

from pydantic import BaseModel, ValidationError

from app.schemas.agent import (
    CreateExperimentArguments,
    CreateTaskArguments,
    DocumentListArguments,
    DocumentSearchArguments,
    ExperimentFilters,
    GraphArguments,
    PaperArguments,
    ReadSectionArguments,
    RecordExperimentWithTasksArguments,
    TaskFilters,
    ToolArguments,
    UpdateTaskArguments,
)
from app.schemas.task import TaskUpdate
from app.services import (
    check_experiment_id_range,
    check_paper_id_range,
    document_service,
    experiment_service,
    graph_service,
    is_int32,
    paper_service,
    task_service,
)
from app.services.agent_service import ActionExecutionError


class ToolInputError(Exception):
    pass


@dataclass(frozen=True)
class Tool:
    description: str
    schema: type[BaseModel]


READ_TOOLS = {
    "graph_neighbors": Tool("按实验编号或节点名称查询项目知识图谱，最多 20 条直接关系，inferred 为文本线索", GraphArguments),
    "list_paper_docs": Tool("列出论文文档及章节目录，使用返回的 id 作为 document_id", DocumentListArguments),
    "read_document_section": Tool("按章节名或片段起止编号精读原文，每次最多 10 个片段", ReadSectionArguments),
    "search_paper_docs": Tool("检索论文草稿和审稿意见，支持关键词与本地语义匹配，返回原文、文档标题和片段编号", DocumentSearchArguments),
    "list_papers": Tool("列出论文", ToolArguments),
    "get_paper": Tool("按编号查询一篇论文", PaperArguments),
    "list_tasks": Tool("按状态、优先级、论文或类型筛选任务", TaskFilters),
    "list_experiments": Tool("按论文或运行编号筛选实验", ExperimentFilters),
}
WRITE_TOOLS = {
    "create_task": Tool("提议新建任务，需要人工批准", CreateTaskArguments),
    "update_task": Tool("提议修改任务，需要人工批准", UpdateTaskArguments),
    "create_experiment": Tool("提议记录实验，需要人工批准", CreateExperimentArguments),
    "record_experiment_with_tasks": Tool("记录实验并创建关联任务，需人工批准", RecordExperimentWithTasksArguments),
}
TOOLS = {**READ_TOOLS, **WRITE_TOOLS}


def tool_definitions():
    return [
        {
            "type": "function",
            "function": {
                "name": name, "description": tool.description,
                "parameters": tool.schema.model_json_schema(),
            },
        }
        for name, tool in TOOLS.items()
    ]


def validate_arguments(name, arguments):
    tool = TOOLS.get(name)
    if tool is None:
        raise ToolInputError("未提供该工具")
    try:
        values = tool.schema.model_validate(arguments)
    except ValidationError as error:
        messages = []
        for issue in error.errors(include_input=False):
            loc = issue["loc"]
            if issue["type"] == "extra_forbidden":
                messages.append("包含未定义的参数字段")
            elif not loc and issue["type"] == "value_error":
                messages.append(issue["msg"].removeprefix("Value error, "))
            elif loc and loc[0] in tool.schema.model_fields:
                path = ".".join(str(part) for part in loc)
                messages.append(f"{path} ({issue['type']})")
        raise ToolInputError(", ".join(dict.fromkeys(messages)) or "参数必须符合工具定义") from None

    normalized = values.model_dump(mode="json", exclude_unset=True)
    try:
        text = json.dumps(normalized, ensure_ascii=False, allow_nan=False)
        text.encode("utf-8")
    except ValueError:
        raise ToolInputError("参数包含无效的 JSON 值") from None
    if r"\u0000" in text.replace(r"\\", ""):
        raise ToolInputError("参数不能包含空字符")
    if name in WRITE_TOOLS:
        check_paper_id_range(
            values.experiment.paper_id
            if name == "record_experiment_with_tasks"
            else values.paper_id
        )
        if name in ("create_task", "update_task"):
            check_experiment_id_range(values.experiment_id)
    if name == "update_task":
        if not is_int32(values.task_id):
            raise ToolInputError("任务编号超出有效范围")
        if not {"experiment_id", "due_date"}.intersection(normalized) and not any(value is not None for key, value in normalized.items() if key != "task_id"):
            raise ToolInputError("请提供至少一个要修改的任务字段")
    return values, normalized


def parse_arguments(name, arguments):
    try:
        values = json.loads(arguments)
    except (TypeError, ValueError, RecursionError):
        raise ToolInputError("工具参数必须是有效的 JSON 对象") from None
    return validate_arguments(name, values)


def execute_read(name, arguments):
    readers = {
        "graph_neighbors": graph_service.neighbors,
        "list_paper_docs": document_service.list_documents,
        "read_document_section": document_service.read_document_section,
        "search_paper_docs": document_service.search_documents,
        "list_papers": paper_service.list_papers,
        "get_paper": paper_service.get_paper,
        "list_tasks": task_service.list_tasks,
        "list_experiments": experiment_service.list_experiments,
    }
    return readers[name](**arguments)


def describe_write(name, values):
    if name == "create_task":
        return f"新建任务「{values.title}」"
    if name == "update_task":
        labels = {
            "due_date": "截止日期", "title": "标题", "content": "内容", "priority": "优先级",
            "status": "状态", "paper_id": "关联论文", "task_type": "类型", "source_ref": "来源", "experiment_id": "关联实验",
        }
        fields = "、".join(
            label for key, label in labels.items() if getattr(values, key) is not None or (key in ("experiment_id", "due_date") and key in values.model_fields_set)
        )
        return f"修改编号为 {values.task_id} 的任务，更新{fields}"
    if name == "record_experiment_with_tasks":
        return f"记录实验 {values.experiment.run_code} 并创建 {len(values.tasks)} 条关联任务"
    return f"为编号为 {values.paper_id} 的论文记录实验「{values.run_code}」"


def execute_approved_write(name, arguments, connection):
    if name not in WRITE_TOOLS:
        raise ActionExecutionError
    try:
        values, normalized = validate_arguments(name, arguments)
    except ToolInputError:
        raise ActionExecutionError from None

    if name == "create_task":
        return task_service.create_task(values, connection=connection)
    if name == "create_experiment":
        return experiment_service.create_experiment(values, connection=connection)
    if name == "record_experiment_with_tasks":
        return experiment_service.create_experiment_with_tasks(values, connection=connection)

    normalized.pop("task_id")
    updated = task_service.update_task(
        values.task_id, TaskUpdate.model_validate(normalized), connection=connection,
    )
    if updated is None:
        raise ActionExecutionError
    return updated
