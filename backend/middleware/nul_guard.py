"""F-26: a NUL character (U+0000) is never real text in a request, and PostgreSQL refuses it in a string (the driver raises,
the caller gets a 500). It is dropped from the path, the query string and from every string of a JSON body before anything reads them.

A pure ASGI middleware: the body of a JSON request up to MAX_BODY bytes is read once (and only looked at when the text for a NUL
escape is in it), everything else — other content types, bigger bodies, uploads — passes through untouched."""
import json

MAX_BODY = 2_000_000   # bytes of a JSON body that are read and looked at; a bigger one goes through as it is


def strip_nul(value):
    """``value`` (a parsed JSON document) without U+0000 in any string, keys included."""
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, list):
        return [strip_nul(v) for v in value]
    if isinstance(value, dict):
        return {strip_nul(k): strip_nul(v) for k, v in value.items()}
    return value


class NulGuard:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        query = scope.get("query_string") or b""
        if b"%00" in query:   # "%2500" is a literal "%00": the '%' there is followed by "25", so it does not match
            scope = {**scope, "query_string": query.replace(b"%00", b"")}
        if "\x00" in (scope.get("path") or ""):   # a string path parameter ends up in a query as well
            scope = {**scope, "path": scope["path"].replace("\x00", ""), "raw_path": (scope.get("raw_path") or b"").replace(b"%00", b"")}
        headers = dict(scope.get("headers") or [])
        try:
            length = int(headers.get(b"content-length", b"-1"))
        except ValueError:
            length = -1
        if not (0 <= length <= MAX_BODY and headers.get(b"content-type", b"").lower().startswith(b"application/json")):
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
                body = json.dumps(strip_nul(json.loads(body)), ensure_ascii=False).encode("utf-8")
            except ValueError:
                pass   # not JSON after all: the route answers with its own 422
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
