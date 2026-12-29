from fastapi import APIRouter, HTTPException, Query

from app.schemas.task import TaskCreate, TaskUpdate
from app.services import access
from app.services import ExperimentNotFoundError, PaperNotFoundError, task_service


router = APIRouter(prefix="/tasks", tags=["tasks"])


@router.post("", status_code=201)
def create_task(task: TaskCreate):
    access.require(task.paper_id, "editor")
    try:
        # 交给任务服务创建记录和论文关联。
        return task_service.create_task(task)
    except PaperNotFoundError as error:
        raise HTTPException(status_code=404, detail="找不到该论文") from error
    except ExperimentNotFoundError as error:
        raise HTTPException(status_code=404, detail="找不到该实验") from error


@router.get("")
def list_tasks(
    status: str | None = None,
    priority: int | None = None,
    paper_id: int | None = None,
    task_type: str | None = None,
    experiment_id: int | None = None,
):
    # 将可选筛选条件传给任务服务，汇总匹配数量。
    items = task_service.list_tasks(status, priority, paper_id, task_type, experiment_id)
    return {"total": len(items), "items": items}


@router.get("/{task_id}")
def get_task(task_id: int):
    access.resource("task", task_id)
    # 通过任务服务读取一条任务。
    task = task_service.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="找不到该任务")
    return task


@router.patch("/{task_id}")
def update_task(
    task_id: int, task: TaskUpdate, expected_version: int | None = Query(None, ge=1, le=2**31 - 1),
):
    access.resource("task", task_id, "editor")
    try:
        # 将校验后的补丁交给任务服务。
        result = task_service.update_task(task_id, task, expected_version=expected_version)
    except task_service.TaskConflictError:
        raise HTTPException(status_code=409, detail="任务已被更新，请先复制你的修改，再刷新并重新编辑。") from None
    except PaperNotFoundError as error:
        raise HTTPException(status_code=404, detail="找不到该论文") from error
    except ExperimentNotFoundError as error:
        raise HTTPException(status_code=404, detail="找不到该实验") from error
    if result is None:
        raise HTTPException(status_code=404, detail="找不到该任务")
    return result


@router.delete("/{task_id}")
def delete_task(task_id: int):
    access.resource("task", task_id, "owner")
    # 删除指定任务，将缺失结果映射到 404。
    deleted_id = task_service.delete_task(task_id)
    if deleted_id is None:
        raise HTTPException(status_code=404, detail="找不到该任务")
    return {"message": "删除成功", "deleted_id": deleted_id}
