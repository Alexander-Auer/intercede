#!/usr/bin/env python3
"""Play the VMs on the dummy host: run each one's boot script, as its contextualization would.

The dummy driver takes a VM through its states but runs nothing. In a real VM, one-context runs
the VM's START_SCRIPT_BASE64 as root, from the directory its context disk is mounted on (which
holds the OneGate token.txt), with the context's variables in its environment (one-apps:
context-linux/src/etc/one-context.d/net-97-start-script). Here the script runs the same way,
with the token oned wrote for the VM, but as an unprivileged user of the VM's own (`vm<id>`),
never as root in the container. Its `poweroff` asks this runner to power the VM off, as a
guest's own poweroff does on a real cloud. Once OpenNebula powers a VM off or destroys it, every
process of the VM's user is stopped: a VM that is gone runs nothing.

Stdlib only: it runs on the image's system Python.
"""

from __future__ import annotations

import base64
import os
import pathlib
import pwd
import re
import signal
import subprocess
import threading
import time
import xml.etree.ElementTree as ET
import xmlrpc.client

ACTIVE = "3"  # STATE
RUNNING = "3"  # LCM_STATE, while ACTIVE
GUESTS = pathlib.Path("/var/lib/vm-runner")
SHIM = "/usr/local/lib/vm-runner/bin"  # its `poweroff` comes first on the guest's PATH
AUTH = pathlib.Path("/var/lib/one/.one/one_auth").read_text().strip()
API = xmlrpc.client.ServerProxy("http://127.0.0.1:2633/RPC2")


def log(message: str) -> None:
    print(f"[vm-runner] {message}", flush=True)


def vms() -> dict[str, ET.Element]:
    """Every VM that is not DONE, of every user, with its template."""
    ok, body, *_ = API.one.vmpool.infoextended(AUTH, -2, -1, -1, -1)
    if not ok:
        raise RuntimeError(body)
    # From oned in this container; expat limits entity expansion (2.4 and later).
    pool = ET.fromstring(body)  # noqa: S314
    return {vm.findtext("ID", ""): vm for vm in pool.findall("VM")}


class Guest:
    """What runs in one VM: its boot script, and whatever that started."""

    def __init__(self, vm_id: str, vm: ET.Element) -> None:
        self.vm_id = vm_id
        self.home = GUESTS / vm_id
        self.user = f"vm{vm_id}"
        context = vm.find("TEMPLATE/CONTEXT")
        self.context = (
            {c.tag: c.text or "" for c in context} if context is not None else {}
        )

    def start(self) -> None:
        script = self.context.get("START_SCRIPT_BASE64")
        if script is None:
            log(f"vm {self.vm_id}: no start script, nothing runs")
            return
        subprocess.run(  # noqa: S603  (fixed arguments)
            [
                "/usr/sbin/useradd",
                "--system",
                "--no-create-home",
                "--home-dir",
                str(self.home),
                "--shell",
                "/bin/sh",
                self.user,
            ],
            check=True,
        )
        mount = self.home / "context"  # where a real VM mounts its context disk
        mount.mkdir(parents=True)
        token = pathlib.Path(f"/var/lib/one/vms/{self.vm_id}/token.txt")
        if token.is_file():
            (mount / "token.txt").write_bytes(token.read_bytes())
        start = self.home / "start-script"
        start.write_bytes(base64.b64decode(script))
        start.chmod(0o755)
        account = pwd.getpwnam(self.user)
        for path in (self.home, mount, *mount.iterdir(), start):
            os.chown(path, account.pw_uid, account.pw_gid)
        self.home.chmod(0o700)
        environment = {
            **self.context,
            "PATH": f"{SHIM}:/usr/local/bin:/usr/bin:/bin",
            "HOME": str(self.home),
            "VM_RUNNER_HOME": str(
                self.home
            ),  # how the `poweroff` stand-in finds its VM
        }
        process = subprocess.Popen(  # noqa: S603  (the VM's own script, in its own user)
            [str(start)],
            cwd=mount,
            env=environment,
            user=self.user,
            group=account.pw_gid,
            extra_groups=[],
            start_new_session=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
        )
        threading.Thread(target=self._console, args=(process,), daemon=True).start()
        log(f"vm {self.vm_id}: start script running")

    def _console(self, process: subprocess.Popen[bytes]) -> None:
        assert process.stdout is not None
        for line in process.stdout:
            log(f"vm {self.vm_id}: {line.decode(errors='replace').rstrip()}")
        log(f"vm {self.vm_id}: start script exited {process.wait()}")

    def asked_to_power_off(self) -> bool:
        return (self.home / "poweroff").exists()

    def stop(self) -> None:
        """Stop every process of the VM's user: a VM that is gone runs nothing."""
        try:
            uid = pwd.getpwnam(self.user).pw_uid
        except KeyError:
            return  # it never ran anything
        # A boot script may start its work in a session of its own, out of reach of a process
        # group, so the VM's processes are found by their user. Reading /proc/<pid>/status
        # needs no ptrace, which a container does not have.
        for entry in pathlib.Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            try:
                status = (entry / "status").read_text()
            except OSError:
                continue  # gone already
            found = re.search(r"^Uid:\s+(\d+)", status, re.MULTILINE)
            if found and int(found.group(1)) == uid:
                try:
                    os.kill(int(entry.name), signal.SIGKILL)
                except ProcessLookupError:
                    pass


def main() -> None:
    GUESTS.mkdir(parents=True, exist_ok=True)
    guests: dict[str, Guest] = {}
    stopped: set[str] = set()
    log("watching the dummy host's VMs")
    while True:
        try:
            current = vms()
        except (OSError, RuntimeError, xmlrpc.client.Error) as exc:
            log(f"cannot list the VMs: {exc}")
            time.sleep(2)
            continue
        for vm_id, vm in current.items():
            booted = (
                vm.findtext("STATE") == ACTIVE and vm.findtext("LCM_STATE") == RUNNING
            )
            if booted and vm_id not in guests:
                guests[vm_id] = Guest(vm_id, vm)
                try:
                    guests[vm_id].start()
                except (OSError, subprocess.CalledProcessError) as exc:
                    log(f"vm {vm_id}: cannot start its script: {exc}")
        for vm_id, guest in guests.items():
            if vm_id in stopped:
                continue
            vm = current.get(vm_id)
            if guest.asked_to_power_off():
                log(f"vm {vm_id}: powering off, as its guest asked")
                API.one.vm.action(AUTH, "poweroff", int(vm_id))
            elif vm is not None and vm.findtext("STATE") == ACTIVE:
                continue  # still up
            else:
                log(f"vm {vm_id}: no longer running, stopping what it started")
            guest.stop()
            stopped.add(vm_id)
        time.sleep(1)


if __name__ == "__main__":
    main()
