from io import BytesIO
from unittest import TestCase
from unittest.mock import patch

from PIL import Image

import line_rich_menu as rm

OUR_ID = "richmenu-" + "a"*32
OTHER_ID = "richmenu-" + "b"*32


class Result:
    def __init__(self, data=None, status=200, content=b""):
        self.status_code = status
        self.data = data if data is not None else {}
        self.content = content

    def json(self):
        return self.data


class FakeLine:
    def __init__(self):
        self.webhook = {"active": True, "endpoint": rm.CALLBACK}
        self.default = None
        self.menus = {}
        self.images = {}
        self.calls = []
        self.protected = False
        self.fail_next_upload = False
        self.concurrent_update = False

    def __call__(self, method, url, *, headers, allow_redirects, timeout, **kwargs):
        assert not allow_redirects and timeout
        assert headers["Authorization"] == "Bearer fake-test-only"
        domain, path = url.split("/v2/bot")
        self.calls.append((method, path))
        assert "/message" not in path
        if path == "/channel/webhook/endpoint":
            return Result(self.webhook)
        if path == rm.DEFAULT:
            if self.protected:
                return Result(status=403)
            if self.concurrent_update and OUR_ID in self.images:
                self.default = OTHER_ID
            return Result({"richMenuId": self.default}) if self.default else Result(status=404)
        if path.startswith(rm.DEFAULT + "/"):
            assert method == "POST"
            self.default = path.split("/")[-1]
            assert self.default in self.images
            return Result()
        if path == "/richmenu/validate":
            assert method == "POST"
            return Result()
        if path == "/richmenu/list":
            return Result({"richmenus": list(self.menus.values())})
        if path == "/richmenu":
            assert method == "POST"
            assert OUR_ID not in self.menus
            self.menus[OUR_ID] = {"richMenuId": OUR_ID, **kwargs["json"]}
            return Result({"richMenuId": OUR_ID})
        if path.endswith("/content"):
            assert domain == "https://api-data.line.me"
            menu_id = path.split("/")[-2]
            if method == "POST":
                assert headers["Content-Type"] == "image/png"
                if self.fail_next_upload:
                    self.fail_next_upload = False
                    return Result(status=503)
                self.images[menu_id] = kwargs["data"]
                return Result()
            image = self.images.get(menu_id)
            return Result(content=image) if image is not None else Result(status=404)
        if path.startswith("/richmenu/"):
            return Result(self.menus[path.split("/")[-1]])
        raise AssertionError(path)


class TestRichMenu(TestCase):
    def setUp(self):
        self.line = FakeLine()
        self.image = rm.ART_PATH.read_bytes()
        self.wanted = rm.menu_payload(self.image)

    def provision(self):
        return rm.provision_default("fake-test-only", self.line)

    def test_image_and_action_hit_areas(self):
        with Image.open(BytesIO(self.image)) as image:
            self.assertEqual(("PNG", (2500, 843)), (image.format, image.size))
            image.verify()
        self.assertLess(len(self.image), 1_000_000)
        self.assertEqual({"width": 2500, "height": 843}, self.wanted["size"])
        edge = 0
        for area, command in zip(self.wanted["areas"], ["ฝน", "แจ้งเตือนตามพิกัด", rm.RADAR], strict=True):
            bounds = area["bounds"]
            self.assertEqual((edge, 0, 843), (bounds["x"], bounds["y"], bounds["height"]))
            edge += bounds["width"]
            action = area["action"]
            self.assertEqual(command, action.get("text", action.get("uri")))
        self.assertEqual(2500, edge)

    def test_activation_and_restart_never_duplicate_or_resend(self):
        self.assertEqual("verified: activated", self.provision())
        self.assertEqual(OUR_ID, self.line.default)
        self.line.calls.clear()
        self.assertEqual("verified: already active", self.provision())
        self.assertTrue(all(method == "GET" for method, _ in self.line.calls))

    def test_existing_default_by_api_or_manager_is_preserved(self):
        self.line.default = OTHER_ID
        self.line.menus[OTHER_ID] = {"name": "Preexisting"}
        self.assertIn("different default", self.provision())
        self.line.protected = True
        self.assertIn("protected", self.provision())
        self.assertTrue(all(method == "GET" for method, _ in self.line.calls))
        self.assertEqual(OTHER_ID, self.line.default)

    def test_different_webhook_never_mutates(self):
        self.line.webhook["endpoint"] = "https://different.example/callback"
        self.assertIn("not matched", self.provision())
        self.assertEqual([("GET", "/channel/webhook/endpoint")], self.line.calls)

    def test_upload_failure_can_resume_existing_draft(self):
        self.line.fail_next_upload = True
        with self.assertRaisesRegex(rm.MenuProvisionError, "HTTP 503"):
            self.provision()
        self.assertIsNone(self.line.default)
        self.line.calls.clear()
        self.assertEqual("verified: activated", self.provision())
        self.assertNotIn(("POST", "/richmenu"), self.line.calls)
        self.assertEqual(OUR_ID, self.line.default)

    def test_default_changed_while_uploading_not_overwritten(self):
        self.line.concurrent_update = True
        self.assertIn("default changed", self.provision())
        self.assertNotIn(("POST", rm.DEFAULT + "/" + OUR_ID), self.line.calls)
        self.assertEqual(OTHER_ID, self.line.default)

    def test_mismatched_asset_never_becomes_default(self):
        self.line.menus[OUR_ID] = {**self.wanted, "richMenuId": OUR_ID}
        self.line.images[OUR_ID] = b"different bytes"
        with self.assertRaisesRegex(rm.MenuProvisionError, "default not changed"):
            self.provision()
        self.assertIsNone(self.line.default)

    def test_explicit_opt_in_required(self):
        with patch.dict(rm.os.environ, {}, clear=True), patch.object(rm, "Thread") as thread:
            rm.maybe_provision("fake-test-only")
            thread.assert_not_called()
            rm.os.environ["LINE_RICH_MENU_PROVISION"] = "1"
            rm.maybe_provision("fake-test-only")
            thread.assert_called_once()
            thread.return_value.start.assert_called_once()
