"""F-26: a NUL character (U+0000) is never real text in a request, and PostgreSQL refuses it in a string (the driver raises, the
caller gets a 500). Two layers:

* this middleware drops it from the path, the query string and every string of a JSON body before anything reads them, so a route
  and its checks work with clean text;
* database.install_nul_filter drops it from every string bound to a statement, whatever way it came in — form and multipart
  fields, names of uploaded files, cells of an imported file, a mail from outside, a body of unknown length (chunked), a body
  over MAX_BODY, a JSON body in a charset other than UTF-8; the working-time journal (time_audit.snapshot) is cleaned the same
  way, so it records what the column holds.

A pure ASGI middleware, the outermost one (also in front of the start-up gate, which looks at the path): the body of a JSON
request up to MAX_BODY bytes is read once (and only looked at when the text for a NUL escape is in it), everything else passes
through untouched.

What the second layer alone sees, the first does not: a route there reads the NUL text (a ``min_length`` or "reason required"
check passes a text made only of NULs, which is then stored as ''), the same input in a plain JSON request is cleaned first and
answers 422. Whitespace alone does the same on every request, no check gives a hand-built request a right it would not have
without it, and a browser sends none of these shapes; cleaning a multipart body would mean reading the files in it.
"""
import json
from email.message import Message

from backend.nul import strip_nul   # noqa: F401 — also importable from here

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
        if NUL_ESCAPE in body:
            try:
                json.loads(body)   # only a document that is JSON is rewritten; the parse costs a fraction of a walk over it
            except (ValueError, RecursionError):
                pass   # not JSON after all (or nested beyond reason): the route answers with its own 422
            else:
                body = drop_nul_escapes(body)
                scope = {**scope, "headers": [(k, str(len(body)).encode() if k == b"content-length" else v) for k, v in scope["headers"]]}
        sent = False

        async def replay():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        return await self.app(scope, replay, send)
