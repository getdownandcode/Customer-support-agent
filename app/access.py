import base64
import binascii
from hmac import compare_digest

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app.config import get_settings


class DemoAccess:
    """A shared deployment password, not customer identity or a user account system."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        settings = get_settings()
        if scope["type"] != "http" or not settings.vercel or scope["path"] == "/health":
            await self.app(scope, receive, send)
            return
        secret = settings.demo_access_password.get_secret_value()
        if len(secret) < 16:
            await JSONResponse(
                {"detail": "Demo access is not configured."},
                503,
                headers={"Cache-Control": "no-store"},
            )(scope, receive, send)
            return

        scheme, _, encoded = Headers(scope=scope).get("authorization", "").partition(" ")
        username, password = "", ""
        if scheme.lower() == "basic":
            try:
                decoded = base64.b64decode(encoded, validate=True).decode("utf-8")
                username, _, password = decoded.partition(":")
            except (ValueError, binascii.Error, UnicodeDecodeError):
                pass
        valid_user = compare_digest(username.encode(), b"quickbite")
        valid_password = compare_digest(password.encode(), secret.encode())
        if not (valid_user and valid_password):
            await JSONResponse(
                {"detail": "Demo access requires a username and password."},
                401,
                headers={
                    "WWW-Authenticate": 'Basic realm="QuickBite demo", charset="UTF-8"',
                    "Cache-Control": "no-store",
                },
            )(scope, receive, send)
            return
        await self.app(scope, receive, send)
