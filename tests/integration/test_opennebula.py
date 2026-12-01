"""What only the OpenNebula stack has to show: its cloud, and the VMs that stand in for real ones.

Its cloud has to take a client on this host, and its VMs have to do with a start script what a
real cloud's VMs do.

The VMs are played by the stack (``_images/opennebula/vm-runner.py``). These tests check that
the stand-in runs a start script as OpenNebula's contextualization does, lets it report through
OneGate, and powers the VM off when the script asks: the cloud backend relies on all three.
Everything else is the shared suite.
"""

from __future__ import annotations

import base64
import time
import xml.etree.ElementTree as ET
import xmlrpc.client
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytestmark = [pytest.mark.cloud, pytest.mark.opennebula]

POWEROFF = "8"  # STATE


@pytest.fixture
def api(client_config: dict[str, Any]) -> xmlrpc.client.ServerProxy:
    """The cloud's XML-RPC API, at the stack's own endpoint."""
    return xmlrpc.client.ServerProxy(client_config["backend"]["endpoint"])


@pytest.fixture
def session(client_config: dict[str, Any], stack_dir: Path) -> str:
    """The session string OpenNebula takes from a user: ``user:password``."""
    folder = stack_dir / client_config["credentials"]["path"]
    try:
        key = (folder / "key").read_text().strip()
        secret = (folder / "secret").read_text().strip()
    except FileNotFoundError as exc:
        pytest.fail(f"{exc.filename} is missing: is the stack up?")
    return f"{key}:{secret}"


def parse(document: str) -> ET.Element:
    """Read one of the API's XML documents."""
    # From the stack's own API; expat limits entity expansion (2.4 and later).
    return ET.fromstring(document)  # noqa: S314


def call(api: xmlrpc.client.ServerProxy, method: str, *args: Any) -> Any:
    """Call one API method; OpenNebula answers ``[ok, value or message, error code, ...]``."""
    ok, value, *_ = getattr(api, method)(*args)
    assert ok, value
    return value


@pytest.fixture
def started(api: xmlrpc.client.ServerProxy, session: str) -> Iterator[list[int]]:
    """Collect the VMs a test starts, and destroy them afterwards."""
    vms: list[int] = []
    yield vms
    for vm in vms:
        api.one.vm.action(session, "terminate-hard", vm)


def test_the_stack_key_lets_this_host_in(api: xmlrpc.client.ServerProxy, session: str):
    user = parse(call(api, "one.user.info", session, -1))
    assert user.findtext("NAME") == session.split(":")[0]


def test_a_wrong_secret_is_refused(api: xmlrpc.client.ServerProxy, session: str):
    ok, message, *_ = api.one.user.info(session.split(":")[0] + ":wrong", -1)
    assert not ok
    assert "authenticated" in message


def test_a_vm_runs_its_start_script_reports_and_powers_off(
    api: xmlrpc.client.ServerProxy,
    session: str,
    client_config: dict[str, Any],
    started: list[int],
):
    script = b"""#!/bin/sh
token=$(cat token.txt)
curl -sf -m 30 -X PUT "$ONEGATE_ENDPOINT/vm" -H "X-ONEGATE-TOKEN: $token" \\
    -H "X-ONEGATE-VMID: $VMID" -d "REPORTED=vm$VMID"
poweroff
"""
    flavor = client_config["backend"]["vm_flavor"].removeprefix("name:")
    templates = parse(call(api, "one.templatepool.info", session, -2, -1, -1))
    template = next(
        int(t.findtext("ID", "")) for t in templates if t.findtext("NAME") == flavor
    )
    context = (
        f'CONTEXT = [ TOKEN = "YES", '
        f'START_SCRIPT_BASE64 = "{base64.b64encode(script).decode()}" ]'
    )
    vm = call(
        api,
        "one.template.instantiate",
        session,
        template,
        "smoke",
        False,
        context,
        False,
    )
    started.append(vm)

    deadline = time.monotonic() + 120
    while (info := parse(call(api, "one.vm.info", session, vm))).findtext(
        "STATE"
    ) != POWEROFF:
        assert time.monotonic() < deadline, f"VM {vm} never powered off"
        time.sleep(1)
    assert info.findtext("USER_TEMPLATE/REPORTED") == f"vm{vm}"
