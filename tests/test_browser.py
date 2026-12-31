"""Start real browsers, use them over their WebSocket endpoints, and stop them.

The other tests never launch a browser, so they pass even when none can start.
Needs ``camoufox fetch``. Runs only when CAMOUFOX_BROWSER_TESTS=1.
"""

from __future__ import annotations

import asyncio
import base64
import os
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from camoufox_connector.config import Settings
from camoufox_connector.pool import BrowserPool

pytestmark = pytest.mark.skipif(
    os.environ.get("CAMOUFOX_BROWSER_TESTS") != "1", reason="needs a real browser"
)

_AUTH = "Basic " + base64.b64encode(b"user:p@ss").decode()


class _Proxy(BaseHTTPRequestHandler):
    """An HTTP proxy that wants a login and answers every request itself."""

    def do_GET(self):
        ok = self.headers.get("Proxy-Authorization") == _AUTH
        body = b"<title>through the proxy</title>" if ok else b"login needed"
        self.send_response(200 if ok else 407)
        if not ok:
            self.send_header("Proxy-Authenticate", 'Basic realm="test"')
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_CONNECT(self):
        self.send_error(502)

    def log_message(self, *args):
        pass


@pytest.fixture
def proxy_url():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Proxy)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://user:p%40ss@127.0.0.1:{server.server_port}"
    server.shutdown()


def _free_ports(count: int) -> int:
    """The first of `count` consecutive free ports."""
    for start in range(20000 + os.getpid() % 5000, 30000, count):
        try:
            for port in range(start, start + count):
                with socket.create_server(("127.0.0.1", port)):
                    pass
            return start
        except OSError:
            continue
    raise RuntimeError("no free ports")


async def _title(endpoint: str, url: str) -> str:
    from playwright.async_api import async_playwright

    async with async_playwright() as playwright:
        browser = await playwright.firefox.connect(endpoint, timeout=30_000)
        try:
            page = await browser.new_page()
            await page.goto(url)
            return await page.title()
        finally:
            await browser.close()


async def _exercise(settings: Settings, url: str, expected: str) -> None:
    pool = BrowserPool(settings=settings)
    await pool.start()
    try:
        endpoints = pool.get_all_endpoints()
        size = settings.pool_size if settings.mode.value == "pool" else 1
        assert len(endpoints) == size, "not every browser started"
        for index, endpoint in enumerate(endpoints):
            assert f":{settings.get_ws_port(index)}/" in endpoint
            # Twice: a browser must survive its first client leaving.
            assert await _title(endpoint, url) == expected
            assert await _title(endpoint, url) == expected

        # A restart reuses the port, so the old server must be gone by then.
        for _ in range(3):
            assert await pool.restart_instance(0)
        restarted = pool.instances[0].ws_endpoint
        assert restarted and restarted != endpoints[0]
        assert await _title(restarted, url) == expected
    finally:
        await pool.stop()

    # Nothing may keep serving after a stop.
    for index in range(size):
        with pytest.raises(OSError):
            socket.create_connection(("localhost", settings.get_ws_port(index)), 1).close()


def test_single_browser():
    # Default settings, humanize included.
    settings = Settings(mode="single", ws_port_start=_free_ports(1))
    asyncio.run(_exercise(settings, "data:text/html,<title>hello</title>", "hello"))


def test_pool_through_a_proxy_with_a_login(proxy_url):
    settings = Settings(
        mode="pool", pool_size=2, ws_port_start=_free_ports(2), proxy=proxy_url, geoip=False
    )
    asyncio.run(_exercise(settings, "http://example.test/", "through the proxy"))
