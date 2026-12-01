"""What the cloud backend needs of a cloud, whichever it is: the driver seam.

A driver speaks one cloud's API. It starts a VM that runs a boot script, says what state each VM
is in, and destroys VMs. Everything else (what a submission may ask for, the boot script, which
handles are ours) is the backend's, the same on every cloud. The ``driver`` setting chooses one;
OpenNebula is the only one so far.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from intercede.models import JobID, JobStatus


@dataclass(frozen=True)
class State:
    """What the cloud says of one VM."""

    status: JobStatus
    """The status of the job in it."""

    gone: bool
    """Whether the VM is destroyed: nothing of it is left to release."""


@dataclass(frozen=True)
class Flavor:
    """What one VM of the configured flavor has, as far as the cloud says."""

    cpus: int | None
    memory_mb: int | None


class Driver(Protocol):
    """One cloud's API, as the cloud backend uses it."""

    resource: str
    """The cloud's endpoint: the ``resource`` of every handle."""

    boot: str
    """Shell commands the boot script runs first, from the directory the cloud starts it in,
    to keep in ``$work`` (the job's private directory) what ``report`` needs."""

    report: str
    """Shell commands the boot script runs once the job has ended, with its exit status in
    ``$status``, to tell the cloud before the VM powers itself off; empty when it cannot."""

    async def flavor(self) -> Flavor:
        """Return what one VM of the configured flavor has."""
        ...

    async def start(self, name: str, script: str) -> JobID:
        """Start one VM named ``name`` that runs ``script`` as root at boot.

        Raises:
            AuthenticationError: The cloud rejected the credential.
            ResourceUnavailableError: The cloud could not be reached, or did not start the VM.
        """
        ...

    async def states(self, ids: Sequence[JobID]) -> Mapping[JobID, State]:
        """Return the state of each VM the cloud knows and lets us see; leave out the others.

        Raises:
            AuthenticationError: The cloud rejected the credential.
            ResourceUnavailableError: The cloud could not be reached.
        """
        ...

    async def destroy(self, ids: Sequence[JobID]) -> Mapping[JobID, str | None]:
        """Destroy each VM, whatever it is doing, and release what it holds.

        Returns:
            Per VM, None once it is destroyed, or why the cloud would not destroy it.

        Raises:
            AuthenticationError: The cloud rejected the credential.
            ResourceUnavailableError: The cloud could not be reached.
        """
        ...

    def close(self) -> None:
        """Forget what was looked up and held; the next call starts afresh."""
        ...
