from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, PropertyMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from fuckclassroom.core.config import AppConfig
from fuckclassroom.core.plugins import ServiceContainer
from fuckclassroom.plugins.attendance import worker
from fuckclassroom.plugins.attendance.ketangpai import KetangpaiCredentialStore
from fuckclassroom.plugins.attendance.plugin import build_plugin
from fuckclassroom.plugins.rpc import PluginRpcPermissionError, PluginRpcRegistry


PREFIX = "/api/v1/plugins/attendance"
ACCOUNT = "student@example.edu"
PASSWORD = "secret-password"
TOKEN = "raw-ketangpai-token"


class AttendanceDesktopApiTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.config = AppConfig(data_dir=Path(directory.name))
        self.services = ServiceContainer()
        self.rpc = self.services.add("plugin_rpc", PluginRpcRegistry())
        self.classroom = self.services.add("classroom_client", Mock())
        context = SimpleNamespace(config=self.config, services=self.services)
        plugin = build_plugin()
        plugin.service_factory(context)

        self.ketangpai = self.services.get("ketangpai_client")
        self.ketangpai.store = KetangpaiCredentialStore(
            self.config.data_dir / "ketangpai.json",
            protect=lambda data: data[::-1], unprotect=lambda data: data[::-1],
        )
        self.upstream = self.start_patch(patch.object(self.ketangpai, "_post_json"))
        app = FastAPI()
        app.include_router(plugin.route_factory(context))
        self.client = TestClient(app, follow_redirects=False)
        self.addCleanup(self.client.close)

    def start_patch(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def call_rpc(self, method, *, permitted=True):
        return asyncio.run(self.rpc.call(
            plugin_id="attendance", permissions=[method] if permitted else [], method=method,
        ))

    def assert_safe(self, response, *extra_secrets):
        for secret in (ACCOUNT, PASSWORD, TOKEN, *extra_secrets):
            self.assertNotIn(secret, response.text)

    def test_password_login_verify_recovers_session_and_logout(self):
        self.upstream.side_effect = [
            {"status": 1, "data": {"token": TOKEN}},
            {"status": 0},
            {"status": 1, "data": {"token": "replacement-token"}},
        ]
        response = self.client.post(PREFIX + "/ketangpai/login", json={"account": ACCOUNT, "password": PASSWORD})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        self.assertEqual(response.json()["status"]["account"], "st***du")
        self.assertTrue(response.json()["status"]["is_saved"])
        self.assertIsNotNone(response.json()["status"]["checked_at"])
        self.assert_safe(response)
        self.assertEqual(self.ketangpai.store.load().password, PASSWORD)

        verified = self.client.post(PREFIX + "/ketangpai/verify")
        self.assertEqual(verified.status_code, 200)
        self.assertTrue(verified.json()["status"]["is_valid"])
        self.assertEqual(self.upstream.call_args_list[1].kwargs["token"], TOKEN)
        self.assertEqual(self.upstream.call_args.args[0], "/UserApi/login")
        self.assertEqual(self.ketangpai.store.load().token, "replacement-token")
        self.assert_safe(verified, "replacement-token")

        response = self.client.post(PREFIX + "/ketangpai/logout")
        self.assertTrue(response.json()["ok"])
        self.assertFalse(response.json()["status"]["is_saved"])
        self.assertIsNone(self.ketangpai.store.load())
        self.assertFalse(self.client.get(PREFIX + "/status").json()["ketangpai"]["is_saved"])
        self.assertEqual(self.client.post("/accounts/ketangpai/logout").status_code, 303)

    def test_failed_login_and_validation_do_not_echo_credentials(self):
        self.upstream.return_value = {"status": 0, "message": f"{PASSWORD} token={TOKEN} Cookie: raw-cookie"}
        response = self.client.post(PREFIX + "/ketangpai/login", json={"account": ACCOUNT, "password": PASSWORD})
        self.assertEqual(response.status_code, 400)
        self.assert_safe(response, "raw-cookie")
        long_secret = PASSWORD * 100
        response = self.client.post(PREFIX + "/ketangpai/login", json={"account": ACCOUNT, "password": long_secret})
        self.assertEqual(response.status_code, 422)
        self.assert_safe(response)
        self.assertEqual(self.upstream.call_count, 1)

    def test_sms_challenge_can_be_shared_with_legacy_routes(self):
        mobile = "13800138000"
        self.upstream.side_effect = [
            {"status": 1, "message": f"token={TOKEN}"},
            {"status": 1, "data": {"token": TOKEN}},
        ]
        response = self.client.post(PREFIX + "/ketangpai/sms/start", json={"mobile": mobile})
        self.assertEqual(response.status_code, 200)
        self.assert_safe(response, mobile)
        session_id = response.json()["session_id"]
        sessions = self.services.get("ketangpai_sms_sessions")
        self.assertEqual(sessions[session_id]["mobile"], mobile)
        with patch.object(self.ketangpai, "request_sms_captcha", return_value=(b"challenge", "image/png")) as captcha:
            image = self.client.get(response.json()["captcha_url"])
        captcha.assert_called_once_with(session_id)
        self.assertEqual(image.content, b"challenge")
        self.assertEqual(image.headers["cache-control"], "no-store")

        # The form route and JSON route manipulate the same session dictionary.
        send = self.client.post("/accounts/ketangpai/sms/send", data={"session_id": session_id, "captcha": "abcd"})
        self.assertEqual(send.status_code, 303)
        self.assertTrue(sessions[session_id]["sent"])
        response = self.client.post(PREFIX + "/ketangpai/sms/verify", json={"session_id": session_id, "code": "314159"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["status"]["is_valid"])
        self.assertEqual(response.json()["status"]["login_method"], "sms")
        self.assert_safe(response, mobile, "314159")
        self.assertEqual(self.ketangpai.store.load().account, mobile)
        self.assertNotIn(session_id, sessions)
        self.assertEqual(self.client.post(
            PREFIX + "/ketangpai/sms/verify", json={"session_id": session_id, "code": "314159"},
        ).status_code, 404)

    def test_sms_send_and_expiry(self):
        response = self.client.post("/accounts/ketangpai/sms/start", data={"mobile": "13800138000"})
        session_id = response.headers["location"].split("=")[1].split("#")[0]
        self.upstream.return_value = {"status": 1, "message": f"Cookie: {TOKEN}"}
        response = self.client.post(PREFIX + "/ketangpai/sms/send", json={"session_id": session_id, "captcha": "test"})
        self.assertEqual(response.status_code, 200)
        self.assert_safe(response)
        sessions = self.services.get("ketangpai_sms_sessions")
        sessions[session_id]["created_at"] -= 601
        response = self.client.get(PREFIX + "/ketangpai/sms/captcha", params={"session_id": session_id})
        self.assertEqual(response.status_code, 404)
        self.assertNotIn(session_id, sessions)
        self.assertEqual(self.client.post(PREFIX + "/ketangpai/sms/start", json={"mobile": "123"}).status_code, 422)

    def test_qr_status_reports_worker_availability_and_engine(self):
        scanner = self.services.get("qr_scanner")
        self.assertFalse(self.client.get(PREFIX + "/qr/status").json()["available"])
        with (
            patch.object(type(scanner.host), "running", new_callable=PropertyMock, return_value=True),
            patch.object(scanner.host, "call_sync", return_value={
                "available": True, "engine": "opencv", "initialized": True, "message": "可用",
            }) as call,
        ):
            status = self.client.get(PREFIX + "/status").json()
            self.assertEqual(status["qr"]["engine"], "opencv")
            self.assertEqual(self.client.get(PREFIX + "/qr/status").json(), status["qr"])
            call.assert_called_with("attendance.scanner_status", {}, timeout=5)

    def test_scanner_status_probe_does_not_initialize_or_download_models(self):
        context = SimpleNamespace(data_dir=self.config.data_dir)
        with (
            patch.object(worker, "_scanner", None),
            patch("fuckclassroom.plugins.attendance.scanner.importlib.util.find_spec",
                  side_effect=lambda name: object() if name in {"cv2", "numpy"} else None),
            patch("fuckclassroom.plugins.attendance.scanner.WxScanService._get_scanner") as initialize,
        ):
            status = worker.handle_call("attendance.scanner_status", {}, context, None)
        self.assertEqual(status["engine"], "opencv")
        self.assertFalse(status["initialized"])
        initialize.assert_not_called()

    def test_desktop_qr_scan_shares_submission_and_hides_raw_payload(self):
        raw = "https://www.ketangpai.com/sign/scan?ticketid=ticket-secret&expire=e1&sign=qr-secret"
        self.classroom.list_live_ppt_slides.return_value = [
            SimpleNamespace(id=2, image_url="https://example.test/slide", created_at=123),
        ]
        self.classroom.download_live_ppt_image.return_value = (b"image", "image/png")
        scanner = self.services.get("qr_scanner")
        self.upstream.return_value = {"status": 1, "data": {"state": 8, "info": f"token={TOKEN}"}}
        self.ketangpai.store.save(ACCOUNT, TOKEN)
        with patch.object(scanner, "scan_image", return_value=[raw, raw, "unknown token=hidden"]):
            response = self.client.post(PREFIX + "/live/c/l/ppt/2/qr")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["count"], 2)
            self.assertTrue(response.json()["matches"][0]["sign"]["success"])
            self.assert_safe(response, "ticket-secret", "qr-secret", "hidden")
            legacy = self.client.post("/api/courses/c/lessons/l/live/ppt/2/qr")
        self.assertEqual(legacy.json()["matches"][0]["raw"], raw)
        self.upstream.assert_called_once()

    def test_qr_success_is_not_reused_after_switching_accounts(self):
        raw = "https://www.ketangpai.com/sign/scan?ticketid=one&expire=e1&sign=qr"
        self.classroom.list_live_ppt_slides.return_value = [
            SimpleNamespace(id=2, image_url="https://example.test/slide", created_at=123),
        ]
        self.classroom.download_live_ppt_image.return_value = (b"image", "image/png")
        self.upstream.return_value = {"status": 1, "data": {"state": 8}}
        scanner = self.services.get("qr_scanner")
        scan_url = PREFIX + "/live/c/l/ppt/2/qr"

        self.ketangpai.store.save(ACCOUNT, TOKEN)
        with patch.object(scanner, "scan_image", return_value=[raw]):
            self.assertTrue(self.client.post(scan_url).json()["matches"][0]["sign"]["success"])
            self.assertTrue(self.client.post(scan_url).json()["matches"][0]["sign"]["success"])
            with patch.object(self.ketangpai, "_login", return_value="account-b-token"):
                response = self.client.post(
                    PREFIX + "/ketangpai/login",
                    json={"account": "other@example.edu", "password": PASSWORD},
                )
            self.assertEqual(response.status_code, 200)
            self.assertTrue(self.client.post(scan_url).json()["matches"][0]["sign"]["success"])
            self.assertTrue(self.client.post(scan_url).json()["matches"][0]["sign"]["success"])
            self.assertEqual(self.client.post(PREFIX + "/ketangpai/logout").status_code, 200)
            self.assertEqual(self.client.post(scan_url).json()["matches"][0]["sign"]["state"], "login_required")

        self.assertEqual([call.kwargs["token"] for call in self.upstream.call_args_list],
                         [TOKEN, "account-b-token"])

    def test_rpc_status_and_verify_use_the_same_public_session(self):
        self.ketangpai.store.save(ACCOUNT, TOKEN, password=PASSWORD)
        self.upstream.return_value = {"status": 1, "data": {"uid": "1"}}
        verified = self.call_rpc("attendance.verify_ketangpai")
        self.assertTrue(verified["status"]["is_valid"])
        status = self.call_rpc("attendance.status")
        self.assertEqual(status, self.client.get(PREFIX + "/status").json())
        self.assertEqual(status["ketangpai"]["account"], "st***du")
        with self.assertRaises(PluginRpcPermissionError):
            self.call_rpc("attendance.verify_ketangpai", permitted=False)


if __name__ == "__main__":
    unittest.main()
