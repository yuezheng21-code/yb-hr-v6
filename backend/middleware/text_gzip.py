"""gzip for text answers only.

Starlette's GZipMiddleware compresses every answer above the minimum size, in the event loop. A stored PDF, picture or
video is compressed already: gzipping a 15 MB file takes about half a second, makes it no smaller, and holds up every
other request meanwhile. So only text (HTML, JS, CSS, JSON, CSV, XML, SVG) is compressed.

How: Starlette leaves an answer alone that already names a Content-Encoding. Below the gzip layer every non-text answer
is marked ``identity``; above it that mark is taken off again, so it never reaches the browser.
"""
from __future__ import annotations

from starlette.middleware.gzip import GZipMiddleware
from starlette.types import ASGIApp, Message, Receive, Scope, Send

_MARK = (b"content-encoding", b"identity")
_TEXT_TYPES = ("text/", "application/json", "application/javascript", "application/xml", "application/manifest+json",
               "application/x-ndjson", "image/svg+xml")


def compressible(content_type: str) -> bool:
    return content_type.strip().lower().startswith(_TEXT_TYPES)


class _MarkBinary:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def marked(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or [])
                names = {name.lower(): value for name, value in headers}
                if b"content-encoding" not in names and not compressible(names.get(b"content-type", b"").decode("latin-1")):
                    message = {**message, "headers": headers + [_MARK]}
            await send(message)

        await self.app(scope, receive, marked)


class TextGZipMiddleware:
    def __init__(self, app: ASGIApp, minimum_size: int = 1000, compresslevel: int = 6) -> None:
        self.gzip = GZipMiddleware(_MarkBinary(app), minimum_size=minimum_size, compresslevel=compresslevel)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.gzip(scope, receive, send)
            return

        async def unmarked(message: Message) -> None:
            if message["type"] == "http.response.start":
                message = {**message, "headers": [pair for pair in (message.get("headers") or [])
                                                  if (pair[0].lower(), pair[1]) != _MARK]}
            await send(message)

        await self.gzip(scope, receive, unmarked)
