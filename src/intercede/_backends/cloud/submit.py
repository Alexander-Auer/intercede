"""Submitting to a cloud: one VM per copy, each with a boot script of its own.

Every script is written before the first VM starts, so a copy that cannot be honoured refuses
the whole submission. The VMs are started side by side; a copy whose VM the cloud would not
start is reported in ``Submission.failures``, unless none started at all.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from intercede._backends.cloud import staging
from intercede._backends.cloud.jobs import BACKEND, Jobs
from intercede._backends.common import copies_of, in_parallel
from intercede.exceptions import InterCEdeError
from intercede.models import CopyVars, JobHandle, JobID, Submission, SubmissionSpec

# How many VMs are asked for at once.
PARALLEL_STARTS = 8


class JobSubmitter:
    """Starts a specification's copies, one VM each."""

    def __init__(self, jobs: Jobs) -> None:
        self._jobs = jobs

    async def submit(
        self, spec: SubmissionSpec, copies: int | Sequence[CopyVars] = 1
    ) -> Submission:
        """Submit the copies; see ``Submitter.submit``."""
        copy_vars = copies_of(spec, copies)
        if not copy_vars:
            return Submission(handles={})
        driver, resource = self._jobs.driver, self._jobs.resource
        staging.check(spec, copy_vars, resource)
        staging.check_fits(spec, await driver.flavor(), resource)
        files = staging.read_files(spec)
        scripts = [staging.boot_script(spec, copy, files, driver) for copy in copy_vars]

        async def start(script: str) -> JobID | InterCEdeError:
            try:
                return await driver.start(f"intercede-{uuid.uuid4().hex[:12]}", script)
            except InterCEdeError as exc:
                return exc

        started = await in_parallel(
            (start(script) for script in scripts), PARALLEL_STARTS
        )
        handles = {
            index: JobHandle(backend=BACKEND, resource=resource, id=vm)
            for index, vm in enumerate(started)
            if not isinstance(vm, InterCEdeError)
        }
        failures = {
            index: str(error)
            for index, error in enumerate(started)
            if isinstance(error, InterCEdeError)
        }
        if not handles:
            raise next(e for e in started if isinstance(e, InterCEdeError))
        return Submission(handles=handles, failures=failures)
