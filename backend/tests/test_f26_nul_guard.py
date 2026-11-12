"""F-26: a NUL character in a request never reaches a route (PostgreSQL refuses it in a string with a 500).

The middleware's part: the path, the query string and JSON bodies. What it leaves alone (forms, uploads, bodies of unknown length
or over the limit, other charsets) is the database layer's: test_f26_nul_database.py."""
import asyncio
import json
import random
import time
import unittest
from unittest import mock

import httpx
from fastapi import FastAPI, Request

from backend.middleware import nul_guard
from backend.middleware.nul_guard import MAX_BODY, NulGuard, drop_nul_escapes, is_json, strip_nul, strip_percent_00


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

    @app.post("/nul")
    async def nul(request: Request):
        return {"has_nul": "\x00" in (await request.json())["a"]}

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


JSON = {"content-type": "application/json"}


def padded(escape: str, size: int) -> bytes:
    """A JSON document of exactly ``size`` bytes with a NUL escape in a string."""
    head, tail = b'{"r": "a' + escape.encode() + b'b", "pad": "', b'"}'
    return head + b"x" * (size - len(head) - len(tail)) + tail


def asgi(*, headers, messages, path="/x", raw_path=None, query=b"", reads=1, after=None):
    """Drive the guard at the ASGI level, in front of an app that calls receive() ``reads`` times and records what it got. The
    server hands out ``messages`` one by one, then ``after`` (default: a marker of its own) for every further receive(). Returns
    (the scope the app was called with, what its receive() calls returned)."""
    queue, seen = list(messages), {}
    after = after or {"type": "http.request", "body": b"SERVER", "more_body": False}

    async def receive():
        return queue.pop(0) if queue else after

    async def inner(scope, recv, send):
        seen["scope"] = scope
        seen["reads"] = [await recv() for _ in range(reads)]

    async def send(_):
        pass
    scope = {"type": "http", "method": "POST", "path": path, "raw_path": raw_path if raw_path is not None else path.encode(),
             "query_string": query, "headers": [(k.encode(), v.encode()) for k, v in headers.items()]}
    asyncio.run(NulGuard(inner)(scope, receive, send))
    return seen["scope"], seen["reads"]


def chunk(body: bytes, more: bool = False):
    return {"type": "http.request", "body": body, "more_body": more}


class NulGuardTests(unittest.TestCase):
    def test_a_nul_in_a_json_string_is_dropped_keys_and_nested_values_included(self):
        body = '{"reason": "Zq\\u0000 ok", "n": 3, "list": ["a\\u0000b", {"k\\u0000ey": "v\\u0000"}], "none": null, "t": true}'
        r = call("POST", "/echo", content=body, headers=JSON)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["json"], {"reason": "Zq ok", "n": 3, "list": ["ab", {"key": "v"}], "none": None, "t": True})
        self.assertEqual(r.json()["length"], str(r.json()["actual"]))               # the length the route is told is the one it reads

    def test_every_nul_of_a_string_goes_not_only_the_first(self):
        r = call("POST", "/echo", content='{"a": "\\u0000x\\u0000\\u0000y\\u0000"}', headers=JSON)
        self.assertEqual(r.json()["json"], {"a": "xy"})

    def test_a_backslash_u0000_typed_as_text_is_not_a_nul(self):
        body = r'{"reason": "the text \\u0000 stays"}'                    # JSON for: the text \u0000 stays (a backslash, then u0000)
        r = call("POST", "/echo", content=body, headers=JSON)
        self.assertEqual(r.json()["json"], {"reason": "the text \\u0000 stays"})

    def test_a_body_without_a_nul_is_passed_on_byte_for_byte(self):
        body = '{"a":  "ü  ö", "b": [1, 2]}'                             # spacing and escapes of the client stay
        r = call("POST", "/raw", content=body.encode(), headers=JSON)
        self.assertEqual(r.json()["body"].encode("latin-1").decode("utf-8"), body)

    def test_unicode_survives_the_rewrite(self):
        r = call("POST", "/echo", content='{"a": "ü\\u0000漢字😀", "b": "\\ud83d\\ude00\\u0000"}'.encode(), headers=JSON)
        self.assertEqual(r.json()["json"], {"a": "ü漢字😀", "b": "😀"})

    def test_a_lone_surrogate_does_not_stop_the_nul_from_being_dropped(self):
        r = call("POST", "/nul", content='{"a": "cut \\ud83d here \\u0000"}', headers=JSON)
        self.assertEqual(r.json(), {"has_nul": False})

    def test_json_in_another_content_type_is_not_touched(self):
        for content_type in ("text/plain", "multipart/form-data; boundary=x", "application/x-www-form-urlencoded", "application/xml"):
            r = call("POST", "/raw", content=b'{"a": "\\u0000"}', headers={"content-type": content_type})
            self.assertEqual(r.json()["body"], '{"a": "\\u0000"}', content_type)
        r = call("POST", "/raw", content=b'{"a": "\\u0000" broken', headers=JSON)
        self.assertEqual(r.json()["body"], '{"a": "\\u0000" broken')           # not valid JSON: the route decides

    def test_the_content_types_fastapi_reads_as_json_are_all_guarded(self):
        for headers in ({"content-type": "Application/JSON"}, {"content-type": "application/json; charset=utf-8"},
                        {"content-type": "application/merge-patch+json"}, {}):    # no header: FastAPI reads the body as JSON too
            r = call("POST", "/nul", content=b'{"a": "\\u0000"}', headers=headers)
            self.assertEqual(r.json(), {"has_nul": False}, headers)
        self.assertTrue(is_json(b"") and is_json(b"application/problem+json") and is_json(b"APPLICATION/JSON"))
        self.assertFalse(is_json(b"text/json") or is_json(b"text/plain") or is_json(b"multipart/form-data") or is_json(b"application/jsonx"))

    def test_the_limit_is_inclusive(self):
        at, over = padded("\\u0000", MAX_BODY), padded("\\u0000", MAX_BODY + 1)
        self.assertEqual((len(at), len(over)), (MAX_BODY, MAX_BODY + 1))
        self.assertNotIn("\\u0000", call("POST", "/raw", content=at, headers=JSON).json()["body"])
        self.assertIn("\\u0000", call("POST", "/raw", content=over, headers=JSON).json()["body"])   # too big to be read: the database layer's

    def test_a_nul_in_the_query_string_is_dropped_a_literal_percent_00_is_not(self):
        self.assertEqual(call("GET", "/q?q=Zq%00an&other=x").json(), {"q": "Zqan", "other": "x"})
        self.assertEqual(call("GET", "/q?q=%00%00").json(), {"q": "", "other": ""})
        self.assertEqual(call("GET", "/q?q=100%2500").json()["q"], "100%00")   # an encoded percent sign followed by 00

    def test_a_percent_00_that_the_removal_itself_forms_is_dropped_too(self):
        self.assertEqual(call("GET", "/q?q=ab%%0000c").json()["q"], "abc")
        self.assertEqual(call("GET", "/q?q=%0%0000").json()["q"], "0")
        self.assertEqual(call("GET", "/q?q=%%%000000").json()["q"], "")
        self.assertEqual(strip_percent_00(b"q=ab%%0000c&r=%2500"), b"q=abc&r=%2500")

    def test_a_long_run_of_percent_signs_costs_linear_time(self):
        start = time.monotonic()
        self.assertEqual(strip_percent_00(b"%" * 60_000 + b"00" * 60_000), b"")
        self.assertLess(time.monotonic() - start, 1.0)

    def test_a_nul_in_a_path_parameter_is_dropped(self):
        self.assertEqual(call("GET", "/p/ab%00cd").json(), {"name": "abcd"})
        self.assertEqual(call("GET", "/p/ab%2500cd").json(), {"name": "ab%00cd"})

    def test_strip_nul(self):
        self.assertEqual(strip_nul({"a\x00": ["\x00x", 1, None]}), {"a": ["x", 1, None]})

    def test_the_guard_is_the_outermost_layer_so_the_start_up_gate_cannot_be_walked_around(self):
        from backend import main
        self.assertIs(main.app.user_middleware[0].cls, NulGuard)

        async def get(path):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://t") as client:
                return await client.get(path)
        with mock.patch.object(main, "_db_ready", False), mock.patch.object(main, "_db_failed", False):
            for path in ("/api/v1/employees", "/%00api/v1/employees", "/api%00/v1/employees", "/ap%00i/v1/employees"):
                r = asyncio.run(get(path))
                self.assertEqual((path, r.status_code, r.headers.get("retry-after")), (path, 503, "5"))


class DropNulEscapesTests(unittest.TestCase):
    """The rewrite works on the text of the document, not on a parse of it: an escape \\u0000 behind an even number of backslashes
    is an escaped backslash followed by the typed text u0000, not a NUL."""

    def test_an_escape_is_dropped_whatever_the_backslashes_before_it_say_only_when_it_is_one(self):
        cases = {
            b'"x\\u0000y"': b'"xy"',                         # \u0000: a NUL
            b'"x\\\\u0000y"': b'"x\\\\u0000y"',                 # \\u0000: an escaped backslash, then the text u0000
            b'"x\\\\\\u0000y"': b'"x\\\\y"',                   # \\\u0000: an escaped backslash, then a NUL
            b'"x\\\\\\\\u0000y"': b'"x\\\\\\\\u0000y"',           # four backslashes: two escaped backslashes, the text
            b'"\\u0000\\u0000"': b'""',
            b'"\\\\u0000\\u0000"': b'"\\\\u0000"',             # the text u0000 behind an escaped backslash stays, the NUL after it goes
            b'"\\u0000\\\\u0000"': b'"\\\\u0000"',
            b'"\\u0000u0000"': b'"u0000"',
            b'"no nul"': b'"no nul"',
        }
        for body, want in cases.items():
            self.assertEqual(drop_nul_escapes(body), want, body)
            json.loads(drop_nul_escapes(body))                 # and it is still a document

    def test_it_agrees_with_a_parse_and_a_strip_over_random_documents(self):
        tokens = ["a", "\\\\", "\\u0000", "u0000", "\\n", '\\"', "\\u00e9", "é", "0", "00", "\\\\\\\\", "\\u0000\\u0000",
                  "\\ud83d\\ude00", "/", "\\/", "\\\\u0000", "x\\\\\\u0000"]
        rng = random.Random(26)
        for _ in range(20000):
            value = "".join(rng.choice(tokens) for _ in range(rng.randrange(0, 10)))
            key = "".join(rng.choice(tokens) for _ in range(rng.randrange(0, 4)))
            body = ('{"%s": ["%s", {"x": "%s"}], "k": 1}' % (key, value, value)).encode()
            self.assertEqual(json.loads(drop_nul_escapes(body)), strip_nul(json.loads(body)), body)

    def test_a_long_run_of_escapes_and_of_backslashes_is_one_linear_pass(self):
        self.assertEqual(drop_nul_escapes(b'["' + b"\\u0000" * 300000 + b'"]'), b'[""]')
        typed = b'["' + b"\\\\u0000" * 100000 + b'"]'
        self.assertEqual(drop_nul_escapes(typed), typed)
        self.assertEqual(drop_nul_escapes(b'["' + b"\\\\" * 400000 + b"\\u0000" * 1000 + b'"]'), b'["' + b"\\\\" * 400000 + b'"]')

    def test_the_guard_does_not_walk_the_document(self):
        calls = []
        with mock.patch.object(nul_guard, "strip_nul", side_effect=lambda v: calls.append(v)):
            r = call("POST", "/echo", content='{"a": ["x\\u0000", [], {}], "b": 1}', headers=JSON)
        self.assertEqual((r.json()["json"], calls), ({"a": ["x", [], {}], "b": 1}, []))

    def test_spacing_and_other_escapes_of_a_body_with_a_nul_stay_as_sent(self):
        r = call("POST", "/raw", content=b'{ "a" :  "x\\u0000\\u00e9\\n",  "b":[1 , 2] }', headers=JSON)
        self.assertEqual(r.json()["body"], '{ "a" :  "x\\u00e9\\n",  "b":[1 , 2] }')


class NulGuardAsgiTests(unittest.TestCase):
    """The parts httpx cannot show: the messages of a body, the replay, a client that goes away, the raw path."""

    def test_a_body_of_several_messages_is_read_whole_and_replayed_once(self):
        parts = [b'{"a": "x\\u0000y", ', b'"b": [1, ', b'2]}']
        scope, reads = asgi(headers={"content-type": "application/json", "content-length": str(len(b"".join(parts)))},
                            messages=[chunk(parts[0], True), chunk(parts[1], True), chunk(parts[2])], reads=3)
        self.assertEqual(json.loads(reads[0]["body"]), {"a": "xy", "b": [1, 2]})
        self.assertFalse(reads[0]["more_body"])
        self.assertEqual([r["body"] for r in reads[1:]], [b"SERVER", b"SERVER"])      # after the replay: the server's own messages
        self.assertEqual(dict(scope["headers"])[b"content-length"], str(len(reads[0]["body"])).encode())

    def test_a_body_without_a_nul_is_replayed_as_it_was_sent(self):
        whole = b'{"a":   1}'
        _, reads = asgi(headers={"content-type": "application/json", "content-length": str(len(whole))},
                        messages=[chunk(whole[:4], True), chunk(whole[4:])], reads=2)
        self.assertEqual([r["body"] for r in reads], [whole, b"SERVER"])

    def test_a_client_that_goes_away_before_the_body_is_complete_is_the_apps_to_handle(self):
        gone = {"type": "http.disconnect"}
        _, reads = asgi(headers={"content-type": "application/json", "content-length": "40"}, messages=[chunk(b'{"a": "x\\u00', True), gone],
                        reads=1, after=gone)                                   # a server keeps answering "disconnected"
        self.assertEqual(reads[0], gone)

    def test_a_body_of_unknown_length_passes_through_for_the_database_layer(self):
        body = b'{"a": "x\\u0000y"}'
        _, reads = asgi(headers={"content-type": "application/json"}, messages=[chunk(body)], reads=2)      # no content-length (chunked)
        self.assertEqual([r["body"] for r in reads], [body, b"SERVER"])

    def test_an_empty_body_is_not_read(self):
        _, reads = asgi(headers={"content-type": "application/json", "content-length": "0"}, messages=[chunk(b"")], reads=1)
        self.assertEqual(reads[0]["body"], b"")

    def test_a_body_nested_beyond_reason_is_never_an_error_of_the_guard(self):
        body = b"[" * 6000 + b'"\\u0000"' + b"]" * 6000
        _, reads = asgi(headers={"content-type": "application/json", "content-length": str(len(body))}, messages=[chunk(body)], reads=1)
        # a parser that gives up (RecursionError, as older Pythons do) leaves it to the route; one that does not gets it cleaned
        self.assertIn(reads[0]["body"], (body, body.replace(b"\\u0000", b"")))

    def test_the_raw_path_loses_its_nul_too(self):
        scope, _ = asgi(headers={}, messages=[], path="/a\x00pi/x", raw_path=b"/a%00pi/x", query=b"q=1%00")
        self.assertEqual((scope["path"], scope["raw_path"], scope["query_string"]), ("/api/x", b"/api/x", b"q=1"))

    def test_other_scopes_are_not_touched(self):
        seen = []

        async def inner(scope, recv, send):
            seen.append(scope)
        scope = {"type": "websocket", "path": "/a\x00b", "headers": []}
        asyncio.run(NulGuard(inner)(scope, None, None))
        self.assertEqual(seen, [scope])


if __name__ == "__main__":
    unittest.main()
