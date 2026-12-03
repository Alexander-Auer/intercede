"""A cloud that boots one VM per job (the "provider" backends of IC-ADR-001).

There is no queue and no filesystem to collect from: each copy of a submission is a VM of its
own, started with a boot script that carries the job (its executable, inputs, secrets and
environment), runs it, reports its exit status where the cloud lets it, and powers the VM off.
The payload moves its own output.

- ``backend``: the backend, joining the modules of its capabilities
- ``jobs``: which handles are ours, and what state their VMs are in (status)
- ``submit``, ``cancel`` (kill and purge): one capability each
- ``staging``: what is refused, and the boot script of a copy
- ``driver``: what the backend needs of a cloud; ``opennebula``: the one driver so far
"""

from __future__ import annotations

from intercede._backends.cloud.backend import CloudBackend

__all__ = ["CloudBackend"]
