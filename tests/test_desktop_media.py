from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from fuckclassroom.core.config import AppConfig
from fuckclassroom.core.plugins import PLUGIN_API_VERSION
from fuckclassroom.desktop_media import MEDIA_SIGN_PATH, MEDIA_STREAM_PREFIX, MediaSessionSigner
from fuckclassroom.desktop_runtime import create_desktop_runtime_app


def _claims(token: str) -> dict:
    payload = token.split(".")[0]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


def _change_claim(token: str, **changes) -> str:
    claims = _claims(token)
    claims.update(changes)
    encoded = base64.urlsafe_b64encode(json.dumps(claims, separators=(",", ":")).encode()).rstrip(b"=")
    return f"{encoded.decode()}.{token.split('.')[1]}"


class MediaSessionSignerTest(unittest.TestCase):
    def test_normalization_clamped_expiry_and_session_key(self):
        signer = MediaSessionSigner()
        with patch("fuckclassroom.desktop_media.time.time", return_value=1000):
            for ttl, expiry in ((None, 1300), (-1, 1015), (120, 1120), (9999, 4600)):
                with self.subTest(ttl=ttl):
                    options = {} if ttl is None else {"ttl_seconds": ttl}
                    token, expires_at = signer.sign("cache", "./lesson//audio.wav", "audio", **options)
                    claim = signer.verify(token)
                    self.assertEqual((claim.path, claim.root, claim.purpose), ("lesson/audio.wav", "cache", "audio"))
                    self.assertEqual((claim.exp, expires_at), (expiry, expiry))
                    with self.assertRaises(ValueError):
                        MediaSessionSigner().verify(token)


class DesktopMediaTest(unittest.TestCase):
    def setUp(self):
        root = Path(tempfile.gettempdir()) / f"fc-desktop-media-{uuid4().hex}"
        root.mkdir()
        self.addCleanup(shutil.rmtree, root)
        self.config = AppConfig(data_dir=root / "data")
        self.enterContext(patch.dict(os.environ, {"FUCKCLASSROOM_PLUGINS": "core_ui"}))
        for directory in (self.config.downloads_dir, self.config.outputs_dir, self.config.cache_dir):
            directory.mkdir(parents=True)
        self.data = bytes(range(256)) * 2049
        (self.config.downloads_dir / "video.mp4").write_bytes(self.data)
        app = create_desktop_runtime_app(self.config, session_token="test-media-host-token")
        self.client = self.enterContext(TestClient(app, base_url="http://127.0.0.1:18181"))
        self.auth = {"Authorization": "Bearer test-media-host-token", "Origin": "http://tauri.localhost"}

    def sign(self, path="video.mp4", root="downloads", purpose="video", **options):
        return self.client.post(MEDIA_SIGN_PATH, headers=self.auth, json={
            "path": path, "root": root, "purpose": purpose, **options,
        })

    def url(self, **options):
        response = self.sign(**options)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["url"], MEDIA_STREAM_PREFIX + response.json()["token"])
        return response.json()["url"]

    def assert_stream_headers(self, response):
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")

    def test_full_get_head_and_repeated_ranges_share_one_token(self):
        signed = self.sign().json()
        self.assertEqual((signed["purpose"], signed["content_type"], signed["size"]), ("video", "video/mp4", len(self.data)))
        url = signed["url"]
        response = self.client.get(url)
        self.assertEqual((response.status_code, response.content), (200, self.data))
        self.assertEqual(response.headers["content-length"], str(len(self.data)))
        self.assertEqual(response.headers["content-type"], "video/mp4")
        self.assertEqual(response.headers["accept-ranges"], "bytes")
        self.assert_stream_headers(response)
        self.assertNotIn("content-disposition", response.headers)

        for value, start, end in (
            ("bytes=0-0", 0, 0), ("bytes=35-250", 35, 250), ("bytes=500000-", 500000, len(self.data) - 1),
            ("bytes=-15", len(self.data) - 15, len(self.data) - 1), ("bytes=-999999", 0, len(self.data) - 1),
            ("bytes=524500-999999999999999999999999", 524500, len(self.data) - 1), ("bytes=35-250", 35, 250),
        ):
            with self.subTest(range=value):
                response = self.client.get(url, headers={"Range": value})
                self.assertEqual((response.status_code, response.content), (206, self.data[start:end + 1]))
                self.assertEqual(response.headers["content-range"], f"bytes {start}-{end}/{len(self.data)}")
                self.assertEqual(response.headers["content-length"], str(end - start + 1))
                self.assertEqual(response.headers["accept-ranges"], "bytes")
                self.assert_stream_headers(response)

        for headers, status, length in (({}, 200, len(self.data)), ({"Range": "bytes=1-3"}, 206, 3)):
            response = self.client.head(url, headers=headers)
            self.assertEqual((response.status_code, response.content), (status, b""))
            self.assertEqual(response.headers["content-length"], str(length))
            if status == 206:
                self.assertEqual(response.headers["content-range"], f"bytes 1-3/{len(self.data)}")

    def test_invalid_ranges_and_empty_file(self):
        url = self.url()
        for value in (
            "", "bytes=", "bytes=-", "bytes=-0", "bytes=9-4", "bytes=999999-", "bytes=0-1,5-6",
            "items=0-1", "bytes=1-foo", "bytes=999999999999999999999999-",
        ):
            with self.subTest(range=value):
                response = self.client.get(url, headers={"Range": value})
                self.assertEqual(response.status_code, 416)
                self.assertEqual(response.headers["content-range"], f"bytes */{len(self.data)}")
                self.assertEqual(response.headers["content-length"], "0")
                self.assert_stream_headers(response)
        response = self.client.get(url, headers=[("Range", "bytes=0-1"), ("Range", "bytes=2-3")])
        self.assertEqual(response.status_code, 416)
        (self.config.cache_dir / "empty.bin").touch()
        empty_url = self.url(root="cache", path="empty.bin")
        self.assertEqual(self.client.get(empty_url).content, b"")
        response = self.client.head(empty_url, headers={"Range": "bytes=0-"})
        self.assertEqual((response.status_code, response.headers["content-range"]), (416, "bytes */0"))

    def test_expired_tampered_and_malformed_tokens(self):
        with patch("fuckclassroom.desktop_media.time.time", return_value=1000):
            signed = self.sign(ttl_seconds=15).json()
            self.assertEqual(signed["expires_at"], 1015)
            token = signed["token"]
            payload, signature = token.split(".")
            for tampered in (
                "not-a-token", f"{payload}.{'A' if signature[0] != 'A' else 'B'}{signature[1:]}",
                _change_claim(token, path="../secret.mp4"), _change_claim(token, purpose="download"),
                _change_claim(token, root="outputs"), _change_claim(token, exp=99999),
            ):
                response = self.client.get(MEDIA_STREAM_PREFIX + tampered, headers=self.auth)
                self.assertEqual(response.status_code, 403)
                self.assert_stream_headers(response)
            self.assertEqual(self.client.get(signed["url"]).status_code, 200)
        with patch("fuckclassroom.desktop_media.time.time", return_value=1015):
            self.assertEqual(self.client.get(signed["url"]).status_code, 403)

    def test_path_validation_and_file_disappearance(self):
        for path in ("../video.mp4", "x/../video.mp4", "/video.mp4", "C:video.mp4", "C:/video.mp4",
                     "nested\\video.mp4", "video.mp4\0", "video.mp4\x7f", "video.mp4\n", "video.mp4:stream",
                     "video.mp4. ", ".", ""):
            with self.subTest(path=path):
                self.assertEqual(self.sign(path=path).status_code, 403)
        for root, purpose in (("auth", "video"), ("downloads", "script")):
            self.assertEqual(self.sign(root=root, purpose=purpose).status_code, 422)
        self.assertEqual(self.sign(path="missing.mp4").status_code, 404)
        (self.config.downloads_dir / "directory").mkdir()
        self.assertEqual(self.sign(path="directory").status_code, 404)
        url = self.url(path="./video.mp4")
        (self.config.downloads_dir / "video.mp4").unlink()
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_symlink_escape_at_signing_and_streaming(self):
        outside = self.config.data_dir / "private"
        outside.mkdir()
        (outside / "video.mp4").write_bytes(b"private contents")
        folder = self.config.downloads_dir / "folder"
        folder.mkdir()
        (folder / "video.mp4").write_bytes(b"public contents")
        url = self.url(path="folder/video.mp4")
        shutil.rmtree(folder)
        try:
            folder.symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            if os.name != "nt":
                raise
            # A junction exercises the Windows containment check without symlink privilege.
            result = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(folder), str(outside)], capture_output=True)
            if result.returncode:
                self.skipTest(f"Directory links are unavailable: {exc}")
        self.assertEqual(self.sign(path="folder/video.mp4").status_code, 403)
        self.assertEqual(self.sign(path="folder/missing.mp4").status_code, 403)
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_download_filename_and_hls_content_types(self):
        filename = "课堂笔记's.txt"
        (self.config.outputs_dir / filename).write_text("notes", encoding="utf-8")
        response = self.client.get(self.url(root="outputs", path=filename, purpose="download"))
        self.assertEqual(response.content, b"notes")
        self.assertEqual(
            response.headers["content-disposition"],
            "attachment; filename*=UTF-8''%E8%AF%BE%E5%A0%82%E7%AC%94%E8%AE%B0%27s.txt",
        )
        for filename, mime in (("index.m3u8", "application/vnd.apple.mpegurl"), ("segment.ts", "video/mp2t")):
            (self.config.cache_dir / filename).write_bytes(b"hls")
            url = self.url(root="cache", path=filename, purpose="hls")
            self.assertEqual(self.client.get(url).headers["content-type"], mime)

    def test_scoped_plugin_can_sign_with_bound_identity(self):
        plugin_id = "media_demo"
        root = self.config.plugins_dir / plugin_id
        (root / "ui").mkdir(parents=True)
        (root / "ui" / "index.html").write_text("<title>Media</title>", encoding="utf-8")
        (root / "plugin.json").write_text(json.dumps({
            "id": plugin_id, "name": "Media", "version": "1.0.0", "api_version": PLUGIN_API_VERSION,
            "entry": "plugin.py", "requires": [], "ui": {"api_version": 1, "page": {"entry": "ui/index.html"}},
        }), encoding="utf-8")
        (root / "plugin.py").write_text(
            "from fuckclassroom.core.plugins import PluginSpec\n"
            "def build_plugin():\n"
            f"    return PluginSpec(id={plugin_id!r}, name='Media')\n",
            encoding="utf-8",
        )
        with patch.dict(os.environ, {"FUCKCLASSROOM_PLUGINS": f"core_ui,{plugin_id}"}):
            app = create_desktop_runtime_app(self.config, session_token="test-media-host-token")
            with TestClient(app, base_url="http://127.0.0.1:18181") as client:
                view = client.post(f"/api/v1/host/plugins/{plugin_id}/view", headers=self.auth).json()
                bearer = {"Authorization": f"Bearer {view['scoped_plugin_token']}", "Origin": "http://127.0.0.1:18181"}
                request = {"root": "downloads", "path": "video.mp4", "purpose": "video", "plugin_id": "spoofed"}
                response = client.post(MEDIA_SIGN_PATH, headers=bearer, json=request)
                self.assertEqual(response.status_code, 200, response.text)
                signed = response.json()
                self.assertEqual(_claims(signed["token"])["plugin_id"], plugin_id)
                host_signed = client.post(MEDIA_SIGN_PATH, headers=self.auth, json=request).json()
                self.assertNotIn("plugin_id", _claims(host_signed["token"]))
                self.assertEqual(client.get(signed["url"], headers={"Range": "bytes=2-4"}).content, self.data[2:5])
                self.assertEqual(client.get(MEDIA_SIGN_PATH, headers=bearer).status_code, 403)
                self.assertEqual(client.post(MEDIA_SIGN_PATH + "/", headers=bearer, json=request).status_code, 403)
                self.assertEqual(client.delete(
                    f"/api/v1/host/plugins/{plugin_id}/views/{view['view_id']}", headers=self.auth,
                ).status_code, 204)
                self.assertEqual(client.post(MEDIA_SIGN_PATH, headers=bearer, json=request).status_code, 403)
                self.assertEqual(client.head(signed["url"]).status_code, 200)
