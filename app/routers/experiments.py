from fastapi import APIRouter, HTTPException

from app.schemas.experiment import ExperimentCreate, ExperimentWithTasksCreate
from app.services import access
from app.services import PaperNotFoundError, experiment_service


router = APIRouter(prefix="/experiments", tags=["experiments"])


@router.post("", status_code=201)
def create_experiment(experiment: ExperimentCreate):
    access.require(experiment.paper_id, "editor")
    try:
        # 交给实验服务保存运行记录。
        return experiment_service.create_experiment(experiment)
    except PaperNotFoundError as error:
        raise HTTPException(status_code=404, detail="找不到该论文") from error

@router.post("/with-tasks", status_code=201)
def create_experiment_with_tasks(payload: ExperimentWithTasksCreate):
    access.require(payload.experiment.paper_id, "editor")
    try:
        return experiment_service.create_experiment_with_tasks(payload)
    except PaperNotFoundError as error:
        raise HTTPException(status_code=404, detail="找不到该论文") from error

@router.get("")
def list_experiments(paper_id: int | None = None, run_code: str | None = None):
    # 通过实验服务按论文和运行编号筛选记录。
    items = experiment_service.list_experiments(paper_id, run_code)
    return {"total": len(items), "items": items}


@router.get("/{exp_id}")
def get_experiment(exp_id: int):
    access.resource("experiment", exp_id)
    # 通过实验服务读取指定记录。
    experiment = experiment_service.get_experiment(exp_id)
    if experiment is None:
        raise HTTPException(status_code=404, detail="找不到该实验")
    return experiment


@router.delete("/{exp_id}")
def delete_experiment(exp_id: int):
    access.resource("experiment", exp_id, "owner")
    # 删除指定实验，将缺失结果映射到 404。
    deleted_id = experiment_service.delete_experiment(exp_id)
    if deleted_id is None:
        raise HTTPException(status_code=404, detail="找不到该实验")
    return {"message": "删除成功", "deleted_id": deleted_id}
