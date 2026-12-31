"""The generated launcher source must never let a config string inject code."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys

from conftest import make_pool, make_settings

from camoufox_connector.pool import _wait_port_free


def test_launcher_repr_quotes_proxy_and_stays_valid_python():
    pool = make_pool(n=1)
    # A malicious payload that would break out of a naive '{value}' wrapping and
    # execute code. We call the generator directly (bypassing Settings validation)
    # to prove the launcher itself is safe even if such a string reached it.
    payload = "http://x'); import os; os.system('PWNED'); ('"
    script = pool._generate_launcher_script(9222, payload)

    # 1) The generated source must be syntactically valid: the payload did NOT
    #    break out of its string literal.
    compile(script, "<launcher>", "exec")

    # 2) The payload is carried as a repr()-escaped string literal, not code.
    assert repr(payload) in script
    # The dangerous sequence never appears as bare, executable source.
    assert "; import os; os.system('PWNED')" not in script.replace(repr(payload), "")


def test_launcher_normal_proxy_is_present():
    pool = make_pool(n=1)
    script = pool._generate_launcher_script(9222, "http://user:pass@host:8080")
    assert "'server': 'http://host:8080'" in script
    assert "'username': 'user'" in script


def _run_launcher(tmp_path, *, client_humanize: bool, **settings) -> tuple[dict, str]:
    """Run the generated source against a stand-in ``camoufox`` package.

    Returns the options ``launch_server`` received, and stderr.
    """
    package = tmp_path / "camoufox"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "server.py").write_text(
        "import json\ndef launch_server(**options):\n    print(json.dumps(options))\n"
    )
    if client_humanize:
        (package / "humanize.py").write_text(
            "def driven_channels(humanize):\n    return ('mouse',) if humanize else ()\n"
        )
    pool = make_pool(make_settings(**settings), n=1)
    script = pool._generate_launcher_script(9333, "http://user:pass@host:8080")
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout), result.stderr


def test_launcher_passes_port_and_proxy_to_launch_server(tmp_path):
    options, stderr = _run_launcher(tmp_path, client_humanize=False)
    assert options["port"] == 9333
    assert options["proxy"] == {
        "server": "http://host:8080",
        "username": "user",
        "password": "pass",
    }
    assert options["humanize"] is True
    assert stderr == ""


def test_launcher_turns_humanize_off_where_the_server_refuses_it(tmp_path):
    options, stderr = _run_launcher(tmp_path, client_humanize=True)
    assert options["humanize"] is False
    assert stderr.startswith("camoufox-connector: humanize is off")


def test_launcher_is_quiet_when_humanize_is_already_off(tmp_path):
    options, stderr = _run_launcher(tmp_path, client_humanize=True, humanize=False)
    assert options["humanize"] is False
    assert stderr == ""


def test_stop_waits_for_the_listener_to_go():
    async def scenario():
        server = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        assert await _wait_port_free(port, timeout=0.3) is False
        server.close()
        await server.wait_closed()
        assert await _wait_port_free(port, timeout=5) is True

    asyncio.run(scenario())
