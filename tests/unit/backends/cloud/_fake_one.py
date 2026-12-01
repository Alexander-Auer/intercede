"""A stand-in for oned's XML-RPC API: what the cloud backend asks, answered as OpenNebula does.

It serves on a local port, so the backend's own client talks to it over HTTP. A test sets the
VMs' states, and what goes wrong.
"""

from __future__ import annotations

import base64
import threading
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any
from xmlrpc.server import SimpleXMLRPCRequestHandler, SimpleXMLRPCServer

KEY, SECRET = "dirac", "s3cret"  # noqa: S105  (the fake's own)
NOT_AUTHENTICATED = [
    False,
    "[one.vm.info] User couldn't be authenticated, aborting call.",
    256,
]


@dataclass
class VM:
    state: str = "1"  # PENDING
    lcm: str = "0"
    exit_status: str | None = None


@dataclass
class FakeOne:
    """oned, as one user sees it."""

    templates: list[dict[str, Any]] = field(
        default_factory=lambda: [
            {
                "ID": "0",
                "NAME": "small",
                "VCPU": "2",
                "MEMORY": "2048",
                "CONTEXT": {
                    "SSH_PUBLIC_KEY": "ssh-ed25519 AAAA site",
                    "NETWORK": "YES",
                },
            }
        ]
    )
    images: list[dict[str, str]] = field(
        default_factory=lambda: [{"ID": "4", "NAME": "alma9"}]
    )
    networks: list[dict[str, str]] = field(
        default_factory=lambda: [{"ID": "7", "NAME": "public"}]
    )
    vms: dict[int, VM] = field(default_factory=dict)
    started: list[ET.Element] = field(
        default_factory=list
    )  # each instantiation's extra
    calls: list[str] = field(default_factory=list)
    actions: list[tuple[str, int]] = field(default_factory=list)  # each VM action taken
    # VMs whose actions oned refuses, with its message.
    unmovable: dict[int, str] = field(default_factory=dict)
    # Answer instantiation number n (from 0) with a failure, when it returns a message.
    refuse: Callable[[int, str], str | None] = lambda n, extra: None
    # Answer a method with this instead, e.g. broken XML.
    answers: dict[str, Any] = field(default_factory=dict)

    def scripts(self) -> list[str]:
        """The boot script each started VM was given."""
        return [
            base64.b64decode(extra.findtext("CONTEXT/START_SCRIPT_BASE64", "")).decode()
            for extra in self.started
        ]

    # -- the API -------------------------------------------------------------

    def _dispatch(self, method: str, params: tuple[Any, ...]) -> Any:
        self.calls.append(method)
        session, *arguments = params
        if session != f"{KEY}:{SECRET}":
            return NOT_AUTHENTICATED
        if method in self.answers:
            return self.answers[method]
        return getattr(self, method.replace(".", "_"))(*arguments)

    def one_templatepool_info(self, *_: Any) -> list[Any]:
        pool = ET.Element("VMTEMPLATE_POOL")
        for template in self.templates:
            element = ET.SubElement(pool, "VMTEMPLATE")
            ET.SubElement(element, "ID").text = template["ID"]
            ET.SubElement(element, "NAME").text = template["NAME"]
            body = ET.SubElement(element, "TEMPLATE")
            for name in ("VCPU", "MEMORY"):
                if name in template:
                    ET.SubElement(body, name).text = template[name]
            if "CONTEXT" in template:
                context = ET.SubElement(body, "CONTEXT")
                for key, value in template["CONTEXT"].items():
                    ET.SubElement(context, key).text = value
        return [True, ET.tostring(pool, encoding="unicode"), 0]

    def one_imagepool_info(self, *_: Any) -> list[Any]:
        return [True, _pool("IMAGE_POOL", "IMAGE", self.images), 0]

    def one_vnpool_info(self, *_: Any) -> list[Any]:
        return [True, _pool("VNET_POOL", "VNET", self.networks), 0]

    def one_template_instantiate(
        self, template: int, name: str, hold: bool, extra: str, persistent: bool
    ) -> list[Any]:
        if reason := self.refuse(len(self.started), extra):
            self.started.append(ET.Element("REFUSED"))
            return [False, reason, 16384]
        self.started.append(ET.fromstring(extra))  # noqa: S314  (written by the backend)
        vm = len(self.vms) + 100
        self.vms[vm] = VM()
        return [True, vm, 0]

    def one_vm_action(self, action: str, vm_id: int) -> list[Any]:
        if vm_id in self.unmovable:
            return [False, self.unmovable[vm_id], 2048]
        if vm_id not in self.vms:
            return [
                False,
                f"[one.vm.action] Error getting virtual machine [{vm_id}].",
                1024,
            ]
        self.actions.append((action, vm_id))
        self.vms[vm_id].state, self.vms[vm_id].lcm = "6", "0"  # DONE: destroyed
        return [True, vm_id, 0]

    def one_vmpool_infoset(self, ids: str, extended: bool) -> list[Any]:
        pool = ET.Element("VM_POOL")
        for vm_id in (int(i) for i in ids.split(",")):
            if (vm := self.vms.get(vm_id)) is None:
                continue  # unknown, or not this user's: left out, as oned does
            element = ET.SubElement(pool, "VM")
            ET.SubElement(element, "ID").text = str(vm_id)
            ET.SubElement(element, "STATE").text = vm.state
            ET.SubElement(element, "LCM_STATE").text = vm.lcm
            user = ET.SubElement(element, "USER_TEMPLATE")
            if vm.exit_status is not None:
                ET.SubElement(user, "INTERCEDE_EXIT_STATUS").text = vm.exit_status
        return [True, ET.tostring(pool, encoding="unicode"), 0]


def _pool(root: str, tag: str, items: list[dict[str, str]]) -> str:
    pool = ET.Element(root)
    for item in items:
        element = ET.SubElement(pool, tag)
        for key, value in item.items():
            ET.SubElement(element, key).text = value
    return ET.tostring(pool, encoding="unicode")


class _Quiet(SimpleXMLRPCRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass


@contextmanager
def serving(one: FakeOne) -> Iterator[str]:
    """Serve ``one`` on a local port; yield its endpoint."""
    server = SimpleXMLRPCServer(
        ("127.0.0.1", 0), requestHandler=_Quiet, logRequests=False, allow_none=True
    )
    server.register_instance(one)
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    )
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/RPC2"
    finally:
        server.shutdown()
        server.server_close()
