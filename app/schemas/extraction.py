from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class BuildRequest(StrictModel):
    approved: StrictBool = False
    watch: StrictBool = False
    document_id: StrictInt | None = None
    budget: StrictInt = Field(default=5, ge=1, le=30)

    @model_validator(mode="after")
    def scope(self):
        if self.watch and self.document_id is not None:
            raise ValueError("持续构建仅支持整个项目")
        return self


class ReviewRequest(StrictModel):
    review: Literal["confirmed", "dismissed", "pending"]


Kind = Literal["method", "dataset", "metric", "problem", "concept"]


class Relation(StrictModel):
    subject: str = Field(min_length=1, max_length=80)
    subject_kind: Kind
    predicate: Literal["使用数据集", "采用指标", "解决问题", "基于方法", "对比方法", "涉及概念"]
    object_name: str = Field(min_length=1, max_length=80)
    object_kind: Kind
    quote: str = Field(min_length=4, max_length=240)


class Extraction(StrictModel):
    relations: list[Relation] = Field(max_length=6)
