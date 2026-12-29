from datetime import date
from typing import Literal

from pydantic import BaseModel, Field


class TaskCreate(BaseModel):
    title: str = Field(min_length=1, max_length=50)
    content: str = ""
    priority: int = Field(2, ge=1, le=3)
    paper_id: int | None = None
    experiment_id: int | None = None
    task_type: str = Field("revision", max_length=30)
    due_date: date | None = None
    source_ref: str = ""


class TaskUpdate(BaseModel):
    title: str | None = Field(None, min_length=1, max_length=50)
    content: str | None = None
    priority: int | None = Field(None, ge=1, le=3)
    status: Literal["todo", "done"] | None = None
    paper_id: int | None = None
    experiment_id: int | None = None
    task_type: str | None = Field(None, max_length=30)
    due_date: date | None = None
    source_ref: str | None = None
