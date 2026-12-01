"""OpenNebula, through oned's XML-RPC API and OneGate.

A VM is instantiated from the configured template (``vm_flavor``), with the configured image
as its disk (``vm_image``) and the configured networks (``vm_networks``). Its job goes in its
context as ``START_SCRIPT_BASE64``, which one-context, on every OpenNebula image, runs as root
at boot. An extra context given at instantiation replaces the template's, so the template's own
(an SSH key, the network setup) is sent back with the job added to it.

The VM reports its job's exit status through OneGate (``TOKEN = "YES"``) before it powers
itself off, as ``INTERCEDE_EXIT_STATUS`` in its user template. Whatever the VM's state, a
reported status is the job's: DONE or FAILED. A VM that powered off without reporting (OneGate
was out of its reach) reads DONE, as DIRAC's cloud CE reads every stopped VM: it finished,
whether its job succeeded is unknown. A VM destroyed before it reported reads ABORTED: killed.
A VM destroyed after it reported (purged) keeps reading as its job ended.

The API is the standard library's XML-RPC client, a client per call, in a thread: a call is
short, and nothing is shared between threads.
"""

from __future__ import annotations

import asyncio
import os
import ssl
import xml.etree.ElementTree as ET
import xmlrpc.client
from base64 import b64encode
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from intercede._backends.cloud.driver import Flavor, State
from intercede._backends.common import in_parallel
from intercede._backends.credentials import credential_requirements, get_credential
from intercede.auth.models import APIKey
from intercede.auth.protocols import CredentialProvider
from intercede.config import CloudConfig
from intercede.exceptions import (
    AuthenticationError,
    ConfigurationError,
    ResourceUnavailableError,
)
from intercede.models import JobID, JobStatus

# How long one API call may take before the cloud counts as unreachable.
TIMEOUT_S = 60

# How many VMs are destroyed at once: oned takes one per call.
PARALLEL_ACTIONS = 8

# oned's error codes (the third value of a failed answer).
_AUTHENTICATION = 0x0100

# The attribute a VM's boot script sets through OneGate.
EXIT_STATUS = "INTERCEDE_EXIT_STATUS"

# one-context runs the boot script from the context disk, which holds the VM's OneGate token
# and is unmounted once contextualization ends: the script keeps a copy of the token in its
# own directory ($work) first.
BOOT = """\
cp token.txt "$work/onegate-token" 2>/dev/null
"""

# Run by the boot script, in its own directory, with the job's exit status in $status.
# OneGate takes KEY=VALUE, without spaces.
REPORT = """\
if [ -n "${ONEGATE_ENDPOINT:-}" ] && [ -s onegate-token ]; then
    curl -s -m 60 --retry 5 -X PUT "$ONEGATE_ENDPOINT/vm" \\
        -H "X-ONEGATE-TOKEN: $(cat onegate-token)" -H "X-ONEGATE-VMID: $VMID" \\
        -d "INTERCEDE_EXIT_STATUS=$status" >/dev/null
fi
"""

# STATE, and LCM_STATE while ACTIVE (OpenNebula's VirtualMachine::VM_STATE, LCM_STATE).
_ACTIVE = "3"
_DONE = "6"
_STATES = {
    "0": JobStatus.WAITING,  # INIT
    "1": JobStatus.WAITING,  # PENDING: waiting for a host
    "2": JobStatus.WAITING,  # HOLD
    "4": JobStatus.WAITING,  # STOPPED: saved to disk by the site, may come back
    "5": JobStatus.WAITING,  # SUSPENDED
    "6": JobStatus.ABORTED,  # DONE: destroyed before its job reported
    "7": JobStatus.FAILED,  # FAILED (OpenNebula 4 and before)
    "8": JobStatus.DONE,  # POWEROFF: finished, without reporting how
    "9": JobStatus.WAITING,  # UNDEPLOYED
    "10": JobStatus.WAITING,  # CLONING
    "11": JobStatus.FAILED,  # CLONING_FAILURE
}
_BOOTING = frozenset({"0", "1", "2"})  # LCM_INIT, PROLOG, BOOT: the job has not started
_LCM_FAILURES = frozenset(
    {"36", "37", "38", "39", "40", "41", "42", "44", "46", "47", "48", "49", "50", "61"}
)


def vm_state(vm: ET.Element) -> State:
    """What one VM's ``<VM>`` document says of it."""
    return State(status=vm_status(vm), gone=vm.findtext("STATE") == _DONE)


def vm_status(vm: ET.Element) -> JobStatus:
    """The status of the job in one VM, from its ``<VM>`` document."""
    reported = vm.findtext(f"USER_TEMPLATE/{EXIT_STATUS}")
    if reported is not None:
        return JobStatus.DONE if reported.strip() == "0" else JobStatus.FAILED
    state = vm.findtext("STATE", "")
    if state != _ACTIVE:
        return _STATES.get(state, JobStatus.UNKNOWN)
    lcm = vm.findtext("LCM_STATE", "")
    if lcm in _BOOTING:
        return JobStatus.WAITING
    if lcm in _LCM_FAILURES:
        return JobStatus.FAILED
    return JobStatus.RUNNING  # running, migrating, or its host lost: the job may run on


@dataclass(frozen=True)
class _Lookup:
    """What the configuration names, as the cloud knows it."""

    template: int
    image: int
    networks: Sequence[int]
    context: Mapping[str, str]  # the template's own
    flavor: Flavor


class OpenNebula:
    """An OpenNebula cloud, as one user sees it."""

    boot = BOOT
    report = REPORT

    def __init__(self, settings: CloudConfig, credentials: CredentialProvider) -> None:
        """Check what the configuration asks of OpenNebula; no I/O.

        Raises:
            ConfigurationError: It asks for something OpenNebula does not have.
        """
        if settings.driver_options:
            raise ConfigurationError(
                f"driver_options {sorted(settings.driver_options)}: "
                "the opennebula driver takes none"
            )
        if settings.vm_ssh_key is not None:
            raise ConfigurationError(
                "vm_ssh_key: OpenNebula has no named key pairs; "
                "put the key in the template's context (SSH_PUBLIC_KEY)"
            )
        url = urlsplit(settings.endpoint)
        if url.scheme not in ("http", "https") or not url.hostname:
            raise ConfigurationError(
                "endpoint must be the URL of oned's XML-RPC API, "
                "e.g. 'https://one.example.org:2633/RPC2'"
            )
        self.resource = settings.endpoint
        self._settings = settings
        self._provider = credentials
        self._lookup: _Lookup | None = None
        self._looking_up = asyncio.Lock()

    def close(self) -> None:
        self._lookup = None

    # -- the driver seam ----------------------------------------------------

    async def flavor(self) -> Flavor:
        return (await self._looked_up()).flavor

    async def start(self, name: str, script: str) -> JobID:
        lookup = await self._looked_up()
        encoded = b64encode(script.encode()).decode()
        extra = ET.Element("TEMPLATE")
        ET.SubElement(ET.SubElement(extra, "DISK"), "IMAGE_ID").text = str(lookup.image)
        for network in lookup.networks:
            ET.SubElement(ET.SubElement(extra, "NIC"), "NETWORK_ID").text = str(network)
        context = ET.SubElement(extra, "CONTEXT")
        for key, value in {
            **lookup.context,
            "TOKEN": "YES",
            "START_SCRIPT_BASE64": encoded,
        }.items():
            ET.SubElement(context, key).text = value
        ok, value, code = await self._call(
            "one.template.instantiate",
            lookup.template,
            name,
            False,  # not on hold
            ET.tostring(extra, encoding="unicode"),
            False,  # not persistent
        )
        if not ok:
            # oned's messages name what failed, not the context; a context that came back
            # anyway is cut out, since it holds the copy's secrets.
            reason = str(value).replace(encoded, "<the VM's context>")
            raise ResourceUnavailableError(
                f"{self.resource} did not start a VM: {reason}"
            )
        return JobID(str(value))

    async def states(self, ids: Sequence[JobID]) -> Mapping[JobID, State]:
        if not ids:
            return {}
        # One call for every VM asked about; those the user may not see are left out.
        ok, value, _ = await self._call("one.vmpool.infoset", ",".join(ids), True)
        if not ok:
            raise ResourceUnavailableError(
                f"{self.resource} did not list the VMs: {value}"
            )
        return {
            JobID(vm.findtext("ID", "")): vm_state(vm)
            for vm in _parse(value, self.resource).findall("VM")
        }

    async def destroy(self, ids: Sequence[JobID]) -> Mapping[JobID, str | None]:
        async def one(vm: JobID) -> str | None:
            # Hard: a VM being destroyed has nothing left to shut down cleanly for. oned takes
            # it in every state, also from a VM destroyed already.
            ok, value, _ = await self._call("one.vm.action", "terminate-hard", int(vm))
            return None if ok else str(value)

        reasons = await in_parallel((one(vm) for vm in ids), PARALLEL_ACTIONS)
        return dict(zip(ids, reasons, strict=True))

    # -- what the configuration names -------------------------------------

    async def _looked_up(self) -> _Lookup:
        async with self._looking_up:
            if self._lookup is None:
                self._lookup = await self._look_up()
            return self._lookup

    async def _look_up(self) -> _Lookup:
        settings = self._settings
        template = self._pick(
            await self._pool("one.templatepool.info"),
            "VMTEMPLATE",
            "vm_flavor",
            settings.vm_flavor,
        )
        image = self._pick(
            await self._pool("one.imagepool.info"),
            "IMAGE",
            "vm_image",
            settings.vm_image,
        )
        networks = []
        if settings.vm_networks:
            pool = await self._pool("one.vnpool.info")
            networks = [
                int(self._pick(pool, "VNET", "vm_networks", network).findtext("ID", ""))
                for network in settings.vm_networks
            ]
        context = template.find("TEMPLATE/CONTEXT")
        return _Lookup(
            template=int(template.findtext("ID", "")),
            image=int(image.findtext("ID", "")),
            networks=networks,
            context={item.tag: item.text or "" for item in context}
            if context is not None
            else {},
            flavor=Flavor(
                # Without VCPU a VM has one; CPU is a share of a host, not a count.
                cpus=_number(template.findtext("TEMPLATE/VCPU")) or 1,
                memory_mb=_number(template.findtext("TEMPLATE/MEMORY")),
            ),
        )

    async def _pool(self, method: str) -> ET.Element:
        # -2: every object the user may use, its own and those shared with it.
        ok, value, _ = await self._call(method, -2, -1, -1)
        if not ok:
            raise ResourceUnavailableError(f"{self.resource}: {method} failed: {value}")
        return _parse(value, self.resource)

    def _pick(self, pool: ET.Element, tag: str, field: str, wanted: str) -> ET.Element:
        """Find what a setting names: an ID, or ``name:<name>``."""
        if wanted.startswith("name:"):
            matches = [e for e in pool.findall(tag) if e.findtext("NAME") == wanted[5:]]
        else:
            matches = [e for e in pool.findall(tag) if e.findtext("ID") == wanted]
        if not matches:
            raise ConfigurationError(
                f"{field} {wanted!r}: {self.resource} has none this user may use"
            )
        if len(matches) > 1:
            raise ConfigurationError(
                f"{field} {wanted!r}: {self.resource} has {len(matches)} by that name; "
                "give the ID of one"
            )
        return matches[0]

    # -- one API call -------------------------------------------------------

    async def _call(self, method: str, *arguments: Any) -> tuple[bool, Any, int]:
        """Call one API method as the configured user.

        Returns:
            Whether it succeeded, its value (or oned's message), and oned's error code.

        Raises:
            AuthenticationError: oned rejected the key and secret.
            ResourceUnavailableError: oned could not be reached, or answered nonsense.
        """
        requirements = credential_requirements(self._settings)
        assert requirements is not None  # a cloud always asks for a key
        key = await get_credential(self._provider, requirements)  # never kept
        assert isinstance(key, APIKey)  # get_credential checked the kind
        session = f"{key.key}:{key.secret.get_secret_value()}"
        try:
            answer = await asyncio.to_thread(
                _request, self.resource, method, (session, *arguments)
            )
        except (OSError, xmlrpc.client.Error) as exc:
            # Never the exception's text: an answer that failed to parse may hold it.
            reason = exc.strerror if isinstance(exc, OSError) and exc.strerror else ""
            raise ResourceUnavailableError(
                f"{self.resource} cannot be reached ({type(exc).__name__}"
                + (f": {reason}" if reason else "")
                + ")"
            ) from None
        if not isinstance(answer, list) or len(answer) < 2:
            raise ResourceUnavailableError(
                f"{self.resource}: {method} answered nonsense"
            )
        ok, value = bool(answer[0]), answer[1]
        code = answer[2] if len(answer) > 2 and isinstance(answer[2], int) else 0
        if not ok and code == _AUTHENTICATION:
            raise AuthenticationError(
                f"{self.resource} rejected the key of {key.key!r}"
            )
        return ok, value, code


def _request(endpoint: str, method: str, arguments: tuple[Any, ...]) -> Any:
    """Make one XML-RPC call; in a thread of its own, with a client of its own."""
    proxy = xmlrpc.client.ServerProxy(endpoint, transport=_transport(endpoint))
    with proxy:
        return getattr(proxy, method)(*arguments)


def _transport(endpoint: str) -> xmlrpc.client.Transport:
    if urlsplit(endpoint).scheme == "https":
        return _SafeTransport(context=_tls_context())
    return _Transport()


class _Transport(xmlrpc.client.Transport):
    def make_connection(self, host: Any) -> Any:
        connection = super().make_connection(host)
        connection.timeout = TIMEOUT_S
        return connection


class _SafeTransport(xmlrpc.client.SafeTransport):
    def make_connection(self, host: Any) -> Any:
        connection = super().make_connection(host)
        connection.timeout = TIMEOUT_S
        return connection


def _tls_context() -> ssl.SSLContext:
    """Trust the system's CAs, and the grid's in ``X509_CERT_DIR`` as other backends do."""
    context = ssl.create_default_context()
    for folder in os.environ.get("X509_CERT_DIR", "").split(os.pathsep):
        if folder:
            context.load_verify_locations(capath=folder)
    return context


def _parse(document: str, resource: str) -> ET.Element:
    try:
        # From the configured cloud; expat limits entity expansion (2.4 and later).
        return ET.fromstring(document)  # noqa: S314
    except ET.ParseError:
        raise ResourceUnavailableError(f"{resource} answered with broken XML") from None


def _number(text: str | None) -> int | None:
    try:
        return int(float(text)) if text else None
    except ValueError:
        return None
