"""Two pieces that wrap every request: security headers, and the upload size limit.

Written as plain ASGI so they also work on streamed responses such as the PDFs.
"""

from __future__ import annotations

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# Scripts only from this site, so injected script cannot run. Styles and fonts from this site
# and Google Fonts. The favicon is a data: image.
CONTENT_SECURITY_POLICY = "; ".join([
    "default-src 'self'",
    "script-src 'self'",
    "style-src 'self' https://fonts.googleapis.com",
    "font-src https://fonts.gstatic.com",
    "img-src 'self' data:",
    "connect-src 'self'",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
])

ALWAYS = {
    "Strict-Transport-Security": "max-age=31536000",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
}


class SecurityHeaders:
    """Adds the headers above. The policy goes on web pages only: on a PDF it would get in the way
    of the browser's own viewer, so PDFs get the other headers and no policy (and no sandbox)."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in ALWAYS.items():
                    headers[name] = value
                if headers.get("content-type", "").startswith("text/html"):
                    headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
            await send(message)

        await self.app(scope, receive, send_with_headers)


class TooBig(Exception):
    pass


class UploadSizeLimit:
    """Turns away an upload over max_bytes before it is saved.

    The Content-Length header is checked first. Because it can be missing or wrong, the body is
    also counted as it arrives, and reading stops once the limit is passed. Either way the visitor
    is sent to refuse_to.
    """

    def __init__(self, app: ASGIApp, path: str, max_bytes: int, refuse_to: str):
        self.app, self.path, self.max_bytes, self.refuse_to = app, path, max_bytes, refuse_to

    async def refuse(self, send: Send) -> None:
        await send({"type": "http.response.start", "status": 303,
                    "headers": [(b"location", self.refuse_to.encode()), (b"content-length", b"0"),
                                (b"connection", b"close")]})
        await send({"type": "http.response.body", "body": b""})

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "POST" or scope["path"] != self.path:
            await self.app(scope, receive, send)
            return

        length = Headers(scope=scope).get("content-length")
        if length is not None and (not length.isdigit() or int(length) > self.max_bytes):
            await self.refuse(send)
            return

        received, too_big, answered = 0, False, False

        async def counted_receive() -> Message:
            nonlocal received, too_big
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    too_big = True
                    raise TooBig
            return message

        async def guarded_send(message: Message) -> None:
            nonlocal answered
            if too_big:            # whatever the app made of the cut-off body, refuse instead
                if not answered:
                    answered = True
                    await self.refuse(send)
                return
            answered = answered or message["type"] == "http.response.start"
            await send(message)

        try:
            await self.app(scope, counted_receive, guarded_send)
        except TooBig:
            if not answered:
                await self.refuse(send)
