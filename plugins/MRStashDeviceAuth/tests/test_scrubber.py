"""Scrubber thumbnails (task #726): GET /vtt/<id> and GET /sprite/<id> proxy Stash's
/scene/<id>/vtt/thumbs and /vtt/sprite for paired devices. Stash is faked; needs flask and requests."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
try:
    import MRStashDeviceAuth_sidecar as D
except ImportError as exc:          # flask/requests missing
    raise unittest.SkipTest(f"needs flask and requests ({exc})")

TOKEN = "tok-1"
VTT = ("WEBVTT\n\n00:00:00.000 --> 00:00:05.000\nabc123_sprite.jpg#xywh=0,0,160,90\n\n"
       "00:00:05.000 --> 00:00:10.000\nhttp://stash:9999/scene/7/vtt/sprite#xywh=160,0,160,90\n")
SPRITE = b"\xff\xd8\xff\xe0fakejpeg"


class FakeResp:
    def __init__(self, body=b"", code=200, headers=None):
        self.content, self.status_code = body, code
        self.headers = headers or {}
        self.closed = False

    def iter_content(self, chunk_size=1):
        yield self.content

    def close(self):
        self.closed = True


class ScrubberTest(unittest.TestCase):
    def setUp(self):
        self.urls = []
        self.answers = {}
        self._orig = (D.requests.get, D._read_stash_api_key, dict(D.devices))
        D.requests.get = self.fake_get
        D._read_stash_api_key = lambda: "stash-key"
        D.devices.clear()
        D.devices[TOKEN] = {"device_name": "lewdgen"}
        self.c = D.app.test_client()

    def tearDown(self):
        D.requests.get, D._read_stash_api_key, devices = self._orig
        D.devices.clear(); D.devices.update(devices)

    def fake_get(self, url, headers=None, **kw):
        self.urls.append((url, headers))
        return self.answers.get(url) or FakeResp(b"404 page not found", 404)

    def h(self, token=TOKEN):
        return {"Authorization": f"Bearer {token}"}

    def test_needs_token(self):
        for path in ("/vtt/7", "/sprite/7"):
            self.assertEqual(self.c.get(path).status_code, 401)
            self.assertEqual(self.c.get(path, headers=self.h("nope")).status_code, 401)
        self.assertEqual(self.urls, [])

    def test_vtt_rewrites_sprite_urls(self):
        self.answers[f"{D.STASH_BASE}/scene/7/vtt/thumbs"] = FakeResp(VTT.encode())
        r = self.c.get("/vtt/7", headers=self.h())
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.headers["Content-Type"].startswith("text/vtt"))
        body = r.get_data(as_text=True)
        self.assertIn("\n/sprite/7#xywh=0,0,160,90\n", body)
        self.assertIn("\n/sprite/7#xywh=160,0,160,90\n", body)
        self.assertNotIn("abc123", body)
        self.assertNotIn("stash:9999", body)
        self.assertIn("00:00:05.000 --> 00:00:10.000", body)
        self.assertEqual(self.urls[0][1], {"ApiKey": "stash-key"})

    def test_vtt_keeps_cue_layout_and_crlf(self):
        crlf = VTT.replace("\n", "\r\n")
        self.answers[f"{D.STASH_BASE}/scene/7/vtt/thumbs"] = FakeResp(crlf.encode())
        body = self.c.get("/vtt/7", headers=self.h()).get_data(as_text=True)
        self.assertEqual(body, crlf.replace("abc123_sprite.jpg", "/sprite/7")
                         .replace("http://stash:9999/scene/7/vtt/sprite", "/sprite/7"))

    def test_vtt_with_query_token_carries_it_to_sprite(self):
        self.answers[f"{D.STASH_BASE}/scene/7/vtt/thumbs"] = FakeResp(VTT.encode())
        body = self.c.get(f"/vtt/7?token={TOKEN}").get_data(as_text=True)
        self.assertIn(f"/sprite/7?token={TOKEN}#xywh=0,0,160,90", body)

    def test_sprite_proxied(self):
        self.answers[f"{D.STASH_BASE}/scene/7/vtt/sprite"] = FakeResp(
            SPRITE, headers={"Content-Type": "image/jpeg", "Set-Cookie": "x=1"})
        r = self.c.get(f"/sprite/7?token={TOKEN}")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data, SPRITE)
        self.assertEqual(r.headers["Content-Type"], "image/jpeg")
        self.assertNotIn("Set-Cookie", r.headers)

    def test_not_generated_is_bare_404(self):
        for path in ("/vtt/7", "/sprite/7"):
            r = self.c.get(path, headers=self.h())
            self.assertEqual(r.status_code, 404)
            self.assertEqual(r.data, b"")

    def test_non_vtt_answer_is_404(self):
        self.answers[f"{D.STASH_BASE}/scene/7/vtt/thumbs"] = FakeResp(b"<html>stash</html>")
        self.assertEqual(self.c.get("/vtt/7", headers=self.h()).status_code, 404)

    def test_stash_error_is_502(self):
        self.answers[f"{D.STASH_BASE}/scene/7/vtt/sprite"] = FakeResp(b"", 500)
        self.assertEqual(self.c.get("/sprite/7", headers=self.h()).status_code, 502)

    def test_bad_scene_id_never_reaches_stash(self):
        self.assertEqual(self.c.get("/sprite/7..", headers=self.h()).status_code, 404)
        self.assertEqual(self.urls, [])


if __name__ == "__main__":
    unittest.main()
