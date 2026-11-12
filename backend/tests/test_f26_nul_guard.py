"""F-26: a NUL character in a request never reaches a route (PostgreSQL refuses it in a string with a 500)."""
import asyncio
import unittest

import httpx
from fastapi import FastAPI, Request

from backend.middleware.nul_guard import MAX_BODY, NulGuard, strip_nul


def make_app():
    app = FastAPI()
    app.add_middleware(NulGuard)

    @app.post("/echo")
    async def echo(request: Request):
        data = await request.json()
        return {"json": data, "length": request.headers.get("content-length"), "actual": len(await request.body())}

    @app.post("/raw")
    async def raw(request: Request):
        return {"body": (await request.body()).decode("latin-1")}

    @app.get("/p/{name}")
    async def p(name: str):
        return {"name": name}

    @app.get("/q")
    async def q(q: str = "", other: str = ""):
        return {"q": q, "other": other}
    return app


def call(method, url, **kw):
    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=make_app()), base_url="http://t") as client:
            return await client.request(method, url, **kw)
    return asyncio.run(go())


class NulGuardTests(unittest.TestCase):
    def test_a_nul_in_a_json_string_is_dropped_keys_and_nested_values_included(self):
        body = '{"reason": "Zq\\u0000 ok", "n": 3, "list": ["a\\u0000b", {"k\\u0000ey": "v\\u0000"}], "none": null, "t": true}'
        r = call("POST", "/echo", content=body, headers={"content-type": "application/json"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["json"], {"reason": "Zq ok", "n": 3, "list": ["ab", {"key": "v"}], "none": None, "t": True})
        self.assertEqual(r.json()["length"], str(r.json()["actual"]))               # the length the route is told is the one it reads

    def test_a_backslash_u0000_typed_as_text_is_not_a_nul(self):
        body = r'{"reason": "the text \\u0000 stays"}'                    # JSON for: the text \u0000 stays (a backslash, then u0000)
        r = call("POST", "/echo", content=body, headers={"content-type": "application/json"})
        self.assertEqual(r.json()["json"], {"reason": "the text \\u0000 stays"})

    def test_a_body_without_a_nul_is_passed_on_byte_for_byte(self):
        body = '{"a":  "ü  ö", "b": [1, 2]}'                             # spacing and escapes of the client stay
        r = call("POST", "/raw", content=body.encode(), headers={"content-type": "application/json"})
        self.assertEqual(r.json()["body"].encode("latin-1").decode("utf-8"), body)

    def test_other_content_types_and_bodies_that_are_not_json_pass_through(self):
        r = call("POST", "/raw", content=b"x\\u0000y", headers={"content-type": "text/plain"})
        self.assertEqual(r.json()["body"], "x\\u0000y")
        r = call("POST", "/raw", content=b'{"a": "\\u0000" broken', headers={"content-type": "application/json"})
        self.assertEqual(r.json()["body"], '{"a": "\\u0000" broken')           # not valid JSON: the route decides

    def test_a_body_over_the_limit_is_not_read(self):
        big = '{"pad": "' + "x" * MAX_BODY + '", "r": "a\\u0000b"}'
        r = call("POST", "/raw", content=big.encode(), headers={"content-type": "application/json"})
        self.assertIn("a\\u0000b", r.json()["body"])

    def test_a_nul_in_the_query_string_is_dropped_a_literal_percent_00_is_not(self):
        self.assertEqual(call("GET", "/q?q=Zq%00an&other=x").json(), {"q": "Zqan", "other": "x"})
        self.assertEqual(call("GET", "/q?q=%00%00").json(), {"q": "", "other": ""})
        self.assertEqual(call("GET", "/q?q=100%2500").json()["q"], "100%00")   # an encoded percent sign followed by 00

    def test_a_nul_in_a_path_parameter_is_dropped(self):
        self.assertEqual(call("GET", "/p/ab%00cd").json(), {"name": "abcd"})
        self.assertEqual(call("GET", "/p/ab%2500cd").json(), {"name": "ab%00cd"})

    def test_strip_nul(self):
        self.assertEqual(strip_nul({"a\x00": ["\x00x", 1, None]}), {"a": ["x", 1, None]})

    def test_the_app_has_the_guard(self):
        from backend import main
        self.assertIn(NulGuard, [m.cls for m in main.app.user_middleware])


if __name__ == "__main__":
    unittest.main()
