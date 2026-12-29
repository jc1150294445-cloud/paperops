from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, model_validator, StringConstraints, field_validator

from app.schemas.document import DocumentSearch, NonBlankText, SectionFilters
from app.schemas.experiment import ExperimentCreate, ExperimentWithTasksCreate
from app.schemas.task import TaskCreate, TaskUpdate


class SkillName(StrEnum):
    POLISH = "academic-polishing"
    PEER = "peer-review"
    REVIEW = "literature-review"
    ABLATION = "ablation-analysis"
    REBUTTAL = "rebuttal-writing"


class AgentChat(BaseModel):
    skill: SkillName | Literal["off"] | None = Field(default=None, description="指定本轮技能，off 关闭匹配")
    agent_mode: Literal["auto", "single", "multi", "literature", "review"] = "single"
    document_ids: list[StrictInt] = Field(default_factory=list, max_length=5)

    @model_validator(mode="after")
    def validate_review(self):
        if self.skill not in (None, "off"):
            if self.agent_mode == "literature":
                raise ValueError("联网找文献不能使用科研技能")
            if (self.agent_mode == "review") != (self.skill == SkillName.REVIEW):
                raise ValueError("文献综述技能须在综述模式下选取参考文献，其他技能请使用普通对话")
        if self.agent_mode == "review":
            if (self.paper_id is None or len(self.document_ids) < 2
                    or len(set(self.document_ids)) != len(self.document_ids)):
                raise ValueError("请在同一项目中选择 2–5 篇不同的参考文献")
        elif self.document_ids:
            raise ValueError("仅文献综述模式可选文献")
        return self
    conversation_id: UUID | None = None
    paper_id: int | None = None
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]

    @field_validator("message")
    @classmethod
    def validate_text(cls, message):
        if "\0" in message:
            raise ValueError("消息不能包含空字符")
        return message


class ConfirmAction(BaseModel):
    approved: StrictBool


class ToolArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GraphArguments(ToolArguments):
    paper_id: StrictInt
    query: NonBlankText = Field(max_length=100)


class DocumentSearchArguments(DocumentSearch, ToolArguments):
    doc_type: Literal["review", "draft", "reference"] | None = None


class DocumentListArguments(ToolArguments):
    paper_id: int | None = None
    doc_type: NonBlankText | None = Field(default=None, max_length=30)


class ReadSectionArguments(SectionFilters, ToolArguments):
    document_id: int


class PaperArguments(ToolArguments):
    paper_id: int


class TaskFilters(ToolArguments):
    status: str | None = None
    priority: int | None = None
    paper_id: int | None = None
    experiment_id: int | None = None
    task_type: str | None = None


class ExperimentFilters(ToolArguments):
    paper_id: int | None = None
    run_code: str | None = None


class CreateTaskArguments(TaskCreate, ToolArguments):
    pass


class UpdateTaskArguments(TaskUpdate, ToolArguments):
    task_id: int


class CreateExperimentArguments(ExperimentCreate, ToolArguments):
    pass


class RecordExperimentWithTasksArguments(ExperimentWithTasksCreate, ToolArguments):
    experiment: CreateExperimentArguments
    tasks: list[CreateTaskArguments] = Field(min_length=1)


class LiteratureQuery(ToolArguments):
    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=160,
                                            pattern=r"^[^\x00-\x1f]+$")]
    limit: int = Field(default=5, strict=True, ge=1, le=10)
    from_year: int | None = Field(default=None, strict=True, ge=1800, le=2100)


class PlannedTask(ToolArguments):
    title: NonBlankText = Field(max_length=50)
    deliverable: NonBlankText = Field(max_length=500)
    priority: StrictInt = Field(ge=1, le=3)
    day: StrictInt = Field(ge=1, le=7, description="排期窗口内的第几天，起始日为 1")
    evidence: list[NonBlankText] = Field(default_factory=list, max_length=4)


class ResearchPlan(ToolArguments):
    tasks: list[PlannedTask] = Field(min_length=1, max_length=5)


class PlanReview(ToolArguments):
    checks: list[Literal["pass", "unsupported", "conflict", "infeasible", "vague",
                         "duplicate", "off_target", "retrieve"]] = Field(
        min_length=1, max_length=5, description="按原顺序每项给一个结论，只有完全通过才选 pass")
    query: str = Field(max_length=80, pattern=r"^[^\x00-\x1f]*$",
                       description="仅 retrieve 时填写本地原文检索关键词，否则为空字符串")
