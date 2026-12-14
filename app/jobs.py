"""极简后台任务：管理页的耗时操作异步执行，带进度上报。"""

import threading
import time
import uuid
from collections.abc import Callable
from typing import TypedDict, cast


class Job(TypedDict):
    id: str
    name: str
    state: str          # running / done / error
    started: int
    ended: int
    message: str
    error: str
    progress: int       # 0-100
    stage: str


Progress = Callable[[int, str], None]

_lock = threading.Lock()
_jobs: dict[str, Job] = {}
_latest: dict[str, str] = {}       # name -> job id


def _copy(job: Job) -> Job:
    return cast("Job", cast(object, dict(job)))


def _report(job_id: str, percent: int, stage: str) -> None:
    with _lock:
        job = _jobs.get(job_id)
        if job is None or job["state"] != "running":
            return
        job["progress"] = max(0, min(int(percent), 100))
        if stage:
            job["stage"] = stage


def _run(job_id: str, fn: Callable[[Progress], str]) -> None:
    def report(percent: int, stage: str) -> None:
        _report(job_id, percent, stage)

    try:
        message = fn(report)
        state = "done"
        error = ""
    except Exception as e:                      # 任务失败不影响进程
        message = ""
        state = "error"
        error = "%s: %s" % (type(e).__name__, e)
    with _lock:
        job = _jobs.get(job_id)
        if job is None:
            return
        job["state"] = state
        job["ended"] = int(time.time())
        job["message"] = message
        job["error"] = error
        if state == "done":
            job["progress"] = 100
            job["stage"] = "完成"
        else:
            job["stage"] = "失败"


def start(name: str, fn: Callable[[Progress], str]) -> Job:
    """启动任务；同名任务仍在运行则直接返回它。"""
    with _lock:
        job_id = _latest.get(name)
        if job_id and job_id in _jobs and _jobs[job_id]["state"] == "running":
            return _copy(_jobs[job_id])
        job_id = uuid.uuid4().hex[:8]
        job: Job = {"id": job_id, "name": name, "state": "running",
                    "started": int(time.time()), "ended": 0, "message": "",
                    "error": "", "progress": 0, "stage": "准备中"}
        _jobs[job_id] = job
        _latest[name] = job_id
    threading.Thread(target=_run, args=(job_id, fn), daemon=True,
                     name="job-" + name).start()
    return _copy(job)


def get(name: str) -> Job | None:
    with _lock:
        job_id = _latest.get(name)
        return _copy(_jobs[job_id]) if job_id and job_id in _jobs else None


def listing() -> list[Job]:
    with _lock:
        items = sorted(_jobs.values(), key=lambda j: -j["started"])[:10]
        return [_copy(j) for j in items]
