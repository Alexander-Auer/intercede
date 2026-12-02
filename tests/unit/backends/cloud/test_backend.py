"""The cloud backend: what the shared suite cannot show on a healthy stack.

Normal behaviour is the shared integration suite's, on the opennebula stack. These tests drive
the backend through its public operations, against a fake oned, for what a stack does not
produce: states it never reaches, refusals, partial failures, answers a cloud gives when
something is wrong, and where secrets go.
"""

from __future__ import annotations

import base64
import re
from pathlib import Path
from typing import Any

import pytest

from intercede import (
    AuthenticationError,
    ConfigurationError,
    ContainerSpec,
    CopyVars,
    FileRef,
    JobStatus,
    OutputMember,
    OutputSpec,
    RegistryError,
    ResourceUnavailableError,
    SpecificationRejectedError,
    registry,
)
from intercede._backends.cloud import CloudBackend
from intercede.auth import (
    APIKey,
    Credential,
    CredentialRequirements,
    StaticCredentials,
)
from intercede.models import JobHandle, Resources, SubmissionSpec

from ._fake_one import KEY, SECRET, VM, FakeOne

SPEC = SubmissionSpec(executable="/bin/true")


async def started(cloud: CloudBackend, spec: SubmissionSpec = SPEC) -> JobHandle:
    return (await cloud.submit(spec)).handles[0]


class TestStatus:
    @pytest.mark.parametrize(
        ("vm", "expected"),
        [
            (VM("1", "0"), JobStatus.WAITING),
            (VM("3", "2"), JobStatus.WAITING),
            (VM("3", "3"), JobStatus.RUNNING),
            (VM("3", "16"), JobStatus.RUNNING),
            (VM("3", "36"), JobStatus.FAILED),
            (VM("4", "0"), JobStatus.WAITING),
            (VM("8", "0", "0"), JobStatus.DONE),
            (VM("8", "0", "3"), JobStatus.FAILED),
            (VM("8", "0"), JobStatus.DONE),
            (VM("6", "0"), JobStatus.ABORTED),
            (VM("6", "0", "0"), JobStatus.DONE),
            (VM("6", "0", "1"), JobStatus.FAILED),
            (VM("11", "0"), JobStatus.FAILED),
            (VM("12", "0"), JobStatus.UNKNOWN),
        ],
        ids=[
            "pending",
            "booting",
            "running",
            "host-lost",
            "boot-failure",
            "stopped-by-site",
            "reported-0",
            "reported-3",
            "powered-off-unreported",
            "destroyed-before-reporting",
            "purged-after-0",
            "purged-after-1",
            "cloning-failure",
            "unexpected",
        ],
    )
    async def test_the_states_the_cloud_reports(
        self, cloud: CloudBackend, one: FakeOne, vm: VM, expected: JobStatus
    ):
        job = await started(cloud)
        one.vms[int(job.id)] = vm
        assert await cloud.get_status([job]) == {job: expected}

    async def test_a_vm_the_cloud_does_not_list_is_unknown(
        self, cloud: CloudBackend, one: FakeOne
    ):
        job = await started(cloud)
        one.vms.clear()  # gone from the cloud, or no longer this user's
        assert await cloud.get_status([job]) == {job: JobStatus.UNKNOWN}

    @pytest.mark.parametrize(
        "foreign",
        [
            {"resource": "https://other.example.org:2633/RPC2"},
            {"backend": "htcondor-ce"},
            {"id": "100,101"},
            {"id": "-1"},
            {"id": "100.0"},
        ],
        ids=["other-cloud", "other-backend", "id-list", "negative", "not-a-vm-id"],
    )
    async def test_a_foreign_handle_is_unknown_without_asking(
        self, cloud: CloudBackend, one: FakeOne, foreign: dict[str, str]
    ):
        theirs = (await started(cloud)).model_copy(update=foreign)
        one.calls.clear()
        assert await cloud.get_status([theirs]) == {theirs: JobStatus.UNKNOWN}
        assert "one.vmpool.infoset" not in one.calls

    async def test_an_answer_that_is_not_xml(self, cloud: CloudBackend, one: FakeOne):
        job = await started(cloud)
        one.answers["one.vmpool.infoset"] = [True, "<VM_POOL><VM>", 0]
        with pytest.raises(ResourceUnavailableError, match="broken XML"):
            await cloud.get_status([job])

    async def test_an_answer_of_another_shape(self, cloud: CloudBackend, one: FakeOne):
        job = await started(cloud)
        one.answers["one.vmpool.infoset"] = "<VM_POOL/>"
        with pytest.raises(ResourceUnavailableError, match="nonsense"):
            await cloud.get_status([job])


class TestSubmit:
    async def test_the_vm_keeps_the_template_context_and_gets_the_job(
        self, cloud: CloudBackend, one: FakeOne
    ):
        await started(cloud)
        (extra,) = one.started
        assert extra.findtext("DISK/IMAGE_ID") == "4"
        assert [nic.findtext("NETWORK_ID") for nic in extra.findall("NIC")] == ["7"]
        context = {item.tag: item.text for item in extra.iterfind("CONTEXT/*")}
        assert context["SSH_PUBLIC_KEY"] == "ssh-ed25519 AAAA site"
        assert context["NETWORK"] == "YES"
        # For OneGate, where the VM reports its exit status; a switch, not a secret.
        assert context["TOKEN"] == "YES"  # noqa: S105
        assert one.scripts()[0].startswith("#!/bin/sh\n")

    async def test_names_are_looked_up_once(self, cloud: CloudBackend, one: FakeOne):
        await cloud.submit(SPEC, copies=3)
        await cloud.submit(SPEC)
        assert one.calls.count("one.templatepool.info") == 1

    async def test_each_copy_carries_only_its_own_secret(
        self, cloud: CloudBackend, one: FakeOne
    ):
        await cloud.submit(
            SPEC,
            [
                CopyVars(secrets={"token": b"first-secret"}),
                CopyVars(secrets={"token": b"second"}),
            ],
        )
        # The VMs start side by side, so in any order.
        tokens = sorted(_files(script)["job/token"] for script in one.scripts())
        assert tokens == [b"first-secret", b"second"]
        assert all(b"first-secret" not in script.encode() for script in one.scripts())

    async def test_a_copy_the_cloud_will_not_start_is_reported(
        self, cloud: CloudBackend, one: FakeOne
    ):
        # The VMs start side by side, so the copy is told by its own variable.
        one.refuse = lambda n, extra: (
            "quota exceeded" if "COPY=1" in _script(extra) else None
        )
        submission = await cloud.submit(
            SPEC, [CopyVars(environment={"COPY": str(i)}) for i in range(3)]
        )
        assert sorted(submission.handles) == [0, 2]
        assert "quota exceeded" in submission.failures[1]

    async def test_when_no_copy_starts_the_submission_fails(
        self, cloud: CloudBackend, one: FakeOne
    ):
        one.refuse = lambda n, extra: "quota exceeded"
        with pytest.raises(ResourceUnavailableError, match="quota exceeded"):
            await cloud.submit(SPEC, copies=2)

    async def test_a_context_the_cloud_sends_back_never_shows_the_secrets(
        self, cloud: CloudBackend, one: FakeOne
    ):
        # A cloud that repeats what it was given in its error.
        sent: list[str] = []
        one.refuse = lambda n, extra: sent.append(extra) or f"cannot parse {extra}"
        with pytest.raises(ResourceUnavailableError) as raised:
            await cloud.submit(SPEC, [CopyVars(secrets={"token": b"do-not-show-me"})])
        context = re.search(r"<START_SCRIPT_BASE64>(.*?)<", sent[0])
        assert context is not None
        message = str(raised.value)
        assert context.group(1) not in message  # the script, which carries the secret
        assert "START_SCRIPT_BASE64" in message  # the rest of the answer is kept


class TestKillAndPurge:
    @pytest.mark.parametrize(
        ("vm", "killed"),
        [
            (VM("1", "0"), True),
            (VM("3", "3"), True),
            (VM("3", "3", "0"), False),  # reported: it is powering itself off
            (VM("8", "0", "0"), False),
            (VM("6", "0"), False),
        ],
        ids=["pending", "running", "reported", "powered-off", "destroyed"],
    )
    async def test_kill_destroys_only_a_vm_whose_job_is_active(
        self, cloud: CloudBackend, one: FakeOne, vm: VM, killed: bool
    ):
        job = await started(cloud)
        one.vms[int(job.id)] = vm
        outcome = (await cloud.kill([job]))[job]
        assert outcome.ok
        assert one.actions == ([("terminate-hard", int(job.id))] if killed else [])
        if not killed:
            assert outcome.reason == "already finished"

    @pytest.mark.parametrize(
        ("vm", "released"),
        [(VM("3", "3"), True), (VM("8", "0", "0"), True), (VM("6", "0", "0"), False)],
        ids=["running", "powered-off", "destroyed"],
    )
    async def test_purge_destroys_every_vm_not_destroyed_yet(
        self, cloud: CloudBackend, one: FakeOne, vm: VM, released: bool
    ):
        job = await started(cloud)
        one.vms[int(job.id)] = vm
        outcome = (await cloud.purge([job]))[job]
        assert outcome.ok
        assert one.actions == ([("terminate-hard", int(job.id))] if released else [])
        if not released:
            assert outcome.reason == "already released"

    async def test_a_purged_job_keeps_its_ending(
        self, cloud: CloudBackend, one: FakeOne
    ):
        job = await started(cloud)
        one.vms[int(job.id)] = VM("8", "0", "3")
        await cloud.purge([job])
        assert await cloud.get_status([job]) == {job: JobStatus.FAILED}

    async def test_a_vm_the_cloud_will_not_destroy(
        self, cloud: CloudBackend, one: FakeOne
    ):
        jobs = list((await cloud.submit(SPEC, copies=2)).handles.values())
        for job in jobs:
            one.vms[int(job.id)] = VM("3", "3")
        one.unmovable[int(jobs[0].id)] = "[one.vm.action] VM is locked"
        outcomes = await cloud.kill(jobs)
        assert not outcomes[jobs[0]].ok
        assert "locked" in (outcomes[jobs[0]].reason or "")
        assert outcomes[jobs[1]].ok

    @pytest.mark.parametrize("operation", ["kill", "purge"])
    async def test_a_vm_the_cloud_does_not_list(
        self, cloud: CloudBackend, one: FakeOne, operation: str
    ):
        job = await started(cloud)
        one.vms.clear()
        outcome = (await getattr(cloud, operation)([job]))[job]
        assert not outcome.ok and outcome.reason == "unknown job"
        assert one.actions == []


class TestCredentials:
    async def test_the_key_is_asked_for_at_every_call(self, config: dict[str, Any]):
        # Nothing is kept: a secret the provider changed is used at the next call.
        class Changing(StaticCredentials):
            secret = SECRET

            async def get(self, requirements: CredentialRequirements) -> Credential:
                return APIKey(key=KEY, secret=self.secret)

        provider = Changing()
        async with registry.get_backend(config, provider) as cloud:
            handle = await started(cloud)  # type: ignore[arg-type]
            provider.secret = "changed"  # noqa: S105  (not the fake's)
            with pytest.raises(AuthenticationError):
                await cloud.get_status([handle])


class TestRefused:
    @pytest.mark.parametrize(
        ("fields", "match"),
        [
            (
                {"outputs": OutputSpec(members=[OutputMember(pattern="out")])},
                "collection",
            ),
            ({"outputs": OutputSpec(include_unlisted=True)}, "collection"),
            ({"container": ContainerSpec(image="docker://almalinux:9")}, "container"),
            ({"resources": Resources(queue="long")}, "no queues"),
            ({"environment": {"NOT-A-NAME": "x"}}, "environment variable"),
        ],
        ids=["kept-output", "unlisted-output", "container", "queue", "variable-name"],
    )
    async def test_before_the_cloud_is_asked(
        self, cloud: CloudBackend, one: FakeOne, fields: dict[str, Any], match: str
    ):
        with pytest.raises(SpecificationRejectedError, match=match):
            await cloud.submit(SubmissionSpec(executable="/bin/true", **fields))
        assert one.calls == []

    @pytest.mark.parametrize(
        ("resources", "match"),
        [(Resources(cpus=3), "3 CPUs"), (Resources(memory_mb=4096), "4096 MB")],
        ids=["cpus", "memory"],
    )
    async def test_more_than_one_vm_has(
        self, cloud: CloudBackend, one: FakeOne, resources: Resources, match: str
    ):
        with pytest.raises(SpecificationRejectedError, match=match):
            await cloud.submit(
                SubmissionSpec(executable="/bin/true", resources=resources)
            )
        assert one.started == []

    async def test_inputs_too_big_for_a_vm_s_metadata(
        self, cloud: CloudBackend, one: FakeOne, tmp_path: Path
    ):
        data = tmp_path / "data"
        data.write_bytes(bytes(300 * 1024))
        spec = SubmissionSpec(
            executable="/bin/true", inputs=[FileRef(name="data", source=str(data))]
        )
        with pytest.raises(SpecificationRejectedError, match="KiB"):
            await cloud.submit(spec)
        assert one.started == []


class TestConfiguration:
    @pytest.mark.parametrize(
        ("change", "error", "match"),
        [
            ({"driver": "openstack"}, RegistryError, "no cloud driver"),
            ({"driver_options": {"region": "x"}}, ConfigurationError, "takes none"),
            ({"vm_ssh_key": "mykey"}, ConfigurationError, "named key pairs"),
            ({"endpoint": "one.example.org:2633"}, ConfigurationError, "URL"),
        ],
        ids=["driver", "driver-options", "ssh-key", "endpoint"],
    )
    def test_what_opennebula_cannot_do_is_refused_when_built(
        self, config: dict[str, Any], change: dict[str, Any], error: type, match: str
    ):
        with pytest.raises(error, match=match):
            registry.get_backend({**config, **change}, StaticCredentials())

    async def test_a_flavor_given_by_id(self, config: dict[str, Any], one: FakeOne):
        await _submit_with({**config, "vm_flavor": "0", "vm_image": "4"})
        assert len(one.started) == 1

    @pytest.mark.parametrize(
        ("change", "match"),
        [
            ({"vm_flavor": "name:large"}, "vm_flavor 'name:large'"),
            ({"vm_image": "99"}, "vm_image '99'"),
            ({"vm_networks": ["name:private"]}, "vm_networks"),
        ],
        ids=["flavor", "image", "network"],
    )
    async def test_what_the_cloud_does_not_have(
        self, config: dict[str, Any], change: dict[str, Any], match: str
    ):
        with pytest.raises(ConfigurationError, match=match):
            await _submit_with({**config, **change})

    async def test_a_name_two_templates_share(
        self, config: dict[str, Any], one: FakeOne
    ):
        one.templates.append({**one.templates[0], "ID": "1"})
        with pytest.raises(ConfigurationError, match="give the ID"):
            await _submit_with(config)


async def _submit_with(config: dict[str, Any]) -> None:
    credentials = StaticCredentials([APIKey(key=KEY, secret=SECRET)])
    async with registry.get_backend(config, credentials) as backend:
        await backend.submit(SPEC)


def _script(extra: str) -> str:
    """The boot script in an instantiation's extra template."""
    found = re.search(r"<START_SCRIPT_BASE64>(.*?)</START_SCRIPT_BASE64>", extra)
    return base64.b64decode(found.group(1)).decode() if found else ""


def _files(script: str) -> dict[str, bytes]:
    """The files a boot script writes, by path."""
    found = re.findall(
        r"base64 -d > (\S+) <<'_INTERCEDE_EOF_'\n(.*?)\n_INTERCEDE_EOF_", script, re.S
    )
    return {path.strip("'"): base64.b64decode(body) for path, body in found}
