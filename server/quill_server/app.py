"""FastAPI app factory: API, MCP, bot page and the static web UI."""

from __future__ import annotations

import hashlib
import logging
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator
from urllib.parse import urlsplit

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.staticfiles import StaticFiles
from starlette.requests import HTTPConnection
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .api import admin, bot, granola, imports, live, meetings, openai_compat, settings, system
from .api.deps import bearer_token
from .auth import COOKIE_NAME
from .config import Config
from .errors import ApiError
from .mcp_server import McpGate, build_mcp, mcp_http_app
from .state import AppState

log = logging.getLogger("quill.app")

VERSION = "0.3.0"
# Request paths that belong to the API; they must 404 as JSON, never fall back to the UI shell.
API_PREFIXES = ("api", "v1", "mcp", "bot", "health", "openapi.json", "docs", "redoc")
GRANOLA_PREFIXES = ("/v1/notes", "/v1/folders", "/v1/spaces", "/v1/webhook-endpoints")
_STATUS_CODES = {
    400: "bad_request", 401: "unauthorized", 403: "forbidden", 404: "not_found",
    405: "method_not_allowed", 409: "conflict", 413: "payload_too_large", 422: "validation_error",
}  # fmt: skip


# uvicorn logs every request line with its query string. The bot page and the live socket carry
# ?internal=<token>, API clients may pass ?token=<key>, and a share link's token is in its path.
_URL_SECRET = re.compile(
    r'(?<=[?&]internal=)[^&\s"]+|(?<=[?&]token=)[^&\s"]+|(?<=/api/v1/public/shares/)[^/?\s"]+'
)


class RedactUrlSecrets(logging.Filter):
    """Replace tokens in logged request addresses, so a copied log line is not a credential."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(_URL_SECRET.sub("***", a) if isinstance(a, str) else a for a in record.args)
        return True


def redact_request_logs() -> None:
    for name in ("uvicorn.access", "uvicorn.error"):  # HTTP request lines; WebSocket handshakes
        logger = logging.getLogger(name)
        if not any(isinstance(f, RedactUrlSecrets) for f in logger.filters):
            logger.addFilter(RedactUrlSecrets())


def error_response(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


def web_security_headers(jitsi_domains: tuple[str, ...]) -> dict[str, str]:
    """Headers for the web UI. Scripts and frames load from this server and the allowed Jitsi servers only."""
    jitsi = "".join(f" https://{d}" for d in jitsi_domains)
    csp = "; ".join((
        "default-src 'self'",
        f"script-src 'self'{jitsi}",
        f"frame-src 'self'{jitsi}",
        "style-src 'self' 'unsafe-inline'",  # the UI sets a few sizes with style attributes
        "img-src 'self' data: blob:",
        "media-src 'self' blob:",
        "connect-src 'self' ws: wss:",  # older browsers do not match 'self' for WebSocket
        "worker-src 'self' blob:",
        "object-src 'none'",
        "base-uri 'self'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    ))  # fmt: skip
    return {
        "Content-Security-Policy": csp,
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "no-referrer",
    }


def same_origin(request: HTTPConnection, public_url: str) -> bool:
    site = request.headers.get('sec-fetch-site')
    if site is not None:
        return site in ('same-origin', 'none')
    origin = request.headers.get('origin')
    if origin is None:
        return True
    # Only the configured public URL can cover a rewritten Host.
    public = urlsplit(public_url)
    if public.netloc and origin == f'{public.scheme}://{public.netloc}':
        return True

    # TLS can end at the proxy. A forwarded scheme can narrow the match,
    # but can never make an HTTP page acceptable over HTTPS/WSS.
    scheme, _, authority = origin.lower().partition('://')
    secure = request.scope.get('scheme') in ('https', 'wss')
    forwarded = request.headers.get('x-forwarded-proto')
    if scheme == 'https' and (secure or forwarded != 'http'):
        default = ':443'
    elif scheme == 'http' and not secure and forwarded != 'https':
        default = ':80'
    else:
        return False

    # Host is browser-facing: only the browser scheme's default can be omitted.
    host = request.headers.get('host', '').lower()
    if not host:
        return False
    if ':' not in host or host.endswith(']'):  # hostname or bracketed IPv6 without a port
        return authority in (host, host + default)
    return authority in (host, host.removesuffix(default))


class BrowserBoundary:
    def __init__(self, app: ASGIApp, state: AppState):
        self.app, self.state = app, state

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        socket = scope['type'] == 'websocket'
        changing = socket or (scope['type'] == 'http' and scope['method'] not in ('GET', 'HEAD', 'OPTIONS'))
        if changing:
            request = HTTPConnection(scope)
            if not same_origin(request, self.state.config.public_url):
                token = bearer_token(request)
                if socket:
                    token = request.query_params.get('token') or token
                if not self.state.auth.check_token(token):
                    if socket:
                        # A pre-upgrade refusal reaches browser JS as 1006, just
                        # like a network drop. For PCM v2 return only a close
                        # frame. Never dispatch, inspect cookies or read audio.
                        if live.PCM_V2 in scope.get('subprotocols', []):
                            if (await receive())['type'] != 'websocket.connect':
                                return
                            await send({'type': 'websocket.accept', 'subprotocol': live.PCM_V2})
                        await send({'type': 'websocket.close', 'code': 4403})
                    else:
                        await error_response(403, 'forbidden', 'Open Quill to make changes.')(scope, receive, send)
                    return
        if scope['type'] != 'http' or not scope['path'].startswith('/api/v1/') or scope['path'] in (
            '/api/v1/auth/login', '/api/v1/auth/logout',
        ):
            return await self.app(scope, receive, send)
        request = HTTPConnection(scope)

        async def renew(message: Message) -> None:
            if (message['type'] == 'http.response.start' and 200 <= message['status'] < 300
                    and not bearer_token(request) and same_origin(request, self.state.config.public_url)):
                session = self.state.auth.session(request.cookies.get(COOKIE_NAME))
                if session and (session.cookie_age >= 86400 or getattr(request.state, 'recording_start', False)):
                    cookie = Response()
                    system.set_session(request, cookie, self.state.auth.issue_cookie(session))
                    message['headers'] = [*message.get('headers', []), (b'set-cookie', cookie.headers['set-cookie'].encode())]
            await send(message)

        await self.app(scope, receive, renew)


class SpaFiles(StaticFiles):
    """Static files with ``index.html`` for unknown UI routes (client-side routing)."""

    def __init__(self, *args, headers: dict[str, str] | None = None, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._headers = headers or {}

    async def get_response(self, path: str, scope: Scope):
        response = await self._file_response(path, scope)
        response.headers.update(self._headers)
        return response

    async def _file_response(self, path: str, scope: Scope):
        if path.split("/", 1)[0] == "dev":  # web/dev holds developer tooling, never user-facing
            raise StarletteHTTPException(404)
        try:
            return await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            first = path.split("/", 1)[0]
            last = path.rsplit("/", 1)[-1]
            if exc.status_code != 404 or first in API_PREFIXES or "." in last:
                raise
            return await super().get_response("index.html", scope)


def _web_dir(config: Config) -> Path | None:
    candidate = config.web_dir or Path(__file__).resolve().parent.parent / "web"
    return candidate if (candidate / "index.html").is_file() else None


def create_app(config: Config | None = None, state: AppState | None = None) -> FastAPI:
    state = state or AppState.create(config or Config.from_env())
    redact_request_logs()
    mcp, _ = build_mcp(state)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await state.start()
        try:
            async with mcp.session_manager.run():
                yield
        finally:
            await state.stop()

    app = FastAPI(title="Quill", version=VERSION, lifespan=lifespan)
    app.state.quill = state
    app.add_middleware(BrowserBoundary, state=state)
    app.state.config = state.config  # read by the bot page router

    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError) -> JSONResponse:
        return error_response(exc.status, exc.code, exc.message)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        return error_response(exc.status_code, _STATUS_CODES.get(exc.status_code, "error"), str(exc.detail))

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        first = exc.errors()[0] if exc.errors() else {}
        where = ".".join(str(p) for p in first.get("loc", ()) if p != "body")
        message = f"{where}: {first.get('msg', 'invalid request')}" if where else str(first.get("msg", "invalid request"))
        # Granola documents 400 for malformed input; the native API uses 422.
        status = 400 if request.url.path.startswith(GRANOLA_PREFIXES) else 422
        return error_response(status, "bad_request" if status == 400 else "validation_error", message)

    web = _web_dir(state.config)
    files = None
    if web is not None:
        headers = web_security_headers(state.config.jitsi_domains)
        digest = hashlib.sha256()
        assets = {}
        for path in sorted(web.rglob('*')):
            relative = path.relative_to(web)
            if path.suffix not in ('.html', '.js', '.css') or 'dev' in relative.parts or path.is_symlink():
                continue
            data = path.read_bytes()
            digest.update(data)
            if relative.parts[0] in ('js', 'css') and path.suffix in ('.js', '.css'):
                assets[relative.as_posix()] = data
        headers['X-Quill-UI'] = digest.hexdigest()
        files = SpaFiles(directory=web, html=True, headers=headers)

        # Serve the small public modules already read for this UI revision.
        # Avoid a full API route scan and file thread-pool trips per import.
        async def asset(request: Request) -> Response:
            name = files.get_path(request.scope)
            if name not in assets or 'range' in request.headers:
                return await files.get_response(name, request.scope)
            mime = 'text/javascript' if name.endswith('.js') else 'text/css'
            response = Response(assets[name], media_type=mime, headers=headers)
            response.headers['ETag'] = f'"{headers["X-Quill-UI"]}"'
            if files.is_not_modified(response.headers, request.headers):
                return Response(status_code=304, headers={**headers, 'ETag': response.headers['ETag']})
            return response

        for prefix in ('js', 'css'):
            app.add_route(f'/{prefix}/{{asset:path}}', asset, methods=['GET', 'HEAD'])

    for module in (system, meetings, live, admin, imports, bot, openai_compat, granola, settings):
        app.include_router(module.router)
    for feature in state.feature_modules:
        router = getattr(feature, "router", None)
        if router is not None:
            app.include_router(router)
    app.add_route("/mcp", McpGate(mcp_http_app(mcp), state))

    try:
        from .bot.routes import router as bot_page_router

        app.include_router(bot_page_router)
    except ImportError as exc:
        log.info("bot page not available: %s", exc)

    if files is not None:
        app.mount("/", files, name="web")
        # The UI mount follows every API router. Build their lazy dependency
        # trees at startup, not on the event loop during the first page load.
        app.url_path_for('web', path='index.html')
    return app
