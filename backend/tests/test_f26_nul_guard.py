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
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, Field

from backend.middleware import nul_guard
from backend.middleware.nul_guard import (MAX_BODY, NulGuard, clean_text, drop_nul_escapes, fix_surrogate_escapes, is_json,
                                          strip_nul, strip_percent_00, validation_error_response)


class Named(BaseModel):
    name: str = Field(min_length=3)


def make_app(handler=True):
    app = FastAPI()
    if handler:
        app.add_exception_handler(RequestValidationError, validation_error_response)
    app.add_middleware(NulGuard)

    @app.post("/named")
    async def named(body: Named):
        return {"name": body.name}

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


def call(method, url, handler=True, **kw):
    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=make_app(handler), raise_app_exceptions=False), base_url="http://t") as client:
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

    def test_the_application_answers_a_422_with_the_cleaned_handler(self):
        from backend import main
        self.assertIs(main.app.exception_handlers[RequestValidationError], validation_error_response)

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


class LoneSurrogateTests(unittest.TestCase):
    """F-27: half an emoji (a JSON escape of a surrogate with no partner) cannot be encoded to UTF-8: the database driver and the
    422 answer fail with a 500. It becomes U+FFFD; a real pair (what clients that escape non-ASCII text send) stays."""

    def test_a_lone_surrogate_escape_becomes_the_replacement_character_and_a_pair_stays(self):
        cases = {
            b'"a\\ud83d"': b'"a\\ufffd"',
            b'"\\ud83d\\ude00"': b'"\\ud83d\\ude00"',
            b'"\\ude00\\ud83d"': b'"\\ufffd\\ufffd"',                    # reversed: both are alone
            b'"\\\\ud83d"': b'"\\\\ud83d"',                           # an escaped backslash and the text ud83d: no escape
            b'"\\ud83d\\\\ude00"': b'"\\ufffd\\\\ude00"',               # the second is typed text, so the first is alone
            b'"\\uD83D\\uDE00x\\uD800"': b'"\\uD83D\\uDE00x\\ufffd"',     # upper-case hex
            b'"\\ud83d\\u0041"': b'"\\ufffd\\u0041"',                      # a high one followed by an ordinary escape
            b'"\\ud83d \\ude00"': b'"\\ufffd \\ufffd"',                    # not adjacent: not a pair
            b'"\\u00e9\\ud7ff\\ue000"': b'"\\u00e9\\ud7ff\\ue000"',       # the neighbours of the surrogate range are characters
            b'"nothing"': b'"nothing"',
        }
        for body, want in cases.items():
            self.assertEqual(fix_surrogate_escapes(body), want, body)
            self.assertEqual(len(fix_surrogate_escapes(body)), len(body))
            json.loads(fix_surrogate_escapes(body))

    def test_it_agrees_with_a_parse_and_a_clean_over_random_documents(self):
        tokens = ["a", "\\\\", "\\u0000", "\\n", "é", "0", "\\\\\\\\", "\\ud83d\\ude00", "\\ud83d", "\\ude00", "\\uD800", "\\uDFFF",
                  "\\uD83D\\uDE00", "\\ud83dx", "\\\\ud83d", "x\\\\\\ude00", "\\\\\\ud83d", "\\ud83d\\ud83d", "\\ude00\\ude00", "\\udbff\\udfff"]
        rng = random.Random(27)
        checked = 0
        while checked < 20000:
            value = "".join(rng.choice(tokens) for _ in range(rng.randrange(0, 9)))
            key = "".join(rng.choice(tokens) for _ in range(rng.randrange(0, 3)))
            body = ('{"%s": ["%s", {"x": "%s"}], "k": 1}' % (key, value, value)).encode()
            if b"\\u0000" in body and any(h in body for h in (b"\\ud8", b"\\ud9", b"\\uD8", b"\\uD9", b"\\uda", b"\\udb", b"\\uDA", b"\\uDB")):
                continue                                                    # a NUL escape between the halves of a pair: the byte path joins them, a parse cannot
            self.assertEqual(json.loads(fix_surrogate_escapes(drop_nul_escapes(body))), clean_text(json.loads(body)), body)
            checked += 1

    def test_a_long_run_is_one_linear_pass(self):
        body = b'["' + b"\\ud83d" * 300000 + b'"]'
        self.assertEqual(fix_surrogate_escapes(body), b'["' + b"\\ufffd" * 300000 + b'"]')
        pairs = b'["' + b"\\ud83d\\ude00" * 150000 + b'"]'
        self.assertEqual(fix_surrogate_escapes(pairs), pairs)

    def test_the_guard_cleans_a_json_body_with_a_lone_surrogate_and_keeps_a_pair(self):
        r = call("POST", "/echo", content='{"a": "x\\ud83d y", "b": "\\ud83d\\ude00 ok"}', headers=JSON)
        self.assertEqual(r.json()["json"], {"a": "x\ufffd y", "b": "😀 ok"})
        self.assertEqual(r.json()["length"], str(r.json()["actual"]))
        r = call("POST", "/echo", content='{"a": "\\ud83d\\u0000", "n": 1}', headers=JSON)
        self.assertEqual(r.json()["json"], {"a": "\ufffd", "n": 1})                 # both kinds in one string

    def test_a_body_with_no_surrogate_escape_is_passed_on_byte_for_byte(self):
        body = '{"a":  "ü  \\ud7ff ö😀", "b": [1, 2]}'.encode()
        r = call("POST", "/raw", content=body, headers=JSON)
        self.assertEqual(r.json()["body"].encode("latin-1"), body)

    def test_a_body_that_is_not_json_is_left_alone(self):
        r = call("POST", "/raw", content=b'{"a": "\\ud83d" broken', headers=JSON)
        self.assertEqual(r.json()["body"], '{"a": "\\ud83d" broken')

    def test_the_422_answer_to_an_unread_body_does_not_fail_to_encode(self):
        async def chunks():
            yield b'{"name": "\\ud'
            yield b'83d"}'                                                           # chunked: the guard does not read it
        r = call("POST", "/named", content=chunks(), headers=JSON)
        self.assertEqual(r.status_code, 422)
        self.assertEqual(r.json()["detail"][0]["input"], "\ufffd")
        r = call("POST", "/named", handler=False, content=chunks(), headers=JSON)
        self.assertEqual(r.status_code, 500)                                         # what the default answer did

    def test_the_422_answer_to_a_body_the_guard_read_is_the_cleaned_one(self):
        r = call("POST", "/named", content='{"name": "\\ud83d"}', headers=JSON)
        self.assertEqual(r.status_code, 422)
        self.assertIn("\ufffd", r.json()["detail"][0]["input"])

    def test_clean_text(self):
        self.assertEqual(clean_text("a\x00b\ud83dc\ude00"), "ab\ufffdc\ufffd")
        self.assertEqual(clean_text(["a\ud800", ("\x00", {"k\udfff": "v"})]), ["a\ufffd", ("", {"k\ufffd": "v"})])
        for same in ("abc", "ü😀", ["a", ("b", 1)], {"k": ["v"]}, b"x\x00\xed\xa0\x80y", 3, None):
            self.assertIs(clean_text(same), same)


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

    def test_a_parser_that_gives_up_leaves_the_body_to_the_route_unchanged(self):
        body = b'{"a": "x\\u0000y"}'
        with mock.patch.object(nul_guard.json, "loads", side_effect=RecursionError):      # the branch of a parser that gives up
            _, reads = asgi(headers={"content-type": "application/json", "content-length": str(len(body))},
                            messages=[chunk(body)], reads=1)
        self.assertEqual(reads[0]["body"], body)

    def test_a_body_nested_deeper_than_any_parser_goes_is_left_to_the_route(self):
        body = b"[" * 400000 + b'"\\u0000"' + b"]" * 400000
        _, reads = asgi(headers={"content-type": "application/json", "content-length": str(len(body))}, messages=[chunk(body)], reads=1)
        self.assertEqual(reads[0]["body"], body)

    def test_a_utf16_body_is_not_rewritten_byte_by_byte(self):
        """Six bytes that spell \\u0000 are ordinary characters in UTF-16 ("畜〰〰"); the rewrite is for UTF-8 only."""
        for codec in ("utf-16-le", "utf-16-be", "utf-16"):
            for text in ('{"notes": "ab畜〰〰cd"}', '{"notes": "x封ぶ〰0y"}', '{"notes": "a\\u0000b"}'):
                body = text.encode(codec)
                self.assertEqual(json.loads(body), json.loads(text))
                _, reads = asgi(headers={"content-type": "application/json", "content-length": str(len(body))},
                                messages=[chunk(body)], reads=1)
                self.assertEqual(reads[0]["body"], body, (codec, text))
        body = '{"notes": "ab畜〰〰cd"}'.encode("utf-8")                    # the same characters in UTF-8 stay as well
        _, reads = asgi(headers={"content-type": "application/json", "content-length": str(len(body))}, messages=[chunk(body)], reads=1)
        self.assertEqual(reads[0]["body"], body)
        body = b"\xef\xbb\xbf" + b'{"notes": "a\\u0000b"}'                  # a UTF-8 body with a byte order mark is still cleaned
        _, reads = asgi(headers={"content-type": "application/json", "content-length": str(len(body))}, messages=[chunk(body)], reads=1)
        self.assertEqual(reads[0]["body"], b"\xef\xbb\xbf" + b'{"notes": "ab"}')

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
