"""Inventory the checked-out legacy Web surface without loading plugins or services."""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
REQUIRED_PLUGINS = (
    "core_ui", "classroom", "processing", "transcription", "ocr", "ai_summary",
    "attendance", "course_selection", "lab_selection",
)
HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head", "options", "trace"}
UI_ENTRY = re.compile(r"ui/(?:[A-Za-z0-9_-][A-Za-z0-9_.-]*/)*[A-Za-z0-9_-][A-Za-z0-9_.-]*")
ROUTE_LABELS = {
    "desktop_api_v1": "桌面 JSON API v1",
    "desktop_media_v1": "桌面媒体或文件 API v1",
    "legacy_html": "旧 HTML / Jinja",
    "legacy_form": "旧表单",
    "legacy_web_api": "旧 Web API",
    "legacy_web": "旧 Web 路由",
    "other": "基础设施",
}
UI_LABELS = {
    "host_vue_source": "宿主 Vue 页面源码",
    "bundled_page": "已附带页面入口",
    "page_bundle_missing": "已声明页面，缺少有效入口文件",
    "declarative_v1": "已声明 v1 导航、设置或微插槽",
    "missing_v1": "缺少 v1 UI",
    "invalid_manifest": "plugin.json 无法解析",
}


def classify_route(
    path: str, *, uses_html: bool = False, uses_form: bool = False, serves_media: bool = False,
) -> str:
    if uses_form:
        return "legacy_form"
    if uses_html:
        return "legacy_html"
    if path == "/api/v1" or path.startswith("/api/v1/"):
        return "desktop_media_v1" if serves_media else "desktop_api_v1"
    if path.startswith("/api/"):
        return "legacy_web_api"
    return "other" if path == "/health" else "legacy_web"


@dataclass(frozen=True)
class _Route:
    method: str
    path: str
    source: str
    line: int
    uses_html: bool = False
    uses_form: bool = False
    serves_media: bool = False

    def record(self) -> dict:
        return {
            **asdict(self),
            "kind": classify_route(
                self.path, uses_html=self.uses_html, uses_form=self.uses_form, serves_media=self.serves_media,
            ),
        }


@dataclass
class _Router:
    prefix: str
    routes: list[_Route] = field(default_factory=list)


@dataclass(frozen=True)
class _Function:
    node: ast.FunctionDef | ast.AsyncFunctionDef
    source: Path


@dataclass(frozen=True)
class _Import:
    source: Path
    name: str


def _name(node: ast.AST | None) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _keyword(call: ast.Call, name: str) -> ast.expr | None:
    return next((argument.value for argument in call.keywords if argument.arg == name), None)


class _RouteScanner:
    """Follow router factories, literal prefixes, and helpers that receive a router."""

    def __init__(self, root: Path):
        self.root = root
        self.modules: dict[Path, dict] = {}

    def _module(self, source: Path) -> dict:
        if source not in self.modules:
            scope: dict = {}
            self.modules[source] = scope
            if source.is_file():
                tree = ast.parse(source.read_bytes(), filename=str(source))
                self._statements(tree.body, scope, source, module=True)
        return self.modules[source]

    def _value(self, node: ast.AST | None, scope: dict):
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            value = scope.get(node.id)
            if isinstance(value, _Import):
                return self._module(value.source).get(value.name)
            return value
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left = self._value(node.left, scope)
            right = self._value(node.right, scope)
            if isinstance(left, str) and isinstance(right, str):
                return left + right
        if isinstance(node, ast.JoinedStr):
            parts = [self._value(part, scope) for part in node.values]
            if all(isinstance(part, str) for part in parts):
                return "".join(parts)
        if isinstance(node, ast.FormattedValue) and node.conversion == -1 and node.format_spec is None:
            return self._value(node.value, scope)
        if isinstance(node, (ast.List, ast.Tuple)):
            return tuple(self._value(item, scope) for item in node.elts)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            value = self._value(node.operand, scope)
            if value is not None:
                return not value
        if isinstance(node, ast.Call):
            target = self._value(node.func, scope)
            if _name(node.func) == "PluginSpec":
                return self._value(_keyword(node, "route_factory"), scope)
            if _name(node.func) in {"APIRouter", "FastAPI"} or target in ("APIRouter", "FastAPI"):
                prefix_node = _keyword(node, "prefix")
                prefix = self._value(prefix_node, scope) if prefix_node is not None else ""
                if isinstance(prefix, str):
                    return _Router(prefix)
            if isinstance(target, _Function):
                args = [self._value(argument, scope) for argument in node.args]
                kwargs = {arg.arg: self._value(arg.value, scope) for arg in node.keywords if arg.arg}
                result, _ = self._run(target, args, kwargs)
                return result
        return None

    def _run(self, function: _Function, args: list, kwargs: dict):
        scope = self._module(function.source).copy()
        signature = function.node.args
        positional = [*signature.posonlyargs, *signature.args]
        defaults = [None] * (len(positional) - len(signature.defaults)) + signature.defaults
        parameters = [*positional, *signature.kwonlyargs]
        defaults += signature.kw_defaults
        values = {parameter.arg: self._value(default, scope) for parameter, default in zip(parameters, defaults)}
        values.update((parameter.arg, value) for parameter, value in zip(positional, args))
        scope.update(values | kwargs)
        returned = self._statements(function.node.body, scope, function.source)
        return returned, scope

    def _imports(self, node: ast.ImportFrom, scope: dict, source: Path) -> None:
        if node.module == "fastapi" and not node.level:
            for alias in node.names:
                scope[alias.asname or alias.name] = alias.name
        if node.level and node.module:
            module_path = source.parents[node.level - 1].joinpath(*node.module.split(".")).with_suffix(".py")
        elif node.module and node.module.startswith("fuckclassroom."):
            module_path = self.root.joinpath(*node.module.split(".")).with_suffix(".py")
        else:
            return
        for alias in node.names:
            scope[alias.asname or alias.name] = _Import(module_path, alias.name)

    def _add_route(
        self, router: _Router, registration: ast.Call, handler: ast.AST | None, scope: dict, source: Path,
    ) -> None:
        operation = _name(registration.func)
        path_node = registration.args[0] if registration.args else _keyword(registration, "path")
        path = self._value(path_node, scope)
        if not isinstance(path, str):
            return
        if operation in HTTP_METHODS:
            methods = (operation,)
        else:
            methods_node = _keyword(registration, "methods")
            methods = self._value(methods_node, scope) if methods_node is not None else ("GET",)
        if not isinstance(methods, tuple):
            return
        calls = [node for node in ast.walk(handler) if isinstance(node, ast.Call)] if handler else []
        signals = {_name(call.func) for call in calls}
        signals.add(_name(_keyword(registration, "response_class")))
        if isinstance(handler, (ast.FunctionDef, ast.AsyncFunctionDef)):
            signals.add(_name(handler.returns))
        serves_media = bool(signals & {"FileResponse", "StreamingResponse"}) or any(
            _name(call.func) == "Response" and (media := _keyword(call, "media_type")) is not None
            and self._value(media, scope) != "application/json" for call in calls
        )
        path = router.prefix + path
        for method in methods:
            if isinstance(method, str):
                uses_form = bool(signals & {"form", "Form", "parse_qs"}) or (
                    method.lower() == "post" and not path.startswith("/api/")
                    and bool(signals & {"task_started_response", "RedirectResponse"})
                )
                router.routes.append(_Route(
                    method.upper(), path, source.relative_to(self.root).as_posix(),
                    registration.lineno, bool(signals & {"HTMLResponse", "TemplateResponse"}),
                    uses_form, serves_media,
                ))

    def _register_call(self, call: ast.Call, scope: dict, source: Path) -> None:
        if isinstance(call.func, ast.Attribute):
            router = self._value(call.func.value, scope)
            if isinstance(router, _Router) and call.func.attr == "include_router":
                child_node = call.args[0] if call.args else _keyword(call, "router")
                child = self._value(child_node, scope)
                prefix_node = _keyword(call, "prefix")
                prefix = self._value(prefix_node, scope) if prefix_node is not None else ""
                if isinstance(child, _Router) and isinstance(prefix, str):
                    router.routes.extend(replace(route, path=router.prefix + prefix + route.path) for route in child.routes)
            elif isinstance(router, _Router) and call.func.attr == "add_api_route":
                endpoint = call.args[1] if len(call.args) > 1 else _keyword(call, "endpoint")
                function = self._value(endpoint, scope)
                self._add_route(router, call, function.node if isinstance(function, _Function) else None, scope, source)
        elif any(isinstance(scope.get(_name(arg)), _Router) for arg in (*call.args, *(kw.value for kw in call.keywords))):
            self._value(call, scope)

    def _statements(self, statements: list[ast.stmt], scope: dict, source: Path, *, module: bool = False):
        for statement in statements:
            if isinstance(statement, ast.ImportFrom):
                self._imports(statement, scope, source)
            elif isinstance(statement, (ast.Assign, ast.AnnAssign)):
                targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
                # Module-level assignments only supply constants and router declarations.
                value = self._value(statement.value, scope)
                for target in targets:
                    if isinstance(target, ast.Name):
                        scope[target.id] = value
            elif isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
                scope[statement.name] = _Function(statement, source)
                for decorator in statement.decorator_list:
                    if isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute):
                        router = self._value(decorator.func.value, scope)
                        if isinstance(router, _Router) and decorator.func.attr in HTTP_METHODS | {"api_route"}:
                            self._add_route(router, decorator, statement, scope, source)
            elif isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Call):
                self._register_call(statement.value, scope, source)
            elif isinstance(statement, ast.If) and not module:
                condition = self._value(statement.test, scope)
                if condition is not None:
                    result = self._statements(statement.body if condition else statement.orelse, scope, source)
                    if result is not None:
                        return result
            elif isinstance(statement, ast.Return):
                return self._value(statement.value, scope)
        return None

    def routes(self, source: Path, factory: str, *, router_name: str | None = None) -> list[_Route]:
        function = self._module(source).get(factory)
        if isinstance(function, _Function):
            router, scope = self._run(function, [], {})
            if router_name:
                router = scope.get(router_name)
        else:
            router = self._module(source).get(router_name or "router")
        return router.routes if isinstance(router, _Router) else []

    def plugin_routes(self, directory: Path) -> list[_Route]:
        entry = self._module(directory / "plugin.py").get("build_plugin")
        if isinstance(entry, _Function):
            factory, _ = self._run(entry, [], {})
            if isinstance(factory, _Function):
                router, _ = self._run(factory, [], {})
                if isinstance(router, _Router):
                    return router.routes
            return []
        return self.routes(directory / "routes.py", "build_router")


def _files(root: Path, directory: Path, pattern: str) -> list[str]:
    return sorted(path.relative_to(root).as_posix() for path in directory.rglob(pattern) if path.is_file())


def _legacy_files(root: Path, directory: Path) -> dict:
    return {
        "templates": _files(root, directory / "templates", "*.html"),
        "static": _files(root, directory / "static", "*"),
    }


def _frontend(root: Path, directory: Path) -> dict:
    manifest_path = directory / "plugin.json"
    ui_entry = None
    has_ui_bundle = False
    status = "missing_v1"
    if manifest_path.is_file():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if not isinstance(manifest, dict):
                raise ValueError("plugin.json must contain an object")
        except (OSError, ValueError):
            status = "invalid_manifest"
        else:
            ui = manifest.get("ui")
            if isinstance(ui, dict) and type(ui.get("api_version")) is int and ui["api_version"] == 1:
                if "page" in ui:
                    page = ui["page"]
                    ui_entry = page.get("entry") if isinstance(page, dict) else None
                    if isinstance(ui_entry, str) and UI_ENTRY.fullmatch(ui_entry):
                        ui_root = directory.resolve() / "ui"
                        entry = (directory / ui_entry).resolve()
                        has_ui_bundle = ui_root.resolve() == ui_root and entry.is_relative_to(ui_root) and entry.is_file()
                    status = "bundled_page" if has_ui_bundle else "page_bundle_missing"
                elif any(ui.get(key) for key in ("nav_items", "settings_sections", "micro_slots")):
                    status = "declarative_v1"
    if directory.name == "core_ui" and (root / "apps/desktop/src/App.vue").is_file():
        status = "host_vue_source"
        has_ui_bundle = (root / "apps/desktop/dist/index.html").is_file()
    return {
        "has_plugin_manifest": manifest_path.is_file(),
        "has_ui_bundle": has_ui_bundle,
        "ui_status": status,
        "ui_entry": ui_entry,
    }


def audit_repository(root: Path = REPO_ROOT) -> dict:
    root = root.resolve()
    shared = _legacy_files(root, root)
    plugin_root = root / "fuckclassroom/plugins"
    plugins = {}
    scanner = _RouteScanner(root)
    markers = ("plugin.py", "plugin.json", "routes.py", "desktop.py", "templates", "static")
    for directory in sorted(plugin_root.glob("*")):
        if not directory.is_dir() or not any((directory / name).exists() for name in markers):
            continue
        plugin_id = directory.name
        routes = scanner.plugin_routes(directory)
        if plugin_id == "core_ui":
            routes = [*routes, *scanner.routes(
                root / "fuckclassroom/desktop_runtime.py", "create_desktop_runtime_app", router_name="app",
            )]
        registered = {}
        for route in routes:
            registered.setdefault((route.path, route.method), route.record())
        records = [registered[key] for key in sorted(registered)]
        prefix = f"/api/v1/plugins/{plugin_id}"
        desktop_api_count = sum(
            route["kind"] == "desktop_api_v1" and (
                plugin_id == "core_ui" or route["path"] == prefix or route["path"].startswith(prefix + "/")
            ) for route in records
        )
        plugins[plugin_id] = {
            "routes": records,
            "has_desktop_api": desktop_api_count > 0,
            "desktop_api_count": desktop_api_count,
            **_frontend(root, directory),
            **_legacy_files(root, directory),
        }

    missing = [plugin_id for plugin_id in REQUIRED_PLUGINS if not plugins.get(plugin_id, {}).get("has_desktop_api")]
    candidates = {kind: sorted(shared[kind] + [path for plugin in plugins.values() for path in plugin[kind]])
                  for kind in ("templates", "static")}
    return {
        "plugins": plugins,
        "shared": shared,
        "required_backend_plugins": list(REQUIRED_PLUGINS),
        "missing_backend_api": missing,
        "backend_api_ready": not missing,
        "phase4_deletion_candidates": candidates,
        "summary": {
            "required_plugins_ready": len(REQUIRED_PLUGINS) - len(missing),
            "desktop_api_routes": sum(plugin["desktop_api_count"] for plugin in plugins.values()),
            "desktop_media_routes": sum(route["kind"] == "desktop_media_v1"
                                         for plugin in plugins.values() for route in plugin["routes"]),
            "legacy_routes": sum(route["kind"].startswith("legacy_") for plugin in plugins.values() for route in plugin["routes"]),
            "legacy_templates": len(candidates["templates"]),
            "legacy_static": len(candidates["static"]),
            "ui_bundles": sum(plugin["has_ui_bundle"] for plugin in plugins.values()),
        },
    }


def coverage_summary(report: dict) -> str:
    summary = report["summary"]
    ready = summary["required_plugins_ready"]
    required = len(report["required_backend_plugins"])
    return (
        f"桌面后端 {ready}/{required} 个必需插件，{summary['desktop_api_routes']} 条 JSON API v1 路由，"
        f"{summary['desktop_media_routes']} 条媒体或文件路由。"
        f"旧 Web 路由 {summary['legacy_routes']} 条，模板 {summary['legacy_templates']} 个，"
        f"静态文件 {summary['legacy_static']} 个。前端构建产物 {summary['ui_bundles']} 个。"
    )


def render_markdown(report: dict) -> str:
    lines = ["# Phase 4 旧 Web 覆盖审计", "", coverage_summary(report), ""]
    missing = report["missing_backend_api"]
    if missing:
        lines.extend(["缺少桌面后端 API 的必需插件为 " + "、".join(f"`{name}`" for name in missing) + "。", ""])
    lines.extend([
        "## 插件覆盖", "",
        "| 插件 | 桌面后端 API | `plugin.json` | 前端构建产物 | 前端状态 | 旧模板 | 旧静态文件 |",
        "| --- | ---: | --- | --- | --- | ---: | ---: |",
    ])
    for name, plugin in report["plugins"].items():
        manifest = "有" if plugin["has_plugin_manifest"] else "无"
        bundle = "有" if plugin["has_ui_bundle"] else "无"
        lines.append(
            f"| `{name}` | {plugin['desktop_api_count']} | {manifest} | {bundle} | "
            f"{UI_LABELS[plugin['ui_status']]} | {len(plugin['templates'])} | {len(plugin['static'])} |"
        )
    lines.extend([
        "", "## 路由清单", "",
        "| 插件 | 方法与路径 | 类型 | 源码 |", "| --- | --- | --- | --- |",
    ])
    for name, plugin in report["plugins"].items():
        for route in plugin["routes"]:
            lines.append(f"| `{name}` | `{route['method']} {route['path']}` | {ROUTE_LABELS[route['kind']]} | "
                         f"`{route['source']}:{route['line']}` |")
    lines.extend([
        "", "## Phase 4 完成后的删除候选", "",
        "以下文件在对应 Vue 功能完成、调用方迁移并通过回归后可下线。清单包含共享文件和各插件文件。",
    ])
    for kind, label in (("templates", "Jinja 模板"), ("static", "旧静态文件")):
        lines.extend(["", f"### {label}", ""])
        paths = report["phase4_deletion_candidates"][kind]
        if paths:
            lines.extend(f"- `{path}`" for path in paths)
        else:
            lines.append("无。")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="审计仓库中的旧 Web 路由、文件和桌面插件覆盖。")
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="仓库根目录，默认使用脚本所在仓库")
    parser.add_argument("--json-out", type=Path, help="结构化 JSON 输出文件")
    parser.add_argument("--markdown-out", type=Path, help="中文 Markdown 输出文件")
    parser.add_argument("--require-backend-api-ready", action="store_true", help="要求九个必需插件均有桌面后端 API")
    args = parser.parse_args(argv)
    report = audit_repository(args.root)
    if args.json_out:
        args.json_out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.markdown_out:
        args.markdown_out.write_text(render_markdown(report), encoding="utf-8")
    print(coverage_summary(report))
    if args.require_backend_api_ready and not report["backend_api_ready"]:
        print("缺少桌面后端 API 的必需插件为 " + "、".join(report["missing_backend_api"]), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
