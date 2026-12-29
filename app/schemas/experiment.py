from pydantic import BaseModel, Field, JsonValue, model_validator
from app.schemas.task import TaskCreate


class ExperimentCreate(BaseModel):
    paper_id: int
    run_code: str = Field(min_length=1, max_length=50)
    setup_summary: str = Field(min_length=1)
    metrics: dict[str, JsonValue] = Field(default_factory=dict)
    conclusion: str = ""


class ExperimentWithTasksCreate(BaseModel):
    experiment: ExperimentCreate
    tasks: list[TaskCreate] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_task_links(self):
        for task in self.tasks:
            if task.experiment_id is not None:
                raise ValueError("任务不能指定已有实验")
            if task.paper_id is not None and task.paper_id != self.experiment.paper_id:
                raise ValueError("任务论文必须与实验一致")
        return self