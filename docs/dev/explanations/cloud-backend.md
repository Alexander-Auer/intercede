# The cloud backend

A cloud boots one VM per job. There is no queue, and no file system that interCEde can collect
from once the VM is gone: the payload moves its own output, as a pilot does. So the cloud backend
submits, reports status, kills and purges, and refuses any output left for collection at submit.

It follows DIRAC's `CloudComputingElement`, which starts VMs through Apache libcloud. DIRAC's
`CloudProviders/OpenNebula.py` is not a second CE but a libcloud driver for OpenNebula 6, which
libcloud's own OpenNebula driver (OCCI, OpenNebula 3) cannot reach.

## A driver per cloud, not libcloud

The backend is the same on every cloud: what a submission may ask for, the boot script, which
handles are its own. What differs is the cloud's API, behind a small driver seam
(`_backends/cloud/driver.py`): start a VM with a boot script, say what state VMs are in. The
`driver` setting chooses one. OpenNebula is the only driver so far, the only cloud we can run in a
stack.

libcloud would not help there. Its OpenNebula driver cannot reach OpenNebula 6 or 7, so we would
write the driver ourselves, as DIRAC did. And libcloud's node model has no place for what makes
the status right on OpenNebula: the exit status a VM reports through OneGate, and what a destroyed
VM leaves behind. The OpenNebula driver uses the standard library's XML-RPC client, so the backend
needs no new dependency. A driver for OpenStack, through libcloud or openstacksdk, would fit the
same seam.

## The job travels in the VM's context

On OpenNebula, the job goes in the VM's context as `START_SCRIPT_BASE64`. one-context, which every
OpenNebula image has, runs it as root at boot. The script writes the job's files (the executable,
the inputs, the copy's secrets with mode 0600) to a private directory, starts the job in the
background so the boot can finish, and returns. Once the job has ended, it reports the exit
status and powers the VM off. The job starts with a clean environment, since the boot's own holds
the VM's context, and with it the script and its secrets.

Every copy gets a script of its own, so a secret never reaches another copy. A VM's context is
metadata, which clouds keep small, so the script is limited to 256 KiB: inputs are for
configuration, not data.

An extra context given when a template is instantiated replaces the template's own. So the driver
reads the template's context (an SSH key, the network setup) and sends it back with the job added.
The image (`vm_image`) replaces the template's disks, and `vm_networks` its NICs.

## States

DIRAC reads a stopped VM as done, every other VM as running, and cannot tell a job that failed
from one that succeeded. interCEde can: the boot script sends the job's exit status to OneGate,
OpenNebula's service for VMs to report to, as `INTERCEDE_EXIT_STATUS` in the VM's user template.

| The VM | interCEde | DIRAC |
| --- | --- | --- |
| pending, held, booting | Waiting | Running |
| running | Running | Running |
| reported exit status 0, whatever its state now | Done | Done (when stopped) |
| reported another exit status | Failed | Done (when stopped) |
| powered off without reporting (OneGate out of its reach) | Done | Done |
| destroyed before it reported | Aborted | Deleted |
| failed to boot | Failed | Running |
| stopped or suspended by the site | Waiting | Running |
| not listed, or not this user's | Unknown | Deleted |

A VM needs to reach OneGate for its job to read as failed. Without it, every finished job reads
done, as on DIRAC.

## Kill and purge

Both destroy VMs, which on OpenNebula means `terminate-hard`. A VM that powered itself off still
holds its host's memory and the project's quota until it is destroyed, as DIRAC's
`cleanupPilots` deals with on every cycle. So `purge` is part of the normal flow: it destroys
every VM not destroyed yet, and a purged job keeps reading as it ended. `kill` destroys only VMs
whose job is still active; one whose job has reported is left to power itself off.

DIRAC also destroys, on every cycle, every VM of its own older than a maximum lifetime, found by
name, to catch VMs it lost track of. interCEde keeps no state, so it cannot know which VMs are
lost; the consumer purges the handles it holds. A VM whose submit was never recorded is limited
by its own boot script instead: with `wall_time_s`, the job is stopped when it runs out, and the
VM powers itself off. Every VM is named `intercede-<random>`, so an operator can find them.

## What the integration stack plays

The `opennebula` stack runs the real API, scheduler and OneGate, but no VM boots: its host is
OpenNebula's dummy driver. `vm-runner.py` in the image plays each VM, as
[the stack reference](../reference/integration-stacks.md#a-cloud-without-real-vms) describes. So
the stack tests everything the backend does, and the boot script as one-context runs it, but not
an image or one-context itself.
