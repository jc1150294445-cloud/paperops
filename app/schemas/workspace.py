from typing import Literal

from pydantic import BaseModel, Field, StrictBool, StrictInt

from app.schemas.document import NonBlankText


class Memory(BaseModel, extra="forbid"):
    category: Literal["goal", "decision", "preference"] = "goal"
    content: NonBlankText = Field(max_length=400)
    enabled: StrictBool = False


class CSVImport(BaseModel, extra="forbid"):
    paper_id: StrictInt
    text: NonBlankText = Field(max_length=1_048_576)
    confirm: StrictBool = False
