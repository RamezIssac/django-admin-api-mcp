"""stdio transport: ``manage.py mcp_serve``. Imports the SDK."""

from __future__ import annotations

import contextlib

import anyio
from django.contrib.auth.models import AnonymousUser
from django.db import close_old_connections
from django.test import RequestFactory
from mcp.server.stdio import stdio_server

from ..auth import TokenAuthenticator
from ..errors import NotAuthenticated
from ..writes import capture_messages
from .server import build_server


class StdioRequestFactory:
    """Builds a fresh Django request per MCP message.

    With ``raw_token`` the token is looked up on every call, so revoking or expiring it takes
    effect immediately and its scopes apply. With ``user`` (development only) there is no token.
    """

    def __init__(self, mcp_site, *, raw_token: str | None = None, user=None):
        self.mcp_site = mcp_site
        self.raw_token = raw_token
        self.user = user
        self._factory = RequestFactory()

    def __call__(self):
        close_old_connections()  # long-running process: drop stale/broken DB connections
        request = self._factory.post("/mcp/", content_type="application/json")
        request.user = AnonymousUser()
        if self.raw_token is not None:  # the HTTP transport's token check, on every message
            request.META["HTTP_AUTHORIZATION"] = f"Bearer {self.raw_token}"
            with contextlib.suppress(NotAuthenticated):
                request.user = TokenAuthenticator().authenticate(request)
        elif self.user is not None:
            request.user = self.user
        capture_messages(request)  # admin code may call messages.* even on reads
        return self.mcp_site.prepare_request(request)


def serve(mcp_site, request_factory) -> None:
    """Serve ``mcp_site`` on stdin/stdout until the client disconnects."""
    server = build_server(mcp_site, request_factory, instructions=mcp_site.get_instructions(request_factory()))

    async def main():
        async with stdio_server() as (read_stream, write_stream):
            await server.run(read_stream, write_stream, server.create_initialization_options())

    anyio.run(main)
