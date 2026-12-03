"""Killing and purging VMs, both by destroying them.

Destroying a VM stops its job if it runs, and releases what the VM holds of the cloud (a
powered-off VM still holds its host's memory, and the project's quota). So ``kill`` destroys
only VMs whose job is still active, and ``purge`` every VM not destroyed yet.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from intercede._backends.cloud.driver import State
from intercede._backends.cloud.jobs import Jobs
from intercede._backends.common import ACTIVE
from intercede.models import JobHandle, JobID, OpOutcome


class JobCanceller:
    """Kills and purges VMs of the cloud."""

    def __init__(self, jobs: Jobs) -> None:
        self._jobs = jobs

    async def kill(
        self, handles: Sequence[JobHandle]
    ) -> Mapping[JobHandle, OpOutcome[None]]:
        """Destroy each VM whose job is still active; see ``Killable.kill``."""
        states = await self._jobs.states(self._jobs.ids(handles))
        # A VM whose job has ended powers itself off: leaving it is purge()'s job.
        active = [vm for vm, state in states.items() if state.status in ACTIVE]
        reasons = await self._jobs.driver.destroy(active)
        return {
            handle: self._outcome(handle, states, reasons, "already finished")
            for handle in handles
        }

    async def purge(
        self, handles: Sequence[JobHandle]
    ) -> Mapping[JobHandle, OpOutcome[None]]:
        """Destroy each VM not destroyed yet; see ``Purgeable.purge``."""
        states = await self._jobs.states(self._jobs.ids(handles))
        remaining = [vm for vm, state in states.items() if not state.gone]
        reasons = await self._jobs.driver.destroy(remaining)
        return {
            handle: self._outcome(handle, states, reasons, "already released")
            for handle in handles
        }

    def _outcome(
        self,
        handle: JobHandle,
        states: Mapping[JobID, State],
        reasons: Mapping[JobID, str | None],
        untouched: str,
    ) -> OpOutcome[None]:
        if not self._jobs.owns(handle) or handle.id not in states:
            return OpOutcome[None](ok=False, reason="unknown job")
        if handle.id not in reasons:
            return OpOutcome[None](ok=True, reason=untouched)
        if (reason := reasons[handle.id]) is not None:
            return OpOutcome[None](ok=False, reason=reason)
        return OpOutcome[None](ok=True)
