from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field

from fuckclassroom.course_selection.helpers import _is_sensitive_key

from ...course_selection.models import CourseSelectionApiError
from ...web.responses import task_started_response
from .client import LabSubmissionUncertain
from .services import lab_session_status, lab_status


def _public_result(value):
    if isinstance(value, dict):
        return {
            key: _public_result(item)
            for key, item in value.items()
            if not _is_sensitive_key(key)
            and key.lower() not in {"account_id", "accountid", "stuid"}
            and not key.lower().endswith("url")
        }
    if isinstance(value, list):
        return [_public_result(item) for item in value]
    return value


class LabDesktopResponse(JSONResponse):
    def render(self, content):
        return super().render(_public_result(content))


class LabDesktopRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request):
            try:
                return await handler(request)
            except RequestValidationError as exc:
                raise HTTPException(422, "实验课请求参数无效") from exc
            except HTTPException as exc:
                if isinstance(exc.__cause__, LabSubmissionUncertain):
                    raise HTTPException(409, "提交未确认，请先刷新已选状态，再决定是否重试。") from exc
                if isinstance(exc.__cause__, CourseSelectionApiError):
                    raise HTTPException(400, "实验教学请求失败，请检查会话或刷新后重试") from exc
                raise

        return handle


class LabTarget(BaseModel):
    task_id: str = Field(min_length=1, max_length=100)
    group_id: str = Field(default="", max_length=100)
    subject_id: str = Field(default="", max_length=100)


class SelectionRequest(LabTarget):
    item_ids: str = Field(default="", max_length=4000)


class WaitlistRequest(SelectionRequest):
    label: str = Field(default="", max_length=250)
    interval: int = Field(default=30, ge=15, le=3600)


def build_router(context):
    router = APIRouter()
    desktop = APIRouter(
        prefix="/api/v1/plugins/lab_selection",
        route_class=LabDesktopRoute,
        default_response_class=LabDesktopResponse,
    )
    services = context.services
    lab = services.get("lab_selection")
    waitlist = services.get("lab_waitlist")

    def same_origin(request):
        origin = request.headers.get("origin")
        if origin and origin != str(request.base_url).rstrip("/"):
            raise HTTPException(status_code=403, detail="请从本机实验课页面提交")

    @router.get("/lab-selection")
    def index(request: Request):
        return services.get("templates").TemplateResponse(
            request, "lab_selection/index.html", {"session": lab_session_status(lab)},
        )

    def start_login():
        return services.get("task_manager").start("登录本科教务", lab.login)

    @router.post("/lab-selection/login")
    def login(request: Request):
        return task_started_response(request, start_login(), "/lab-selection")

    @desktop.get("/status", response_class=JSONResponse)
    def status():
        return lab_status(lab, waitlist)

    @desktop.post("/auth/login", response_class=JSONResponse)
    def desktop_login():
        task = start_login()
        return {"ok": True, "task": {
            "id": task.id, "title": task.title, "status": task.status, "progress": task.progress,
            "created_at": task.created_at, "updated_at": task.updated_at,
        }}

    def invoke(operation, *args, **kwargs):
        try:
            return operation(*args, **kwargs)
        except (CourseSelectionApiError, FileNotFoundError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/api/lab-selection/courses")
    @desktop.get("/courses")
    def courses(semester: str = Query(default="", max_length=100), page: int = Query(default=1, ge=1, le=10000)):
        return invoke(lab.courses, semester, page)

    @router.get("/api/lab-selection/subjects")
    @desktop.get("/subjects")
    def subjects(task_id: str = Query(min_length=1, max_length=100)):
        return invoke(lab.subjects, task_id)

    @router.get("/api/lab-selection/slots")
    @desktop.get("/slots")
    def slots(task_id: str = Query(min_length=1, max_length=100), subject_id: str = Query(min_length=1, max_length=100)):
        return invoke(lab.slots, task_id, subject_id)

    @desktop.post("/select")
    def select(body: SelectionRequest):
        return invoke(lab.select, **body.model_dump())

    @router.post("/api/lab-selection/select", name="select")
    def legacy_select(request: Request, body: SelectionRequest):
        same_origin(request)
        return select(body)

    @desktop.post("/drop")
    def drop(body: LabTarget):
        return invoke(lab.drop, **body.model_dump())

    @router.get("/api/lab-selection/waitlist")
    def list_waitlist():
        return waitlist.list_jobs()

    @desktop.get("/waitlist")
    def desktop_waitlist():
        jobs = list_waitlist()
        for job in jobs:
            if job["status"] == "paused":
                job["message"] = "请先核对已选状态"
            elif job["status"] == "waiting_session":
                job["message"] = "等待登录或网络恢复"
        return jobs

    @desktop.post("/waitlist")
    def add_waitlist(body: WaitlistRequest):
        return invoke(waitlist.add, **body.model_dump())

    @router.post("/api/lab-selection/waitlist", name="add_waitlist")
    def legacy_add_waitlist(request: Request, body: WaitlistRequest):
        same_origin(request)
        return add_waitlist(body)

    def cancel_waitlist(job_id: str):
        invoke(waitlist.cancel, job_id)
        return {"message": "已取消后续尝试，已发出的请求仍会核验结果"}

    @router.post("/api/lab-selection/waitlist/{job_id}/cancel", name="cancel_waitlist")
    def legacy_cancel_waitlist(request: Request, job_id: str):
        same_origin(request)
        return cancel_waitlist(job_id)

    @desktop.delete("/waitlist/{entry_id}")
    def delete_waitlist(entry_id: str):
        return cancel_waitlist(entry_id)

    router.include_router(desktop)
    return router
