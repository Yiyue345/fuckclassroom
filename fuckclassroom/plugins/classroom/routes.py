from __future__ import annotations

from urllib.parse import parse_qs, quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response

from ...classroom import ClassroomClientError
from .queries import (
    ClassroomQueries,
    _reconcile_live_status,
    live_info_payload,
    live_media,
    live_playlist,
    live_ppt_payload,
)


def register_routes(
    router: APIRouter,
    *,
    config,
    templates,
    classroom_client,
    semester_sync,
    auth_service,
    download_library,
    task_manager,
    task_started_response,
) -> None:
    app_config = config

    queries = ClassroomQueries(classroom_client, semester_sync, auth_service, download_library, task_manager)

    @router.get("/classroom", response_class=HTMLResponse)
    def classroom_home(request: Request) -> HTMLResponse:
        return templates.TemplateResponse(
            request, "classroom/login.html",
            queries.overview(term_id=app_config.default_term_id or None),
        )

    @router.post("/auth/start")
    def start_login(request: Request) -> Response:
        task = queries.start_auth_task("login")
        return task_started_response(request, task, "/accounts#classroom-session")

    @router.post("/auth/verify")
    def verify_login(request: Request) -> Response:
        task = queries.start_auth_task("verify")
        return task_started_response(request, task, "/accounts#classroom-session")

    @router.post("/auth/logout")
    def logout() -> RedirectResponse:
        auth_service.clear_session()
        return RedirectResponse("/accounts#classroom-session", status_code=303)

    @router.get("/courses", response_class=HTMLResponse)
    def courses(request: Request, term_id: str | None = None) -> HTMLResponse:
        error = None
        term_error = None
        courses = []
        terms = []
        selected_term_id = term_id if term_id is not None else ""
        selected_term = None
        try:
            snapshot = queries.terms(refresh=True)
            terms = list(snapshot.terms)
            if term_id is None:
                selected_term_id = snapshot.current_term_id or app_config.default_term_id
            selected_term = next((item for item in terms if item.id == selected_term_id), None)
            if snapshot.error:
                term_error = f"学期同步失败，已使用缓存：{snapshot.error}"
        except ClassroomClientError as exc:
            term_error = f"学期列表加载失败：{exc}"

        try:
            courses = queries.courses(term=selected_term, refresh=True)
        except ClassroomClientError as exc:
            error = str(exc)

        return templates.TemplateResponse(
            request,
            "classroom/courses.html",
            {
                "session": auth_service.get_session_status(),
                "courses": courses,
                "terms": terms,
                "selected_term_id": selected_term_id,
                "term_error": term_error,
                "error": error,
            },
        )

    @router.get("/courses/{course_id}", response_class=HTMLResponse)
    def course_detail(request: Request, course_id: str) -> HTMLResponse:
        error = None
        detail = None
        try:
            detail = queries.course_detail(course_id, refresh=True, reconcile=True)
        except ClassroomClientError as exc:
            error = str(exc)
        return templates.TemplateResponse(
            request,
            "classroom/course_detail.html",
            {
                "session": auth_service.get_session_status(),
                "detail": detail,
                "course_id": course_id,
                "refreshed": request.query_params.get("refreshed") == "1",
                "refresh_error": request.query_params.get("refresh_error"),
                "error": error,
            },
        )

    @router.post("/courses/{course_id}/refresh")
    def refresh_course_detail(course_id: str) -> RedirectResponse:
        return RedirectResponse(f"/courses/{course_id}?refreshed=1", status_code=303)

    @router.get("/courses/{course_id}/lessons/{lesson_id}/download/{export_kind}")
    def download_lesson_export(course_id: str, lesson_id: str, export_kind: str) -> Response:
        try:
            exported = classroom_client.download_lesson_export(course_id, lesson_id, export_kind)
        except ClassroomClientError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        quoted_name = quote(exported.filename)
        return Response(
            content=exported.content,
            media_type=exported.content_type,
            headers={
                "Content-Disposition": f"attachment; filename*=UTF-8''{quoted_name}",
                "Cache-Control": "no-store",
            },
        )

    @router.get("/downloads", response_class=HTMLResponse)
    def downloads(request: Request) -> HTMLResponse:
        return templates.TemplateResponse(
            request,
            "classroom/downloads.html",
            {
                "session": auth_service.get_session_status(),
                "files": download_library.list_files(),
                "deleted": request.query_params.get("deleted") == "1",
                "delete_error": request.query_params.get("delete_error"),
            },
        )

    @router.get("/downloads/file/{relative_path:path}")
    def download_local_file(relative_path: str) -> FileResponse:
        try:
            path = download_library.resolve(relative_path)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail="文件不存在") from exc
        return FileResponse(path, filename=path.name)

    @router.post("/downloads/local/{action}")
    async def local_download_action(action: str, request: Request) -> JSONResponse:
        if action not in {"open", "reveal"}:
            return JSONResponse({"detail": "不支持的文件操作"}, status_code=400)
        body = (await request.body()).decode("utf-8", errors="replace")
        parsed = parse_qs(body, keep_blank_values=True)
        relative_path = (parsed.get("relative_path") or [""])[-1]
        action_label = "打开文件" if action == "open" else "在文件夹中显示"
        try:
            path = (
                download_library.open_file(relative_path)
                if action == "open"
                else download_library.reveal_file(relative_path)
            )
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        except FileNotFoundError:
            return JSONResponse({"detail": "文件不存在"}, status_code=404)
        except OSError as exc:
            return JSONResponse({"detail": f"{action_label}失败：{exc}"}, status_code=409)
        message = (
            f"已使用系统默认应用打开 {path.name}"
            if action == "open"
            else f"已在文件夹中定位 {path.name}"
        )
        return JSONResponse({"action": action, "message": message})

    @router.post("/downloads/delete")
    async def delete_download(request: Request) -> RedirectResponse:
        body = (await request.body()).decode("utf-8", errors="replace")
        parsed = parse_qs(body, keep_blank_values=True)
        relative_path = (parsed.get("relative_path") or [""])[-1]
        try:
            download_library.delete(relative_path)
        except (FileNotFoundError, ValueError, OSError) as exc:
            return RedirectResponse(f"/downloads?delete_error={quote(str(exc))}", status_code=303)
        return RedirectResponse("/downloads?deleted=1", status_code=303)

    @router.post("/downloads/delete-many")
    async def delete_downloads(request: Request) -> JSONResponse:
        body = (await request.body()).decode("utf-8", errors="replace")
        parsed = parse_qs(body, keep_blank_values=True)
        relative_paths = [value for value in parsed.get("relative_path", []) if value]
        if not relative_paths:
            return JSONResponse({"detail": "请先选择要删除的文件"}, status_code=400)
        if len(relative_paths) > 500:
            return JSONResponse({"detail": "单次最多删除 500 个文件"}, status_code=400)
        try:
            deleted_count = download_library.delete_many(relative_paths)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        except FileNotFoundError:
            return JSONResponse({"detail": "部分文件已不存在，请刷新后重试"}, status_code=404)
        except OSError as exc:
            return JSONResponse({"detail": f"批量删除失败：{exc}"}, status_code=409)
        return JSONResponse(
            {
                "deleted": deleted_count,
                "message": f"已删除 {deleted_count} 个文件",
            }
        )

    @router.get("/api/courses")
    def api_courses(term_id: str | None = None) -> dict[str, object]:
        courses = queries.courses(term_id=term_id or None)
        return {"courses": [course.__dict__ for course in courses]}

    @router.get("/api/courses/{course_id}/lessons/{lesson_id}/live")
    def api_live_lesson(course_id: str, lesson_id: str) -> dict[str, object]:
        try:
            info = classroom_client.get_live_lesson_info(course_id, lesson_id)
        except ClassroomClientError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return live_info_payload(info, course_id, lesson_id, "/api")

    @router.get("/api/courses/{course_id}/lessons/{lesson_id}/live/playlist")
    def api_live_playlist(course_id: str, lesson_id: str, quality: str = "original") -> Response:
        try:
            playlist = live_playlist(classroom_client, course_id, lesson_id, quality, "/api")
        except ClassroomClientError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return Response(
            content=playlist,
            media_type="application/vnd.apple.mpegurl",
            headers={"Cache-Control": "no-store"},
        )

    @router.get("/api/courses/{course_id}/lessons/{lesson_id}/ppt/slides")
    @router.get("/api/courses/{course_id}/lessons/{lesson_id}/live/ppt")
    def api_live_ppt(course_id: str, lesson_id: str, after_id: int = 0) -> dict[str, object]:
        try:
            return live_ppt_payload(classroom_client, course_id, lesson_id, after_id, "/api")
        except ClassroomClientError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/api/live/media")
    def api_live_media(url: str) -> Response:
        try:
            content, content_type = live_media(classroom_client, url, "/api")
        except ClassroomClientError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return Response(
            content=content,
            media_type=content_type.split(";", 1)[0],
            headers={"Cache-Control": "no-store"},
        )

    @router.get("/api/live/ppt-image")
    def api_live_ppt_image(url: str) -> Response:
        try:
            content, content_type = classroom_client.download_live_ppt_image(url)
        except ClassroomClientError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return Response(
            content=content,
            media_type=content_type.split(";", 1)[0],
            headers={"Cache-Control": "private, max-age=10"},
        )

    @router.get("/api/courses/{course_id}")
    def api_course_detail(course_id: str) -> dict[str, object]:
        detail = queries.course_detail(course_id, reconcile=True)
        return {
            "course": detail.course.__dict__,
            "lessons": [
                {
                    **lesson.__dict__,
                    "resources": [resource.__dict__ for resource in lesson.resources],
                }
                for lesson in detail.lessons
            ],
        }


def build_router(context) -> APIRouter:
    from ...web.responses import task_started_response
    from .desktop import build_desktop_router

    services = context.services
    router = APIRouter()
    register_routes(
        router,
        config=context.config,
        templates=services.get("templates"),
        classroom_client=services.get("classroom_client"),
        semester_sync=services.get("semester_sync"),
        auth_service=services.get("auth_service"),
        download_library=services.get("download_library"),
        task_manager=services.get("task_manager"),
        task_started_response=task_started_response,
    )
    router.include_router(build_desktop_router(context))
    return router


__all__ = ["build_router", "register_routes"]
