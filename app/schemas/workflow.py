from typing import Annotated, Literal

from pydantic import BaseModel, Field, StrictInt, model_validator

from app.schemas.document import DOI, NonBlankText


class StartFlow(BaseModel, extra="forbid"):
    paper_id: StrictInt
    topic: NonBlankText = Field(min_length=2, max_length=160)
    source: Literal["library", "online"]
    approved: bool = Field(strict=True)


class FlowAction(BaseModel, extra="forbid"):
    action: Literal["select", "pause", "resume", "retry", "reselect", "approve", "cancel"]
    version: StrictInt
    approved: bool = Field(default=False, strict=True)
    dois: list[DOI] = Field(default_factory=list, max_length=5)
    document_ids: list[StrictInt] = Field(default_factory=list, max_length=5)

    @model_validator(mode="after")
    def validate_selection(self):
        count = len(self.dois) + len(self.document_ids)
        if self.action == "select":
            if not 2 <= count <= 5 or len(set(self.document_ids)) + len({d.lower() for d in self.dois}) != count:
                raise ValueError("请选择 2–5 篇不同文献")
        elif count:
            raise ValueError("此操作无需选择文献")
        return self


class ResearchGap(BaseModel, extra="forbid"):
    question: NonBlankText = Field(max_length=300)
    rationale: NonBlankText = Field(max_length=600)
    refs: list[Annotated[str, Field(pattern=r"^S[1-9][0-9]?$")]] = Field(min_length=2, max_length=5)


class ExperimentStep(BaseModel, extra="forbid"):
    title: NonBlankText = Field(max_length=50)
    deliverable: NonBlankText = Field(max_length=500)
    priority: StrictInt = Field(ge=1, le=3)


class ExperimentProposal(BaseModel, extra="forbid"):
    hypothesis: NonBlankText = Field(max_length=300)
    baseline: NonBlankText = Field(max_length=300)
    variable: NonBlankText = Field(max_length=300)
    metric: NonBlankText = Field(max_length=300)
    steps: list[ExperimentStep] = Field(min_length=2, max_length=6)
