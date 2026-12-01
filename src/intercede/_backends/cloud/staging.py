"""A submission as the script a VM runs at boot: what is refused, and the script itself.

A VM keeps nothing for anyone to collect, and fetches or uploads nothing on its own: its payload
moves its own data. So a cloud takes local inputs only, carried in the script, and no outputs.
Every copy gets a script of its own, with its own environment and secrets, so nothing of one
copy reaches another. The image needs a POSIX shell and coreutils (``base64``, ``env``,
``mktemp``, ``timeout``), and what the driver's report needs.
"""

from __future__ import annotations

import base64
import re
import shlex
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath

from intercede._backends.cloud.driver import Driver, Flavor
from intercede._backends.common import check_container, is_url, read_input
from intercede.exceptions import SpecificationRejectedError
from intercede.models import CopyVars, SubmissionSpec

# A boot script travels in the VM's metadata, which clouds keep small: OpenStack takes 64 KiB of
# user data, OpenNebula reads requests up to xmlrpc-c's default of 512 KiB. Inputs are for
# configuration, not data.
MAX_SCRIPT_BYTES = 256 * 1024

_VARIABLE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# Ends each embedded file. Never a line of base64, whose alphabet has no underscore.
_END = "_INTERCEDE_EOF_"


def check(spec: SubmissionSpec, copies: Sequence[CopyVars], resource: str) -> None:
    """Refuse what no VM can honour, before the cloud is asked anything.

    Raises:
        SpecificationRejectedError: ``spec`` or a copy cannot be honoured.
    """
    for ref in spec.inputs:
        if is_url(ref.source):
            raise SpecificationRejectedError(
                f"input {ref.name!r}: {resource} cannot fetch inputs from URLs"
            )
    if spec.outputs is not None:
        for member in spec.outputs.members:
            if member.destination is not None:
                raise SpecificationRejectedError(
                    f"output {member.pattern!r}: {resource} cannot upload outputs to "
                    "URLs; the payload moves its own output"
                )
            raise SpecificationRejectedError(
                f"output {member.pattern!r}: a VM of {resource} keeps no files for "
                "collection; the payload moves its own output"
            )
        if spec.outputs.include_unlisted:
            raise SpecificationRejectedError(
                f"a VM of {resource} keeps no files for collection"
            )
    check_container(spec, None, resource)
    if spec.resources.queue is not None:
        raise SpecificationRejectedError(
            f"{resource} has no queues: configure a backend per VM flavor instead"
        )
    for environment in (spec.environment, *(copy.environment for copy in copies)):
        for name in environment:
            if not _VARIABLE.fullmatch(name):
                raise SpecificationRejectedError(
                    f"{name!r} is not the name of an environment variable"
                )


def check_fits(spec: SubmissionSpec, flavor: Flavor, resource: str) -> None:
    """Refuse a job bigger than a VM of the configured flavor.

    Raises:
        SpecificationRejectedError: It asks for more CPUs or memory than one VM has.
    """
    wanted = spec.resources
    if flavor.cpus is not None and wanted.cpus > flavor.cpus:
        raise SpecificationRejectedError(
            f"{wanted.cpus} CPUs asked for; a VM of {resource} has {flavor.cpus}"
        )
    if (
        flavor.memory_mb is not None
        and wanted.memory_mb is not None
        and wanted.memory_mb > flavor.memory_mb
    ):
        raise SpecificationRejectedError(
            f"{wanted.memory_mb} MB of memory asked for; "
            f"a VM of {resource} has {flavor.memory_mb} MB"
        )


def read_files(spec: SubmissionSpec) -> dict[str, bytes]:
    """Read the executable, when it is a local file, and the inputs, now.

    The caller may delete its files once ``submit`` returns.

    Returns:
        Each file's content, by where it goes: ``executable``, or ``job/<name>``.

    Raises:
        SpecificationRejectedError: A file cannot be read.
    """
    files: dict[str, bytes] = {}
    if Path(spec.executable).is_file():
        try:
            files["executable"] = Path(spec.executable).read_bytes()
        except OSError as exc:
            raise SpecificationRejectedError(
                f"cannot read the executable {spec.executable}: {exc.strerror}"
            ) from exc
    for ref in spec.inputs:
        files[f"job/{ref.name}"] = read_input(ref)
    return files


def boot_script(
    spec: SubmissionSpec,
    copy: CopyVars,
    files: Mapping[str, bytes],
    driver: Driver,
) -> str:
    """Write the script one copy's VM runs as root at boot.

    It writes the job's files to a private directory, starts the job in the background, so
    the boot can finish, and returns. Once the job has ended, the driver's report tells the
    cloud its exit status, and the VM powers itself off. The job starts with a clean
    environment: the boot's own may hold the cloud's context, this script included.

    Args:
        spec: What every copy shares.
        copy: What this copy has of its own.
        files: From ``read_files``.
        driver: The cloud's driver, for its ``boot`` and ``report``.

    Returns:
        The script.

    Raises:
        SpecificationRejectedError: The script would be too big for a VM's metadata.
    """
    lines = [
        "#!/bin/sh",
        "# An interCEde job, started by the cloud once, as root, at boot.",
        "umask 077",
        'work=$(mktemp -d "${TMPDIR:-/var/tmp}/intercede.XXXXXXXX") || exit 1',
        driver.boot.rstrip("\n"),
        'cd "$work" && mkdir job || exit 1',
    ]
    for path, content in files.items():
        lines.extend(_file(path, content))
    if "executable" in files:
        lines.append("chmod 0700 executable")
    for name, secret in copy.secrets.items():
        lines.extend(_file(f"job/{name}", secret.get_secret_value()))
    for stream in (spec.stdout, spec.stderr):
        if stream and (parent := PurePosixPath(stream).parent) != PurePosixPath("."):
            lines.append(f"mkdir -p {shlex.quote(f'job/{parent}')}")
    lines.extend(
        [
            "(",
            # Whatever happens, the VM reports and powers off: a VM left running costs.
            f"    (cd job && exec {_command(spec, copy)} {_redirections(spec)})",
            "    status=$?",
            *(f"    {line}" for line in driver.report.splitlines()),
            "    poweroff",
            ") </dev/null >/dev/null 2>&1 &",
        ]
    )
    script = "\n".join(lines) + "\n"
    if len(script.encode()) > MAX_SCRIPT_BYTES:
        raise SpecificationRejectedError(
            f"the VM's boot script, which carries the executable, the inputs and the "
            f"secrets, would be {len(script.encode()) // 1024} KiB; "
            f"at most {MAX_SCRIPT_BYTES // 1024} KiB fit in a VM's metadata"
        )
    return script


def _file(path: str, content: bytes) -> list[str]:
    lines = []
    if (parent := PurePosixPath(path).parent) != PurePosixPath("."):
        lines.append(f"mkdir -p {shlex.quote(str(parent))}")
    lines.append(f"base64 -d > {shlex.quote(path)} <<'{_END}'")
    lines.extend(base64.encodebytes(content).decode().splitlines())
    lines.append(_END)
    return lines


def _command(spec: SubmissionSpec, copy: CopyVars) -> str:
    environment = {**spec.environment, **copy.environment}
    parts = [
        "env -i",
        'PATH="$PATH"',
        'HOME="${HOME:-/root}"',
        *(
            shlex.quote(f"{name}={value}")
            for name, value in sorted(environment.items())
        ),
    ]
    if spec.resources.wall_time_s is not None:
        # Past its wall time, the job is stopped (and killed a minute later): it fails with 124.
        parts.append(f"timeout -k 60 {spec.resources.wall_time_s}")
    executable = (
        "../executable"
        if Path(spec.executable).is_file()
        else shlex.quote(spec.executable)
    )
    parts.append(executable)
    parts.extend(shlex.quote(argument) for argument in spec.arguments)
    return " ".join(parts)


def _redirections(spec: SubmissionSpec) -> str:
    stdout = shlex.quote(spec.stdout) if spec.stdout else "../stdout"
    stderr = shlex.quote(spec.stderr) if spec.stderr else "../stderr"
    return f">{stdout} 2>&1" if stdout == stderr else f">{stdout} 2>{stderr}"
