from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, model_validator


NonBlankText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, pattern=r"^[^\x00]+$")]


class DocumentCreate(BaseModel):
    paper_id: int
    title: NonBlankText = Field(max_length=200)
    doc_type: NonBlankText = Field(default="draft", max_length=30)
    content: NonBlankText


class DocumentSearch(BaseModel):
    query: NonBlankText
    paper_id: int | None = None
    top_k: int = Field(default=5, ge=1, le=10)


class SearchRequest(DocumentSearch):
    verify_evidence: bool = False
    strategy: Literal["auto", "keyword", "vector", "hybrid", "rerank"] = "auto"


class SectionFilters(BaseModel):
    section_title: NonBlankText | None = Field(default=None, max_length=200)
    start_chunk: int | None = Field(default=None, ge=1)
    end_chunk: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def check_range(self):
        if self.start_chunk and self.end_chunk and self.start_chunk > self.end_chunk:
            raise ValueError("起始片段不能大于结束片段")
        return self


DOI = Annotated[str, Field(max_length=400, pattern=r"^10\.[0-9]{4,9}/[^\s\x00-\x1f]+$")]


class ImportBatch(BaseModel, extra="forbid"):
    paper_id: int = Field(strict=True)
    dois: list[DOI] = Field(min_length=1, max_length=10)
    approved: bool = Field(strict=True)


class LiteratureImport(BaseModel, extra="forbid"):
    paper_id: int = Field(strict=True)
    doi: DOI
    approved: Annotated[bool, Field(strict=True)]


class ReferenceComparison(BaseModel, extra="forbid"):
    paper_id: Annotated[int, Field(strict=True)]
    document_ids: list[Annotated[int, Field(strict=True)]] = Field(min_length=2, max_length=5)

    @model_validator(mode="after")
    def distinct_ids(self):
        if len(set(self.document_ids)) != len(self.document_ids):
            raise ValueError("请选择不同的参考文献")
        return self
