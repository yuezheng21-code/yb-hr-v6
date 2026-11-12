"""F-26: a NUL character (U+0000) is never real text in a request, and PostgreSQL refuses it in a string (the driver raises, the
caller gets a 500). Two layers:

* this middleware drops it from the path, the query string and every string of a JSON body before anything reads them, so a route
  and its checks work with clean text;
* database.install_nul_filter drops it from every string bound to a statement, whatever way it came in — form and multipart
  fields, names of uploaded files, cells of an imported file, a mail from outside, a body of unknown length (chunked), a body
  over MAX_BODY, a JSON body in a charset other than UTF-8.

A pure ASGI middleware, the outermost one (also in front of the start-up gate, which looks at the path): the body of a JSON
request up to MAX_BODY bytes is read once (and only looked at when the text for a NUL escape is in it), everything else passes
through untouched."""
import json
from email.message import Message

from backend.nul import strip_nul   # noqa: F401 — also importable from here

MAX_BODY = 2_000_000   # bytes of a JSON body that are read and looked at; a bigger one goes through as it is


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
        if b"\\u0000" in body:
            try:
                # ASCII output (the escapes of non-ASCII text come back as they were): a lone surrogate in the document cannot
                # break the encoding, and the NUL is dropped all the same
                body = json.dumps(strip_nul(json.loads(body))).encode("ascii")
            except (ValueError, RecursionError):
                pass   # not JSON after all (or nested beyond reason): the route answers with its own 422
            else:
                scope = {**scope, "headers": [(k, str(len(body)).encode() if k == b"content-length" else v) for k, v in scope["headers"]]}
        sent = False

        async def replay():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        return await self.app(scope, replay, send)
