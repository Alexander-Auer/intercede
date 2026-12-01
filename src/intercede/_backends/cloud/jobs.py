"""The cloud's VMs as every operation sees them: which are ours, and what state they are in.

Handles come from the consumer's storage, so ``owns`` checks one before its id reaches the
cloud's API.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence

from intercede._backends.cloud.driver import Driver, State
from intercede._backends.common import owned_ids, statuses
from intercede.models import JobHandle, JobID, StatusMap

BACKEND = "cloud"

_VM_ID = re.compile(r"^\d+$")


class Jobs:
    """The VMs of one cloud, and the driver every operation reaches them through."""

    def __init__(self, driver: Driver) -> None:
        self.driver = driver
        self.resource = driver.resource

    def owns(self, handle: JobHandle) -> bool:
        """Tell whether a stored handle is one of this backend's, and well-formed."""
        return (
            handle.backend == BACKEND
            and handle.resource == self.resource
            and bool(_VM_ID.match(handle.id))
        )

    def ids(self, handles: Iterable[JobHandle]) -> list[JobID]:
        """Return the ids to ask the cloud about: ours, well-formed, each once."""
        return owned_ids(handles, self.owns)

    async def status(self, handles: Sequence[JobHandle]) -> StatusMap:
        """Return the status of each job, in the caller's order."""
        states = await self.states(self.ids(handles))
        return statuses(
            handles, self.owns, {vm: state.status for vm, state in states.items()}
        )

    async def states(self, ids: Sequence[JobID]) -> Mapping[JobID, State]:
        """Return what the cloud says of each VM it knows and lets us see."""
        return await self.driver.states(ids)
