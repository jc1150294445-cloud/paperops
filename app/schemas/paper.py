from pydantic import BaseModel, Field


class PaperCreate(BaseModel):
    code: str = Field(min_length=1, max_length=50)
    title: str = Field(min_length=1, max_length=200)
    target_tier: str = Field("二区", max_length=30)
    status: str = Field("草稿修改中", max_length=30)
    current_version: str = Field("v1", max_length=30)
    notes: str = ""


class PaperUpdate(BaseModel):
    code: str | None = Field(None, min_length=1, max_length=50)
    title: str | None = Field(None, min_length=1, max_length=200)
    target_tier: str | None = Field(None, max_length=30)
    status: str | None = Field(None, max_length=30)
    current_version: str | None = Field(None, max_length=30)
    notes: str | None = None
