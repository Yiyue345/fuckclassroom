"""Contract checks for the frozen v1 desktop protocols."""

import asyncio
import json
import queue
import re
import shutil
import tempfile
import unittest
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from unittest.mock import PropertyMock, patch
from uuid import UUID, uuid4

from fuckclassroom.core.config import AppConfig
from fuckclassroom.core.plugins import PLUGIN_API_VERSION
from fuckclassroom.desktop_runtime import create_desktop_runtime_app
from fuckclassroom.plugins.manager import PluginManager
from fuckclassroom.plugins.registry_client import PluginRegistryClient


ROOT = Path(__file__).resolve().parents[1]
DRAFT = "https://json-schema.org/draft/2020-12/schema"
SCHEMAS = {
    "events": "events/v1/envelope.schema.json",
    "desktop": "desktop/v1/api.schema.json",
    "plugin-ui": "plugin-ui/v1/manifest.schema.json",
}
EXPECTED_DEFINITIONS = {
    "events": {"TaskEventPayload", "TaskLogPayload", "RuntimeReloadedPayload", "BootstrapStatus"},
    "desktop": {
        "HealthResponse", "RuntimeInfoResponse", "TaskRecord", "TaskLogEntry", "TaskListResponse",
        "TaskCancelResponse", "RuntimeReloadResponse", "DemoTaskRequest", "TrayBehavior", "SidecarConfig",
        "MediaSignRequest", "MediaSignResponse", "UiExtensionsResponse", "MicroSlotInvokeRequest",
        "MicroSlotInvokeResponse", "PluginRpcInvokeRequest", "PluginRpcInvokeResponse",
        "PopupMenuItem", "PopupMenuSelection", "PopupMenuSelectedEvent", "ShowNativePopupMenuRequest", "UpdaterStatus",
        "InstallAppUpdateRequest", "CloseAllPluginWebviewsResponse", "OpenExternalUrlRequest",
        "OpenExternalUrlResponse", "PluginsOverview", "RegistryCatalogResponse",
        "PluginViewPoolSnapshot", "PluginViewSessionResponse", "PluginUiBridgeConfig",
        "MigrationStatusResponse", "MigrationPlanRequest", "MigrationPlanResponse", "MigrationRunRequest",
        "MigrationRunResponse", "MigrationRollbackRequest", "MigrationRollbackResponse",
    },
    "plugin-ui": {
        "PluginUiSpec", "MicroSlotSpec", "NavItemSpec", "SettingsSectionSpec", "PluginPageSpec",
        "ThemeSyncMessage",
    },
}
SCHEMA_KEYWORDS = {
    "$schema", "$id", "$defs", "$ref", "title", "description",
    "type", "const", "enum", "format", "pattern", "minLength", "minimum", "maximum",
    "properties", "required", "additionalProperties", "items", "allOf", "anyOf", "if", "then",
}
JSON_TYPES = {
    "null": (type(None),),
    "boolean": (bool,),
    "string": (str,),
    "integer": (int, float),
    "number": (int, float),
    "object": (dict,),
    "array": (list,),
}
RFC3339 = re.compile(
    r"\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:(\d{2})(?:\.\d+)?"
    r"(?:[Zz]|[+-](?:[01]\d|2[0-3]):[0-5]\d)", re.ASCII,
)


def _read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _matches_type(value, kind):
    return type(value) in JSON_TYPES[kind] and (
        kind != "integer" or type(value) is int or value.is_integer()
    )


def _matches_literal(value, literal):
    # Python considers True equal to 1, but JSON Schema distinguishes them.
    if type(literal) is bool or type(value) is bool:
        return value is literal
    return value == literal


def _matches_format(value, fmt):
    try:
        if fmt == "uuid":
            return str(UUID(value)) == value.lower()
        match = RFC3339.fullmatch(value)
        if not match:
            return False
        normalized = value.upper().replace("Z", "+00:00")
        if match[1] == "60":
            # datetime cannot represent an RFC 3339 leap second.
            normalized = normalized[:17] + "59" + normalized[19:]
            parsed = datetime.fromisoformat(normalized)
            utc = parsed - parsed.utcoffset()
            return (utc.hour, utc.minute) == (23, 59)
        datetime.fromisoformat(normalized)
        return True
    except (ValueError, OverflowError):
        return False


def _resolve(document, reference):
    parts = reference.split("/")
    if parts[:2] != ["#", "$defs"] or len(parts) != 3:
        raise AssertionError(f"Unsupported schema reference: {reference}")
    return document["$defs"][parts[2]]


def _check_schema(document, schema):
    """Check the offline subset used by these schemas, including unvisited branches."""
    if type(schema) is bool:
        return
    unknown = schema.keys() - SCHEMA_KEYWORDS
    if unknown:
        raise AssertionError(f"Unsupported schema keywords: {sorted(unknown)}")
    if "$ref" in schema:
        _resolve(document, schema["$ref"])
    if "format" in schema and schema["format"] not in {"uuid", "date-time"}:
        raise AssertionError(f"Unsupported format: {schema['format']}")
    if "pattern" in schema:
        re.compile(schema["pattern"])
    for keyword in ("$defs", "properties"):
        for child in schema.get(keyword, {}).values():
            _check_schema(document, child)
    for keyword in ("items", "additionalProperties", "if", "then"):
        if keyword in schema:
            _check_schema(document, schema[keyword])
    for keyword in ("allOf", "anyOf"):
        for child in schema.get(keyword, []):
            _check_schema(document, child)


def _errors(value, document, schema, path="$"):
    """Yield validation errors for the Draft 2020-12 keywords used in this repo."""
    if type(schema) is bool:
        if not schema:
            yield f"{path}: value is forbidden"
        return
    if "$ref" in schema:
        yield from _errors(value, document, _resolve(document, schema["$ref"]), path)
    kinds = schema.get("type")
    if isinstance(kinds, str):
        kinds = [kinds]
    if kinds and not any(_matches_type(value, kind) for kind in kinds):
        yield f"{path}: expected type {kinds}, got {type(value).__name__}"
        return
    if "const" in schema and not _matches_literal(value, schema["const"]):
        yield f"{path}: expected literal {schema['const']!r}"
    if "enum" in schema and not any(_matches_literal(value, item) for item in schema["enum"]):
        yield f"{path}: expected one of {schema['enum']!r}"

    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0):
            yield f"{path}: string is too short"
        if "pattern" in schema and not re.search(schema["pattern"], value):
            yield f"{path}: string does not match {schema['pattern']!r}"
        if "format" in schema and not _matches_format(value, schema["format"]):
            yield f"{path}: invalid {schema['format']}"
    if type(value) in JSON_TYPES["number"]:
        if "minimum" in schema and value < schema["minimum"]:
            yield f"{path}: value is below {schema['minimum']}"
        if "maximum" in schema and value > schema["maximum"]:
            yield f"{path}: value exceeds {schema['maximum']}"
    if isinstance(value, dict):
        for name in schema.get("required", []):
            if name not in value:
                yield f"{path}.{name}: required field is missing"
        properties = schema.get("properties", {})
        additional = schema.get("additionalProperties", True)
        for name, child in value.items():
            yield from _errors(child, document, properties.get(name, additional), f"{path}.{name}")
    if isinstance(value, list) and "items" in schema:
        for index, child in enumerate(value):
            yield from _errors(child, document, schema["items"], f"{path}[{index}]")

    for branch in schema.get("allOf", []):
        yield from _errors(value, document, branch, path)
    if "anyOf" in schema:
        alternatives = [list(_errors(value, document, branch, path)) for branch in schema["anyOf"]]
        if all(alternatives):
            yield f"{path}: no anyOf branch matched: {alternatives}"
    if "if" in schema and "then" in schema and not list(_errors(value, document, schema["if"], path)):
        yield from _errors(value, document, schema["then"], path)


@asynccontextmanager
async def _lifespan(app):
    incoming, outgoing = asyncio.Queue(), asyncio.Queue()
    task = asyncio.create_task(app({"type": "lifespan"}, incoming.get, outgoing.put))

    async def send(message):
        await incoming.put({"type": f"lifespan.{message}"})
        response = await asyncio.wait_for(outgoing.get(), timeout=10)
        if response["type"] != f"lifespan.{message}.complete":
            raise AssertionError(response)

    try:
        await send("startup")
        try:
            yield
        finally:
            await send("shutdown")
        await task
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def _request(app, method, path, body=None):
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "query_string": b"",
        "headers": [
            (b"host", b"127.0.0.1"),
            (b"authorization", b"Bearer protocol-test"),
            (b"content-type", b"application/json"),
        ],
    }
    messages = asyncio.Queue()
    await messages.put({"type": "http.request", "body": b"" if body is None else json.dumps(body).encode()})
    response = asyncio.Queue()
    await app(scope, messages.get, response.put)
    received = [response.get_nowait() for _ in range(response.qsize())]
    status = received[0]["status"]
    content = b"".join(message.get("body", b"") for message in received)
    if status != 200:
        raise AssertionError(f"{method} {path}: unexpected status {status}: {content!r}")
    return json.loads(content)


class ProtocolSchemasTest(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.schemas = {name: _read_json(ROOT / "schemas" / path) for name, path in SCHEMAS.items()}

    def validation_errors(self, value, name, definition=None):
        document = self.schemas[name]
        schema = document if definition is None else document["$defs"][definition]
        return list(_errors(value, document, schema))

    def assert_conforms(self, value, name, definition=None):
        self.assertEqual(self.validation_errors(value, name, definition), [])

    def test_schema_metadata_and_definitions(self):
        for name, path in SCHEMAS.items():
            with self.subTest(schema=name):
                schema = self.schemas[name]
                self.assertEqual(schema["$schema"], DRAFT)
                self.assertTrue(schema["$id"].startswith("https://"))
                self.assertTrue(schema["$id"].endswith("/schemas/" + path))
                self.assertIsInstance(schema["title"], str)
                self.assertTrue(schema["title"])
                self.assertLessEqual(EXPECTED_DEFINITIONS[name], schema["$defs"].keys())
                _check_schema(schema, schema)
        self.assertEqual(
            self.schemas["events"]["$defs"]["SidecarConfig"],
            self.schemas["desktop"]["$defs"]["SidecarConfig"],
        )
        self.assertEqual(
            self.schemas["events"]["$defs"]["TaskLogEntry"],
            self.schemas["desktop"]["$defs"]["TaskLogEntry"],
        )

    def test_example_manifest_and_theme_message(self):
        manifest = _read_json(ROOT / "examples" / "hello-desktop-plugin" / "plugin.json")
        self.assert_conforms(manifest, "plugin-ui")
        manifest["api_version"] = 2  # Backend and UI versions are independent.
        manifest["ui"].update({
            "nav_items": [{"id": "overview", "label": "Overview"}],
            "settings_sections": [{"id": "general", "label": "General", "fields": [{"type": "text"}]}],
            "page": {"entry": "ui/pages/index.html", "keep_alive": True, "media_capabilities": ["audio"]},
        })
        self.assert_conforms(manifest, "plugin-ui")
        self.assertTrue(self.validation_errors({**manifest, "ui": {"api_version": 2}}, "plugin-ui"))
        invalid_paths = (
            "/ui/index.html", "ui/../index.html", "ui/%2e%2e/index.html",
            "ui/folder\\index.html", "ui/index.html?query", "ui/index.html\n",
        )
        for path in invalid_paths:
            with self.subTest(entry=path):
                manifest["ui"]["page"]["entry"] = path
                self.assertTrue(self.validation_errors(manifest, "plugin-ui"))

        theme = {
            "protocol": "fc.plugin-ui.v1",
            "type": "host.config",
            "pluginId": manifest["id"],
            "viewId": "test-view",
            "config": {"theme": "dark", "tokens": {"--bg": "#000"}, "scopedToken": "test-token"},
        }
        self.assert_conforms(theme, "plugin-ui", "ThemeSyncMessage")
        theme["config"]["tokens"]["--bg"] = 1
        self.assertTrue(self.validation_errors(theme, "plugin-ui", "ThemeSyncMessage"))

    def test_plugin_identifiers_match_the_python_runtime(self):
        manifest = _read_json(ROOT / "examples" / "hello-desktop-plugin" / "plugin.json")
        theme = {
            "protocol": "fc.plugin-ui.v1", "type": "host.config", "viewId": "test-view",
            "config": {"theme": "dark", "tokens": {}, "scopedToken": "test-token"},
        }
        for plugin_id in ("ai_summary", "course_selection", "lab_selection", "hello-desktop", "a1", "a" * 64):
            self.assert_conforms({**manifest, "id": plugin_id}, "plugin-ui")
            self.assert_conforms({**theme, "pluginId": plugin_id}, "plugin-ui", "ThemeSyncMessage")
        for plugin_id in ("a", "_plugin", "0plugin", "Uppercase", "a" * 65, "plugin\n"):
            self.assertTrue(self.validation_errors({**manifest, "id": plugin_id}, "plugin-ui"))
            self.assertTrue(self.validation_errors({**theme, "pluginId": plugin_id}, "plugin-ui", "ThemeSyncMessage"))

    def test_media_ui_and_rpc_contracts(self):
        media = {"root": "downloads", "path": "course/clip.mp4", "purpose": "video", "ttl_seconds": 1}
        self.assert_conforms(media, "desktop", "MediaSignRequest")
        for patch_values in ({"root": "auth"}, {"purpose": "html"}, {"ttl_seconds": True}, {"ttl_seconds": 2.5}):
            self.assertTrue(self.validation_errors({**media, **patch_values}, "desktop", "MediaSignRequest"))
        for path in ("/clip.mp4", "../clip.mp4", "course/../clip.mp4", "course/..", "C:clip.mp4", "course\\clip.mp4", "clip\n.mp4"):
            self.assertTrue(self.validation_errors({**media, "path": path}, "desktop", "MediaSignRequest"))

        plugin_id = "course_selection"
        slot = {"id": "open", "slot": "classroom.lesson.actions", "label": "Open", "rpc_method": f"{plugin_id}.open"}
        extensions = {
            "nav_items": [{"id": "home", "label": "Home", "plugin_id": plugin_id}],
            "micro_slots": {slot["slot"]: [{**slot, "plugin_id": plugin_id}]},
            "pages": [{"entry": "ui/index.html", "keep_alive": False, "plugin_id": plugin_id}],
            "settings_sections": [{"id": "general", "label": "General", "plugin_id": plugin_id, "fields": [{}]}],
        }
        self.assert_conforms(extensions, "desktop", "UiExtensionsResponse")
        missing_plugin_id = {**extensions, "settings_sections": [{"id": "general", "label": "General"}]}
        self.assertTrue(self.validation_errors(missing_plugin_id, "desktop", "UiExtensionsResponse"))
        self.assertTrue(self.validation_errors({**extensions, "micro_slots": []}, "desktop", "UiExtensionsResponse"))

        self.assert_conforms({}, "desktop", "MicroSlotInvokeRequest")
        self.assert_conforms({"params": {"lesson_id": 1}}, "desktop", "MicroSlotInvokeRequest")
        for params in ([], None, "text"):
            self.assertTrue(self.validation_errors({"params": params}, "desktop", "MicroSlotInvokeRequest"))
            self.assertTrue(self.validation_errors(
                {"method": slot["rpc_method"], "params": params}, "desktop", "PluginRpcInvokeRequest",
            ))
        self.assert_conforms({"method": slot["rpc_method"]}, "desktop", "PluginRpcInvokeRequest")
        self.assertTrue(self.validation_errors({}, "desktop", "PluginRpcInvokeRequest"))
        for result in (None, False, [1, "item"], {"id": 3}):
            self.assert_conforms({"ok": True, "result": result}, "desktop", "PluginRpcInvokeResponse")
            self.assert_conforms({
                "ok": True, "plugin_id": plugin_id, "slot_id": slot["id"], "method": slot["rpc_method"], "result": result,
            }, "desktop", "MicroSlotInvokeResponse")
        self.assertTrue(self.validation_errors({"ok": True}, "desktop", "PluginRpcInvokeResponse"))

    def test_envelope_and_request_reject_invalid_values(self):
        envelope = {
            "schema_version": 1,
            "session_id": "3ffaf197-e018-46b1-a362-38c73c84d72c",
            "sequence": 1,
            "source": "host",
            "runtime_generation": 1,
            "type": "host.example",
            "task_id": None,
            "timestamp": "2026-12-01T10:00:00.000Z",
            "payload": {},
        }
        self.assert_conforms(envelope, "events")
        for key, value in (
            ("schema_version", True), ("session_id", "invalid"), ("sequence", 0),
            ("source", "plugin"), ("runtime_generation", 0), ("task_id", 1),
            ("timestamp", "2026-12-01 10:00:00"), ("payload", []),
            ("type", "task.log"),
        ):
            with self.subTest(field=key, value=value):
                self.assertTrue(self.validation_errors({**envelope, key: value}, "events"))
        bootstrap = {
            "phase": "ready", "progress": 100, "message": "Ready", "detail": None,
            "runtimeMode": "dev", "appRoot": "app", "logsDir": "logs", "dataDir": "data",
            "pythonExecutable": None, "uvPath": None, "error": None,
            "sidecar": {
                "baseUrl": "http://127.0.0.1:5000", "sessionToken": "test-token",
                "sessionId": envelope["session_id"],
            },
        }
        self.assert_conforms(bootstrap, "events", "BootstrapStatus")
        self.assert_conforms({**bootstrap, "sidecar": None}, "events", "BootstrapStatus")
        self.assert_conforms(None, "desktop", "DemoTaskRequest")
        for body in ({"steps": 0}, {"steps": True}, {"step_delay_ms": 2001}):
            self.assertTrue(self.validation_errors(body, "desktop", "DemoTaskRequest"))

    def test_native_desktop_payloads_use_camel_case(self):
        updater = {
            "state": "downloading", "configured": True, "currentVersion": "0.3.0", "availableVersion": "0.3.1",
            "notes": None, "pubDate": None, "downloadedBytes": 512, "totalBytes": None, "readyToInstall": False,
            "error": None,
        }
        pool = {
            "maxCached": 2, "activePluginId": "hello", "globalOverlayHidden": True,
            "views": [{"pluginId": "hello", "label": "plugin-hello", "keepAlive": True, "visible": False}],
        }
        for name, payload in (
            ("ShowNativePopupMenuRequest", {"items": [{"id": "play", "label": "Play", "checked": None}], "x": 30}),
            ("PopupMenuSelection", {"id": "play"}),
            ("PopupMenuSelectedEvent", {"id": "play"}),
            ("UpdaterStatus", updater),
            ("InstallAppUpdateRequest", {"hasRunningTasks": True, "force": False}),
            ("CloseAllPluginWebviewsResponse", pool),
            ("PluginViewPoolSnapshot", pool),
            ("OpenExternalUrlRequest", {"url": "https://example.org/help"}),
            ("OpenExternalUrlResponse", {"ok": True}),
        ):
            self.assert_conforms(payload, "desktop", name)
        for name, payload in (
            ("UpdaterStatus", {**updater, "ready_to_install": False}),
            ("UpdaterStatus", {key: value for key, value in updater.items() if key != "totalBytes"}),
            ("PopupMenuSelectedEvent", {"itemId": "play"}),
            ("PopupMenuItem", {"id": "play", "label": "Play", "enabled": None}),
            ("CloseAllPluginWebviewsResponse", {**pool, "active_plugin_id": None}),
            ("PluginViewPoolSnapshot", {**pool, "views": [{"plugin_id": "hello"}]}),
            ("OpenExternalUrlRequest", {"url": "http://example.org/help"}),
        ):
            self.assertTrue(self.validation_errors(payload, "desktop", name))

    def test_migration_request_and_response_constraints(self):
        for definition in ("MigrationPlanRequest", "MigrationRunRequest"):
            self.assert_conforms({"source_dir": "legacy"}, "desktop", definition)
            self.assert_conforms({"source_dir": "legacy", "overwrite": True}, "desktop", definition)
            for payload in ({}, {"source_dir": " "}, {"source_dir": "\0"}, {"source_dir": "a\0b"},
                            {"source_dir": "legacy", "overwrite": 1}, {"sourceDir": "legacy"}):
                self.assertTrue(self.validation_errors(payload, "desktop", definition))
        for payload in (None, {}, {"receipt_path": None}, {"receipt_path": ".migration-receipt.json"}):
            self.assert_conforms(payload, "desktop", "MigrationRollbackRequest")
        for payload in ({"receiptPath": "test"}, {"receipt_path": False}, {"receipt_path": ""}):
            self.assertTrue(self.validation_errors(payload, "desktop", "MigrationRollbackRequest"))
        for payload in ({"ok": False, "result": {"rolled_back_files": 0}},
                        {"ok": True, "result": {"rolled_back_files": -1}}):
            self.assertTrue(self.validation_errors(payload, "desktop", "MigrationRollbackResponse"))

    async def test_live_desktop_responses_and_publisher_envelopes(self):
        root = Path(tempfile.gettempdir()) / f"fc-protocol-{uuid4().hex}"
        # Inherit the temp directory ACL on Windows. Python 3.13 uses a
        # restricted ACL for TemporaryDirectory that can block sandbox cleanup.
        root.mkdir()
        self.addCleanup(shutil.rmtree, root)
        self.enterContext(patch.dict("os.environ", {
            "FUCKCLASSROOM_PLUGINS": "core_ui", "FC_UV_BIN": "", "FC_INSTALLER_MODE": "",
        }))
        events = queue.Queue()
        # Capture the serialized POST body at the transport boundary. The
        # publisher still starts its real worker and delivers the real events.
        connection = self.enterContext(patch("fuckclassroom.desktop_runtime.HTTPConnection"))
        connection.return_value.request.side_effect = (
            lambda _method, _target, body, _headers: events.put(json.loads(body))
        )
        managed = root / "managed"
        app = create_desktop_runtime_app(
            AppConfig(
                data_dir=managed / "data",
                plugins_dir_override=managed / "plugins",
                models_dir_override=managed / "models",
                logs_dir_override=managed / "logs",
                uv_cache_dir_override=managed / "cache" / "uv",
            ),
            session_token="protocol-test",
            host_bridge_url="http://127.0.0.1:5000/events",
            host_bridge_token="bridge-test",
        )

        async with _lifespan(app):
            health = await _request(app, "GET", "/api/v1/health")
            self.assert_conforms(health, "desktop", "HealthResponse")
            info = await _request(app, "GET", "/api/v1/runtime/info")
            self.assert_conforms(info, "desktop", "RuntimeInfoResponse")
            overview = await _request(app, "GET", "/api/v1/tasks")
            self.assert_conforms(overview, "desktop", "TaskListResponse")
            self.assertEqual(overview["tasks"], [])

            extensions = await _request(app, "GET", "/api/v1/host/ui-extensions")
            self.assert_conforms(extensions, "desktop", "UiExtensionsResponse")
            plugins = await _request(app, "GET", "/api/v1/plugins")
            self.assert_conforms(plugins, "desktop", "PluginsOverview")
            core, = plugins["status_rows"]
            self.assertIs(core["sidecar_restart_required"], False)
            with patch.object(PluginManager, "sidecar_restart_required_plugins",
                              new_callable=PropertyMock, return_value=frozenset({"core_ui"})):
                plugins = await _request(app, "GET", "/api/v1/plugins")
            self.assert_conforms(plugins, "desktop", "PluginsOverview")
            self.assertIs(plugins["status_rows"][0]["sidecar_restart_required"], True)
            self.assertIs(plugins["restart_required"], False)

            registry_base = "https://registry.example/api/v1/"
            registry = {
                registry_base + "registry.json": {"schema_version": 1, "index": "index.json"},
                registry_base + "index.json": {
                    "schema_version": 1, "plugins": [{"id": "legacy", "detail": "legacy.json"}],
                },
                registry_base + "legacy.json": {"id": "legacy", "versions": [
                    {"version": "1.0.0", "channel": "stable", "detail": "version.json"},
                ]},
                registry_base + "version.json": {
                    "plugin_id": "legacy", "version": "1.0.0", "channel": "stable",
                    "runtime": {"api_version": PLUGIN_API_VERSION},
                },
            }
            with (
                patch.dict("os.environ", {"FUCKCLASSROOM_PLUGIN_REGISTRY_URL": registry_base + "registry.json"}),
                patch.object(PluginRegistryClient, "_fetch_json", side_effect=registry.__getitem__),
            ):
                catalog = await _request(app, "GET", "/api/v1/plugins/registry")
            self.assert_conforms(catalog, "desktop", "RegistryCatalogResponse")
            entry, = catalog["plugins"]
            self.assertEqual(entry["ui_support"], "headless_only")
            self.assertTrue(self.validation_errors({**entry, "ui_support": "legacy"}, "desktop", "RegistryPluginRow"))

            downloads = managed / "data" / "downloads"
            downloads.mkdir(parents=True, exist_ok=True)
            (downloads / "clip.mp4").write_bytes(b"data")
            signed = await _request(app, "POST", "/api/v1/media/sign", {
                "root": "downloads", "path": "clip.mp4", "purpose": "video",
            })
            self.assert_conforms(signed, "desktop", "MediaSignResponse")
            self.assertEqual(signed["url"], f"/api/v1/media/stream/{signed['token']}")

            options = {"steps": 1, "step_delay_ms": 10}
            self.assert_conforms(options, "desktop", "DemoTaskRequest")
            started = await _request(app, "POST", "/api/v1/diagnostics/demo-task", options)
            self.assert_conforms(started, "desktop", "TaskCancelResponse")
            task_id = started["task"]["id"]
            reloaded = await _request(app, "POST", "/api/v1/runtime/reload")
            self.assert_conforms(reloaded, "desktop", "RuntimeReloadResponse")

            remaining = {"task.created", "task.progress", "task.log", "task.completed", "runtime.reloaded"}
            previous_sequence = 0
            deadline = asyncio.get_running_loop().time() + 10
            while remaining:
                timeout = max(0, deadline - asyncio.get_running_loop().time())
                try:
                    event = await asyncio.to_thread(events.get, True, timeout)
                except queue.Empty:
                    self.fail(f"Timed out waiting for events: {sorted(remaining)}")
                self.assert_conforms(event, "events")
                self.assertEqual(event["session_id"], health["session_id"])
                self.assertGreater(event["sequence"], previous_sequence)
                previous_sequence = event["sequence"]
                if event["type"] == "runtime.reloaded":
                    self.assertEqual(event["source"], "plugin_runtime")
                    self.assertIsNone(event["task_id"])
                else:
                    self.assertEqual(event["source"], "task_manager")
                    self.assertEqual(event["task_id"], task_id)
                remaining.discard(event["type"])

            overview = await _request(app, "GET", "/api/v1/tasks")
            self.assert_conforms(overview, "desktop", "TaskListResponse")
            self.assertTrue(overview["tasks"][0]["logs"])
            cancelled = await _request(app, "POST", f"/api/v1/tasks/{task_id}/cancel")
            self.assert_conforms(cancelled, "desktop", "TaskCancelResponse")

            legacy = root / "legacy"
            legacy.mkdir()
            (legacy / "migrated.txt").write_text("old data", encoding="utf-8")
            migration = {"source_dir": str(legacy)}
            status = await _request(app, "GET", "/api/v1/migration/status")
            self.assert_conforms(status, "desktop", "MigrationStatusResponse")
            self.assertIsNone(status["receipt"])
            plan = await _request(app, "POST", "/api/v1/migration/plan", migration)
            self.assert_conforms(plan, "desktop", "MigrationPlanResponse")
            self.assertEqual(plan["file_count"], 1)
            self.assertTrue(self.validation_errors(
                {**plan, "estimated_actions": {**plan["estimated_actions"], "copy": -1}},
                "desktop", "MigrationPlanResponse",
            ))
            started = await _request(app, "POST", "/api/v1/migration/run", migration)
            self.assert_conforms(started, "desktop", "MigrationRunResponse")
            async with asyncio.timeout(10):
                while True:
                    status = await _request(app, "GET", "/api/v1/migration/status")
                    self.assert_conforms(status, "desktop", "MigrationStatusResponse")
                    if status["active_task"] is None:
                        break
                    await asyncio.sleep(0.02)
            self.assertEqual(status["receipt"]["state"], "complete")
            rolled_back = await _request(app, "POST", "/api/v1/migration/rollback", {})
            self.assert_conforms(rolled_back, "desktop", "MigrationRollbackResponse")
            self.assertEqual(rolled_back["result"]["rolled_back_files"], 1)


if __name__ == "__main__":
    unittest.main()
