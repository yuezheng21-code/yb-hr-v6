"""F-26: a NUL character (U+0000) is never real text in a request, and PostgreSQL refuses it in a string (the driver raises, the
caller gets a 500). Two layers:

* this middleware drops it from the path, the query string and every string of a JSON body before anything reads them, so a route
  and its checks work with clean text;
* database.install_nul_filter drops it from every string bound to a statement, whatever way it came in — form and multipart
  fields, names of uploaded files, cells of an imported file, a mail from outside, a body of unknown length (chunked), a body
  over MAX_BODY, a JSON body in a charset other than UTF-8; the working-time journal (time_audit.snapshot) is cleaned the same
  way, so it records what the column holds.

F-27: half an emoji (a lone surrogate: a JSON escape such as "\\ud83d" with no partner) cannot be encoded to UTF-8 either (the driver
and the 422 answer fail, a 500). In a JSON body it becomes the replacement character U+FFFD here (fix_surrogate_escapes; a real pair
stays), in every other place the database layer and the 422 handler (validation_error_response) do the same.

A pure ASGI middleware, the outermost one (also in front of the start-up gate, which looks at the path): the body of a JSON
request up to MAX_BODY bytes is read once (and only looked at when the text for a NUL escape is in it), everything else passes
through untouched.

What the second layer alone sees, the first does not: a route there reads the NUL text (a ``min_length`` or "reason required"
check passes a text made only of NULs, which is then stored as ''), the same input in a plain JSON request is cleaned first and
answers 422. Whitespace alone does the same on every request, no check gives a hand-built request a right it would not have
without it, and a browser sends none of these shapes; cleaning a multipart body would mean reading the files in it.
"""
import json
import re

import anyio
from email.message import Message

from backend.nul import clean_text, strip_nul   # noqa: F401 — also importable from here

MAX_BODY = 2_000_000   # bytes of a JSON body that are read and looked at; a bigger one goes through as it is
NUL_ESCAPE = b"\\u0000"   # the six characters \u0000 of a JSON string


def drop_nul_escapes(body: bytes) -> bytes:
    """The text of a JSON document without its ``\\u0000`` escapes, in one linear pass and without parsing it again. Backslashes
    pair up in a string: when an odd number of them stands before the ``u`` the last one starts the escape (a NUL, dropped),
    when an even number does, the last two are an escaped backslash and what follows is the typed text u0000 (kept). Everything
    else, spacing and the escapes of other characters included, is as the client sent it. Valid JSON stays valid: an escape
    is dropped whole, from inside a string."""
    parts = body.split(NUL_ESCAPE)
    out = bytearray(parts[0])
    run = len(parts[0]) - len(parts[0].rstrip(b"\\"))   # backslashes at the very end of what is built
    for part in parts[1:]:
        if run % 2:        # the backslash before it is itself escaped: the typed text \\u0000
            out += NUL_ESCAPE
        # else: with the backslash that starts the escape the run is odd, a real escape, dropped
        out += part
        run = len(part) - len(part.rstrip(b"\\"))   # even before a part (a kept escape ends in '0'; after a dropped one the run was even)
    return bytes(out)


# an escape of a surrogate code point (D800–DFFF) in the text of a JSON document, with the run of backslashes before its 'u'. Only a
# run of an ODD length is an escape, and the pattern says so by itself and is anchored at the START of the run (the look-behind): a
# pattern that may begin at every backslash of a long run is retried from each of them, which is quadratic (40 KB of backslashes
# held the event loop for 5 s, one unauthenticated request)
_SURROGATE_ESCAPE = re.compile(rb"(?<!\\)(\\(?:\\\\)*)u([dD][89a-fA-F][0-9a-fA-F]{2})")
_SURROGATE_HINT = re.compile(rb"\\u[dD][89a-fA-F]")


def fix_surrogate_escapes(body: bytes) -> bytes:
    """F-27: the text of a JSON document with every LONE surrogate escape replaced by ``\\ufffd`` (the replacement character) —
    a high surrogate escape that is not directly followed by a low one, and a low one with no high one before it. A pair
    (``\\ud83d\\ude00``, what clients that escape non-ASCII text send for an emoji) is one character and stays. Backslashes pair
    up as in drop_nul_escapes: only an odd run before the 'u' is an escape. Six bytes for six bytes: the length does not change,
    and valid JSON stays valid."""
    found = [m for m in _SURROGATE_ESCAPE.finditer(body) if len(m.group(1)) % 2 == 1]
    if not found:
        return body
    out, pos, i = bytearray(), 0, 0
    while i < len(found):
        m = found[i]
        nxt = found[i + 1] if i + 1 < len(found) else None
        high = m.group(2)[1:2] in b"89abAB"
        if high and nxt is not None and nxt.start() == m.end() and len(nxt.group(1)) == 1 and nxt.group(2)[1:2] in b"cdefCDEF":
            i += 2   # a pair
            continue
        out += body[pos:m.start()] + m.group(1)[:-1] + b"\\ufffd"
        pos = m.end()
        i += 1
    out += body[pos:]
    return bytes(out)


INLINE_REWRITE = 64 * 1024   # bodies up to this size are rewritten on the event loop (well under a millisecond)


def rewrite_json_body(body: bytes):
    """The body with NUL escapes dropped and lone surrogate escapes replaced, or None when it is not JSON (the route then
    answers with its own 422)."""
    try:
        json.loads(body)   # only a document that is JSON is rewritten; the parse costs a fraction of a walk over it
    except (ValueError, RecursionError):
        return None
    return fix_surrogate_escapes(drop_nul_escapes(body))


def strip_percent_00(query: bytes) -> bytes:
    """``query`` without every "%00" — also one that the removal itself forms ("%%0000" → "%00" → ""): a stack, so linear time
    even for a long run of '%' (a "%2500" is a literal "%00" and stays)."""
    out = bytearray()
    for b in query:
        out.append(b)
        if b == 0x30 and out.endswith(b"%00"):
            del out[-3:]
    return bytes(out)


def is_json(content_type: bytes) -> bool:
    """Does FastAPI read a body with this content type as JSON? Without the header, application/json and application/*+json."""
    if not content_type:
        return True
    message = Message()
    message["content-type"] = content_type.decode("latin-1")
    subtype = message.get_content_subtype()
    return message.get_content_maintype() == "application" and (subtype == "json" or subtype.endswith("+json"))


class NulGuard:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        query = scope.get("query_string") or b""
        if b"%00" in query:   # "%2500" is a literal "%00": the '%' there is followed by "25", so it does not match
            scope = {**scope, "query_string": strip_percent_00(query)}
        if "\x00" in (scope.get("path") or ""):   # a string path parameter ends up in a query as well
            scope = {**scope, "path": scope["path"].replace("\x00", ""), "raw_path": strip_percent_00(scope.get("raw_path") or b"")}
        headers = dict(scope.get("headers") or [])
        try:
            length = int(headers.get(b"content-length", b"-1"))
        except ValueError:
            length = -1
        if not (0 < length <= MAX_BODY and is_json(headers.get(b"content-type", b""))):
            return await self.app(scope, receive, send)
        chunks, more = [], True
        while more:
            message = await receive()
            if message["type"] != "http.request":   # the client went away
                return await self.app(scope, receive, send)
            chunks.append(message.get("body", b""))
            more = message.get("more_body", False)
        body = b"".join(chunks)
        # only a UTF-8 body is rewritten byte by byte: in UTF-16 / UTF-32 (which json.loads reads as well) the six bytes of the
        # escape can be ordinary characters ("畜〰〰"), and an escape is spelled in 16-bit units there, so none is found. Such a
        # body is left to the database layer, which takes the NULs out of the parsed text
        if (NUL_ESCAPE in body or _SURROGATE_HINT.search(body)) and json.detect_encoding(body) in ("utf-8", "utf-8-sig"):
            # the rewrite is a Python loop over every escape: a large body of escapes (2 MB of "\\ud83d" is 330,000 of them)
            # costs most of a second, so it runs in a worker thread and other requests are served meanwhile
            rewritten = rewrite_json_body(body) if len(body) <= INLINE_REWRITE else await anyio.to_thread.run_sync(rewrite_json_body, body)
            if rewritten is not None:
                body = rewritten
                scope = {**scope, "headers": [(k, str(len(body)).encode() if k == b"content-length" else v) for k, v in scope["headers"]]}
        sent = False

        async def replay():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        return await self.app(scope, replay, send)


def _safe_json_response():
    from starlette.responses import JSONResponse

    class SafeJSONResponse(JSONResponse):
        """F-27: a JSON answer that cannot be encoded to UTF-8 because it echoes half an emoji (a body the guard does not read: chunked,
        another charset, raw CESU-8 bytes; a stored text; an export cell) is cleaned and rendered again, instead of a 500 — also
        after the write it answers was committed. Costs nothing when the answer is fine."""

        def render(self, content) -> bytes:
            try:
                return super().render(content)
            except UnicodeEncodeError:
                return super().render(clean_text(content))
    return SafeJSONResponse


SafeJSONResponse = _safe_json_response()


async def http_exception_response(request, exc):
    """FastAPI's own answer for an HTTPException (``{"detail": …}``), rendered by SafeJSONResponse: a route that puts the text it
    was sent into the error message (``f"Invalid period format '{period}'"``) must not turn a 400 into a 500 for half an emoji."""
    from fastapi.utils import is_body_allowed_for_status_code
    from starlette.responses import Response
    headers = getattr(exc, "headers", None)
    if not is_body_allowed_for_status_code(exc.status_code):
        return Response(status_code=exc.status_code, headers=headers)
    return SafeJSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=headers)


async def validation_error_response(request, exc):
    """F-27: FastAPI's own 422 answer, with U+0000 and lone surrogates (half an emoji) taken out of the echoed input: a body the
    guard does not read (chunked, over the limit, another charset) can still carry one, and the answer would fail to encode — a
    500 instead of the 422 the caller should get."""
    from fastapi.encoders import jsonable_encoder
    from starlette.responses import JSONResponse
    return JSONResponse(status_code=422, content={"detail": clean_text(jsonable_encoder(exc.errors()))})
