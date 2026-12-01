"""The cloud backend: one module per capability, joined here.

Each operation is in a module of its own (``submit``, ``cancel``), and all of them share ``jobs``: which
handles are this backend's, and the driver of the configured cloud. This class builds them, and
checks the backend is open before each operation.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from types import TracebackType
from typing import Self

from intercede._backends.cloud.cancel import JobCanceller
from intercede._backends.cloud.driver import Driver
from intercede._backends.cloud.jobs import Jobs
from intercede._backends.cloud.opennebula import OpenNebula
from intercede._backends.cloud.submit import JobSubmitter
from intercede._backends.credentials import CredentialCache
from intercede.auth.protocols import CredentialProvider
from intercede.config import CloudConfig
from intercede.exceptions import InterCEdeError, RegistryError
from intercede.models import (
    CopyVars,
    JobHandle,
    OpOutcome,
    StatusMap,
    Submission,
    SubmissionSpec,
)
from intercede.protocols import JobBackend, Killable, Purgeable

# The clouds a configuration's ``driver`` can name.
DRIVERS: dict[str, Callable[[CloudConfig, CredentialCache], Driver]] = {
    "opennebula": OpenNebula,
}


class CloudBackend:
    """A cloud that boots one VM per job: submit, status, kill and purge.

    A VM keeps nothing to collect, so ``OutputRetriever`` and ``Diagnosable`` are absent on
    purpose: the payload moves its own output.
    """

    def __init__(self, settings: CloudConfig, credentials: CredentialProvider) -> None:
        """Build the backend; no I/O.

        Raises:
            RegistryError: This version has no driver for the configured cloud.
            ConfigurationError: The configuration asks the driver for what it cannot do.
        """
        if settings.driver not in DRIVERS:
            raise RegistryError(
                f"no cloud driver {settings.driver!r}; available: {', '.join(sorted(DRIVERS))}"
            )
        self._credentials = CredentialCache(credentials)
        self._driver = DRIVERS[settings.driver](settings, self._credentials)
        self._jobs = Jobs(self._driver)
        self._submitter = JobSubmitter(self._jobs)
        self._canceller = JobCanceller(self._jobs)
        self._closed = False

    @classmethod
    def from_settings(
        cls, settings: CloudConfig, credentials: CredentialProvider
    ) -> Self:
        """Build the backend from its settings; how the registry constructs it.

        Args:
            settings: The cloud's validated configuration.
            credentials: The consumer's provider, asked for the cloud's key when an
                operation first needs it.

        Returns:
            A new backend, not yet opened.
        """
        return cls(settings, credentials)

    @property
    def resource(self) -> str:
        """The cloud's endpoint; the ``resource`` of its job handles."""
        return self._driver.resource

    # -- lifecycle ---------------------------------------------------------

    async def __aenter__(self) -> Self:
        self._closed = False
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        # Idempotent. The key is dropped, and what was looked up with it.
        self._closed = True
        self._driver.close()
        self._credentials.clear()

    def _check_usable(self) -> None:
        if self._closed:
            raise InterCEdeError("backend is closed")

    # -- the capabilities --------------------------------------------------

    async def submit(
        self, spec: SubmissionSpec, copies: int | Sequence[CopyVars] = 1
    ) -> Submission:
        self._check_usable()
        return await self._submitter.submit(spec, copies)

    async def get_status(self, handles: Sequence[JobHandle]) -> StatusMap:
        self._check_usable()
        return await self._jobs.status(handles)

    async def kill(
        self, handles: Sequence[JobHandle]
    ) -> Mapping[JobHandle, OpOutcome[None]]:
        self._check_usable()
        return await self._canceller.kill(handles)

    async def purge(
        self, handles: Sequence[JobHandle]
    ) -> Mapping[JobHandle, OpOutcome[None]]:
        self._check_usable()
        return await self._canceller.purge(handles)


# The type checker proves conformance.
_backend: type[JobBackend] = CloudBackend
_kill: type[Killable] = CloudBackend
_purge: type[Purgeable] = CloudBackend
_driver: type[Driver] = OpenNebula
_built_by_registry: Callable[[CloudConfig, CredentialProvider], JobBackend] = (
    CloudBackend.from_settings
)
