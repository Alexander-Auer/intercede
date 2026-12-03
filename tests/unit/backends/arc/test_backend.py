"""The ARC backend: what the shared suite cannot show on a healthy stack.

Normal behaviour is the shared integration suite's, on the arc-slurm stack.
These tests drive the backend through its public operations, against a
simulated A-REX, for what a stack does not produce: states it never reaches,
refusals, partial failures, answers a CE gives when something is wrong, and
the limits on what a job's files may make the backend do on this host.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from intercede import (
    AuthenticationError,
    ContainerSpec,
    CopyVars,
    FileRef,
    JobHandle,
    JobID,
    JobStatus,
    OpOutcome,
    OutputMember,
    OutputSpec,
    Resources,
    ResourceUnavailableError,
    SpecificationRejectedError,
)
from intercede._backends.monolith.arc import ARCBackend
from intercede._backends.monolith.arc.diagnostics import DIAGNOSTICS_BYTES

from ._fake_arc import ENDPOINT, SPEC, FakeARC, ScopedTokens, make

HANDLE = JobHandle(backend="arc", resource=ENDPOINT, id=JobID("0123abcd"))


class TestStatus:
    @pytest.mark.parametrize(
        ("state", "expected"),
        [
            ("ACCEPTING", JobStatus.WAITING),
            ("PREPARING", JobStatus.WAITING),
            ("QUEUING", JobStatus.WAITING),
            ("HELD", JobStatus.WAITING),  # the batch system may release it
            ("RUNNING", JobStatus.RUNNING),
            ("FINISHING", JobStatus.RUNNING),
            ("FINISHED", JobStatus.DONE),
            ("FAILED", JobStatus.FAILED),
            ("KILLING", JobStatus.ABORTED),
            ("KILLED", JobStatus.ABORTED),
            ("WIPED", JobStatus.UNKNOWN),  # its files are gone, and how it ended
            ("Running", JobStatus.RUNNING),  # whatever the case
            ("SOMETHING_NEW", JobStatus.UNKNOWN),
        ],
    )
    async def test_the_states_the_ce_reports(
        self, ce: ARCBackend, arc: FakeARC, state: str, expected: JobStatus
    ):
        handle = (await ce.submit(SPEC)).handles[0]
        (job,) = arc.created()
        job.state = state
        assert await ce.get_status([handle]) == {handle: expected}

    @pytest.mark.parametrize(
        "foreign",
        [
            {"resource": "https://other.example.org/arex"},
            {"backend": "htcondor-ce"},
            {"id": "../../info"},
            {"id": "1.0"},
            {"id": ""},
        ],
        ids=["other-ce", "other-backend", "path", "htcondor-id", "empty"],
    )
    async def test_foreign_and_malformed_handles_never_reach_a_request(
        self, ce: ARCBackend, arc: FakeARC, foreign: dict[str, str]
    ):
        theirs = HANDLE.model_copy(update=foreign)
        assert await ce.get_status([theirs]) == {theirs: JobStatus.UNKNOWN}
        assert arc.requests == []


class TestSubmit:
    async def test_a_job_waits_for_its_own_secrets_and_never_describes_them(
        self, ce: ARCBackend, arc: FakeARC
    ):
        copies = [
            CopyVars(secrets={"pilot.secret": b"s3cret-%d" % i}) for i in range(2)
        ]
        await ce.submit(SPEC, copies)
        for i, job in enumerate(arc.created()):
            assert job.files["pilot.secret"] == b"s3cret-%d" % i
            # Listed without a source: ARC starts the job once it is uploaded.
            assert job.inputs()["pilot.secret"] is None
        (new,) = [request for request in arc.requests if request.action == "new"]
        assert b"s3cret" not in new.body

    @pytest.mark.parametrize(
        ("spec_queue", "config_queue", "expected"),
        [("short", "long", ["short"]), (None, "long", ["long"]), (None, None, [])],
        ids=["spec", "config", "the-ce-chooses"],
    )
    async def test_resources_and_the_queue_reach_the_ce(
        self,
        arc: FakeARC,
        spec_queue: str | None,
        config_queue: str | None,
        expected: list[str],
    ):
        resources = Resources(cpus=4, memory_mb=2000, queue=spec_queue)
        spec = SPEC.model_copy(update={"resources": resources})
        async with make(arc, queue=config_queue) as ce:
            await ce.submit(spec)
        (job,) = arc.created()
        assert job.texts("QueueName") == expected
        assert job.texts("IndividualPhysicalMemory") == [str(2000 * 1024 * 1024)]
        # All of a job's cores on one node, as on every other backend.
        assert job.texts("NumberOfSlots") == job.texts("SlotsPerHost") == ["4"]


def _input(tmp_path: Path, name: str) -> FileRef:
    (tmp_path / "source").write_text("data")
    return FileRef(name=name, source=str(tmp_path / "source"))


# Each is refused before the CE is contacted, or a token asked for.
REFUSED: dict[str, dict[str, Any]] = {
    "output-pattern-to-url": {
        "outputs": OutputSpec(
            members=[
                OutputMember(pattern="*.txt", destination="https://s.example.org/")
            ]
        )
    },
    "container-without-launcher": {"container": ContainerSpec(image="docker://x")},
    "argument-expanded-by-arc": {"arguments": ["$HOME"]},
    "argument-in-backticks": {"arguments": ["`id`"]},
    "argument-with-line-break": {"arguments": ["one\ntwo"]},
    "variable-with-line-break": {"environment": {"A": "one\ntwo"}},
    "variable-name": {"environment": {"1A": "x"}},
    "character-not-in-xml": {"arguments": ["\x00"]},
}


class TestRefused:
    @pytest.mark.parametrize("update", REFUSED.values(), ids=REFUSED.keys())
    async def test_before_the_ce_is_contacted(
        self, ce: ARCBackend, arc: FakeARC, tokens: ScopedTokens, update: dict[str, Any]
    ):
        with pytest.raises(SpecificationRejectedError):
            await ce.submit(SPEC.model_copy(update=update))
        assert arc.requests == []
        assert tokens.asked == []

    async def test_a_name_the_backend_uses_itself(
        self, ce: ARCBackend, arc: FakeARC, tmp_path: Path
    ):
        spec = SPEC.model_copy(
            update={"inputs": [_input(tmp_path, ".intercede-stdout")]}
        )
        with pytest.raises(SpecificationRejectedError, match="uses itself"):
            await ce.submit(spec)
        with pytest.raises(SpecificationRejectedError, match="uses itself"):
            await ce.submit(SPEC, [CopyVars(secrets={".intercede-executable": b"s"})])
        assert arc.requests == []


class TestPartlySubmitted:
    async def test_a_copy_the_ce_refuses_is_reported_and_the_others_submitted(
        self, ce: ARCBackend, arc: FakeARC
    ):
        arc.refused_copies = {1}
        submission = await ce.submit(SPEC, 3)
        assert sorted(submission.handles) == [0, 2]
        assert "Queue is not available" in submission.failures[1]

    async def test_every_copy_refused_fails_the_operation(
        self, ce: ARCBackend, arc: FakeARC
    ):
        arc.refused_copies = {0, 1}
        with pytest.raises(ResourceUnavailableError, match="Queue is not available"):
            await ce.submit(SPEC, 2)

    async def test_a_job_whose_files_did_not_all_arrive_is_cancelled(
        self, ce: ARCBackend, arc: FakeARC
    ):
        arc.failing_uploads = {"b.secret"}
        copies = [
            CopyVars(secrets={"a.secret": b"a"}),
            CopyVars(secrets={"b.secret": b"b"}),
        ]
        submission = await ce.submit(SPEC, copies)
        assert sorted(submission.handles) == [0]
        assert "the job was cancelled" in submission.failures[1]
        first, second = arc.created()
        assert (first.state, second.state) == ("ACCEPTING", "KILLING")

    async def test_when_no_job_got_its_files_the_operation_fails(
        self, ce: ARCBackend, arc: FakeARC, tmp_path: Path
    ):
        arc.failing_uploads = {"in.dat"}
        spec = SPEC.model_copy(update={"inputs": [_input(tmp_path, "in.dat")]})
        with pytest.raises(ResourceUnavailableError, match="Failed to write file"):
            await ce.submit(spec, 2)
        assert {job.state for job in arc.created()} == {"KILLING"}


_SUBMIT = frozenset({"compute.create", "compute.modify"})
_READ = frozenset({"compute.read"})
_CANCEL = frozenset({"compute.read", "compute.cancel"})


class TestTokens:
    async def test_every_request_carries_the_scopes_of_its_operation(
        self, ce: ARCBackend, arc: FakeARC
    ):
        submission = await ce.submit(SPEC, [CopyVars(secrets={"a.secret": b"a"})])
        await ce.get_status(list(submission.handles.values()))
        assert [(r.action or r.method, r.scopes) for r in arc.requests] == [
            ("new", _SUBMIT),
            ("PUT", _SUBMIT),
            ("status", _READ),
        ]

    async def test_a_job_abandoned_at_submit_is_cancelled_with_a_cancel_token(
        self, ce: ARCBackend, arc: FakeARC
    ):
        arc.failing_uploads = {"b.secret"}
        await ce.submit(SPEC, [CopyVars(secrets={"b.secret": b"b"}), CopyVars()])
        kills = [r for r in arc.requests if r.action == "kill"]
        assert [r.scopes for r in kills] == [_CANCEL]

    @pytest.mark.parametrize("operation", ["kill", "purge"])
    async def test_kill_and_purge_read_and_cancel_with_one_kind_of_token(
        self, ce: ARCBackend, arc: FakeARC, operation: str
    ):
        submission = await ce.submit(SPEC)
        arc.requests.clear()
        await getattr(ce, operation)(list(submission.handles.values()))
        assert arc.requests  # the states are read, then the job is cancelled
        assert {r.scopes for r in arc.requests} == {_CANCEL}


class TestErrors:
    async def test_a_refused_token_is_never_quoted(self, ce: ARCBackend, arc: FakeARC):
        arc.refuse_token = True
        with pytest.raises(AuthenticationError, match="refused the token") as exc_info:
            await ce.submit(SPEC)
        assert "token:" not in str(exc_info.value)

    async def test_a_refused_connection_is_not_used_again(
        self, ce: ARCBackend, arc: FakeARC
    ):
        # A-REX refuses every later request on a connection it refused once.
        arc.refuse_token = True
        with pytest.raises(AuthenticationError):
            await ce.get_status([HANDLE])
        assert arc.closed == 1
        arc.refuse_token = False
        await ce.get_status([HANDLE])
        assert arc.actions() == ["status", "status"]

    @pytest.mark.parametrize("code", [401, 403])
    async def test_a_token_refused_with_another_status(
        self, ce: ARCBackend, arc: FakeARC, code: int
    ):
        arc.answer = httpx.Response(code)
        with pytest.raises(AuthenticationError):
            await ce.get_status([HANDLE])

    async def test_a_ce_that_fails_the_request(self, ce: ARCBackend, arc: FakeARC):
        arc.answer = httpx.Response(
            500, extensions={"reason_phrase": b"Internal Server Error"}
        )
        with pytest.raises(ResourceUnavailableError, match="500 Internal Server Error"):
            await ce.submit(SPEC)
        assert arc.closed == 0  # only a refused token drops the connection

    async def test_an_answer_that_is_not_arcs(self, ce: ARCBackend, arc: FakeARC):
        arc.answer = httpx.Response(201, text="<html>a proxy's error page</html>")
        with pytest.raises(ResourceUnavailableError, match="not ARC's"):
            await ce.get_status([HANDLE])


class TestKillAndPurge:
    async def test_a_finished_job_is_left_alone(self, ce: ARCBackend, arc: FakeARC):
        # A-REX accepts a kill for a job that has ended, so none is sent.
        handle = (await ce.submit(SPEC)).handles[0]
        (job,) = arc.created()
        job.state = "FINISHED"
        outcome = (await ce.kill([handle]))[handle]
        assert outcome.ok and outcome.reason == "already finished"
        assert "kill" not in arc.actions()

    async def test_each_job_gets_its_own_outcome(self, ce: ARCBackend, arc: FakeARC):
        first, second = (await ce.submit(SPEC, 2)).handles.values()
        arc.refused_kills = {second.id}
        outcomes = await ce.kill([first, second, HANDLE])
        assert outcomes[first].ok
        assert not outcomes[second].ok
        assert outcomes[second].reason == "the CE refused it: 500 Internal error"
        assert outcomes[HANDLE] == OpOutcome[None](ok=False, reason="unknown job")

    async def test_an_active_job_is_cancelled_and_released_once_it_stops(
        self, ce: ARCBackend, arc: FakeARC
    ):
        handle = (await ce.submit(SPEC)).handles[0]
        outcome = (await ce.purge([handle]))[handle]
        assert (
            outcome.ok and outcome.reason == "cancelled; released once it has stopped"
        )
        (job,) = arc.created()
        assert (job.state, job.clean_when_ended) == ("KILLING", True)

    async def test_a_job_that_cannot_be_cancelled_keeps_its_files(
        self, ce: ARCBackend, arc: FakeARC
    ):
        handle = (await ce.submit(SPEC)).handles[0]
        arc.refused_kills = {handle.id}
        outcome = (await ce.purge([handle]))[handle]
        assert not outcome.ok and "500 Internal error" in (outcome.reason or "")
        assert "clean" not in arc.actions()

    async def test_purging_twice_is_harmless(self, ce: ARCBackend, arc: FakeARC):
        handle = (await ce.submit(SPEC)).handles[0]
        (job,) = arc.created()
        job.state = "FINISHED"
        assert (await ce.purge([handle]))[handle] == OpOutcome[None](ok=True)
        again = (await ce.purge([handle]))[handle]
        assert again.ok and again.reason and "nothing is left" in again.reason

    @pytest.mark.parametrize("operation", ["kill", "purge"])
    async def test_a_foreign_handle_never_reaches_a_request(
        self, ce: ARCBackend, arc: FakeARC, operation: str
    ):
        theirs = HANDLE.model_copy(update={"id": "../../info"})
        outcome = (await getattr(ce, operation)([theirs]))[theirs]
        assert not outcome.ok and outcome.reason == "unknown job"
        assert arc.requests == []


async def finished(
    ce: ARCBackend, arc: FakeARC, files: dict[str, bytes], **update: Any
) -> JobHandle:
    """Submit a job and let it finish, leaving ``files`` in its session directory."""
    handle = (await ce.submit(SPEC.model_copy(update=update))).handles[0]
    (job,) = arc.created()
    job.state = "FINISHED"
    job.files.update(files)
    return handle


def written(dest: Path) -> set[str]:
    return {path.name for path in dest.rglob("*") if path.is_file()}


class TestOutput:
    async def test_only_what_the_specification_keeps_is_collected(
        self, ce: ARCBackend, arc: FakeARC, tmp_path: Path
    ):
        # ARC keeps all of the directory for a pattern; the backend chooses.
        outputs = OutputSpec(
            members=[OutputMember(pattern="*.txt"), OutputMember(pattern="data")]
        )
        handle = await finished(
            ce,
            arc,
            {
                ".intercede-stdout": b"out",
                "a.txt": b"a",
                "data/deep/x.bin": b"x",
                "other.log": b"not asked for",
            },
            outputs=outputs,
            inputs=[_input(tmp_path, "in.txt")],  # staged, so never output
        )
        arc.created()[0].log = b"the CE's log"
        outcome = (await ce.get_output([handle], tmp_path / "out"))[handle]
        assert outcome.ok, outcome.reason
        output = outcome.value
        assert output is not None and output.stdout and output.log
        assert sorted(output.files) == ["a.txt", "data/deep/x.bin"]
        assert output.stdout.read_bytes() == b"out"
        assert output.log.read_bytes() == b"the CE's log"
        assert output.stderr is None  # the job wrote none

    async def test_a_name_that_leaves_the_directory(
        self, ce: ARCBackend, arc: FakeARC, tmp_path: Path
    ):
        handle = await finished(
            ce,
            arc,
            {"../escape": b"x"},
            outputs=OutputSpec(include_unlisted=True),
        )
        outcome = (await ce.get_output([handle], tmp_path / "out"))[handle]
        assert not outcome.ok and "outside" in (outcome.reason or "")
        assert written(tmp_path) == set()

    async def test_more_bytes_than_allowed_arrive(self, arc: FakeARC, tmp_path: Path):
        # A-REX lists no sizes: the bytes are counted as they arrive.
        async with make(arc, max_output_bytes=10) as ce:
            handle = await finished(
                ce,
                arc,
                {".intercede-stdout": b"12345", "a.txt": b"678901"},
                outputs=OutputSpec(members=[OutputMember(pattern="a.txt")]),
            )
            outcome = (await ce.get_output([handle], tmp_path / "out"))[handle]
        assert outcome == OpOutcome(ok=False, reason="output larger than 10 bytes")
        assert written(tmp_path) == set()  # no partial collection is left

    async def test_more_files_than_allowed(self, arc: FakeARC, tmp_path: Path):
        async with make(arc, max_output_files=2) as ce:
            handle = await finished(
                ce,
                arc,
                {"a": b"", "b": b"", ".intercede-stdout": b""},
                outputs=OutputSpec(include_unlisted=True),
            )
            outcome = (await ce.get_output([handle], tmp_path / "out"))[handle]
        assert outcome == OpOutcome(ok=False, reason="more than 2 output files")

    async def test_a_job_whose_files_are_gone(
        self, ce: ARCBackend, arc: FakeARC, tmp_path: Path
    ):
        # WIPED: the CE knows the job, and has removed its session directory.
        handle = await finished(ce, arc, {})
        arc.created()[0].state = "WIPED"
        outcome = (await ce.get_output([handle], tmp_path / "out"))[handle]
        assert not outcome.ok and "gone" in (outcome.reason or "")

    async def test_each_job_gets_its_own_outcome(
        self, ce: ARCBackend, arc: FakeARC, tmp_path: Path
    ):
        handle = (await ce.submit(SPEC)).handles[0]
        outcomes = await ce.get_output([handle, HANDLE], tmp_path / "out")
        assert outcomes[handle].reason == "job has not finished"
        assert outcomes[HANDLE].reason == "unknown job"


class TestDiagnostics:
    @pytest.mark.parametrize("ignore_ranges", [False, True])
    async def test_only_the_end_of_a_large_file_is_kept(
        self, ce: ARCBackend, arc: FakeARC, ignore_ranges: bool
    ):
        arc.ignore_ranges = ignore_ranges
        handle = (await ce.submit(SPEC)).handles[0]
        (job,) = arc.created()
        job.state = "RUNNING"
        job.files[".intercede-stdout"] = b"x" * 10 + b"y" * DIAGNOSTICS_BYTES
        outcome = (await ce.get_diagnostics([handle]))[handle]
        assert outcome.ok and outcome.value is not None
        assert outcome.value.content == "y" * DIAGNOSTICS_BYTES
        assert outcome.value.filename == "stdout"

    @pytest.mark.parametrize("name", ["../../info", "/etc/passwd", ""])
    async def test_a_file_outside_the_directory_is_never_asked_for(
        self, ce: ARCBackend, arc: FakeARC, name: str
    ):
        handle = (await ce.submit(SPEC)).handles[0]
        arc.requests.clear()
        outcome = (await ce.get_diagnostics([handle], name))[handle]
        assert not outcome.ok and outcome.reason
        assert arc.actions() == ["status"]

    async def test_each_job_gets_its_own_outcome(self, ce: ARCBackend, arc: FakeARC):
        handle = (await ce.submit(SPEC)).handles[0]
        outcomes = await ce.get_diagnostics([handle, HANDLE], "job.log")
        assert outcomes[handle].reason == "the job's directory has no file 'job.log'"
        assert outcomes[HANDLE].reason == "unknown job"


class TestReadingTokens:
    async def test_output_reads_with_a_token_that_lasts_the_transfer(
        self, ce: ARCBackend, arc: FakeARC, tokens: ScopedTokens, tmp_path: Path
    ):
        handle = await finished(ce, arc, {".intercede-stdout": b"out"})
        arc.requests.clear()
        tokens.requirements.clear()
        assert (await ce.get_output([handle], tmp_path / "out"))[handle].ok
        assert arc.requests and {r.scopes for r in arc.requests} == {_READ}
        assert {r.valid_for for r in tokens.requirements} == {timedelta(hours=1)}

    async def test_diagnostics_read_with_a_short_token(
        self, ce: ARCBackend, arc: FakeARC, tokens: ScopedTokens
    ):
        handle = await finished(ce, arc, {".intercede-stdout": b"out"})
        arc.requests.clear()
        tokens.requirements.clear()
        assert (await ce.get_diagnostics([handle]))[handle].ok
        assert arc.requests and {r.scopes for r in arc.requests} == {_READ}
        assert {r.valid_for for r in tokens.requirements} == {timedelta(minutes=10)}
