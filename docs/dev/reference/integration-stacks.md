# Integration stacks

## Words used here

- **Stack**: one backend that the tests run against, for example `htcondor` or `ssh-slurm`. Each
  stack is one entry in `tests/integration/stacks.yml`.
- **Compose environment**: the `compose.yml` file that starts the backend containers. It is
  usually in `stacks/<id>/`. Several stacks can share one (see `compose` below).
- **Configuration**: one way to set up the backend, for example `basic`. It is a folder
  `config/<name>/` with the backend's config files and `intercede-client.toml`, which tells the
  tests how to connect.
- **CI job**: one stack, with one configuration, at one backend version.

## Files

```
tests/integration/
├── stacks.yml              # list of stacks; CI creates its jobs from this file
├── conftest.py             # pytest fixtures: stack, stack_dir, client_config
├── generate_matrix.py      # turns stacks.yml into the list of CI jobs
├── test_manifest.py        # checks stacks.yml and the stack folders (no Docker needed)
└── stacks/
    ├── _template/          # copy this to start a new stack
    ├── _images/            # Dockerfiles (see integration-images.md)
    ├── htcondor/           # a stack, and the compose environment it shares with three more
    │   ├── compose.yml
    │   └── config/basic/   # backend config files + intercede-client.toml
    ├── ssh-htcondor/
    │   └── config/basic/   # intercede-client.toml only (connects over SSH)
    ├── ssh-jump-htcondor/
    │   └── config/basic/   # intercede-client.toml only (connects over SSH, through a jump host)
    ├── local-htcondor/
    │   └── config/basic/   # intercede-client.toml only (runs inside the container)
    ├── slurm/              # a compose environment shared by two stacks
    │   ├── compose.yml
    │   └── config/basic/   # backend config files only (slurm.conf, cgroup.conf)
    ├── ssh-slurm/
    │   └── config/basic/   # intercede-client.toml only (connects over SSH)
    └── local-slurm/
        └── config/basic/   # intercede-client.toml only (runs inside the container)
```

## `stacks.yml` fields

| Field | Required | Meaning |
| --- | --- | --- |
| `id` | yes | Name of the stack. Its client config is in `stacks/<id>/config/`. |
| `compose` | no | Folder in `stacks/` with the `compose.yml` to use. Default: the `id`. |
| `configs` | yes | Configuration names, folders in `config/`. Start with `[basic]`. |
| `versions` | no | Backend versions to test, for example `[lts, latest]`. Default: `[latest]`. |
| `markers` | yes | `pytest -m` expression that selects the tests for this stack. |
| `exec_in_container` | no | `true`: run pytest inside the backend container. Default: `false`. |
| `workers` | no | How many tests run at the same time (pytest-xdist). Default: `4`. Set `1` for a backend that cannot take several jobs at once. |

## When a stack gets CI jobs

A stack can be listed in `stacks.yml` before its files exist, for example while the pull request
that adds it is still open. `generate_matrix.py` creates CI jobs for a stack only when both of
these exist:

- `stacks/<compose>/compose.yml`
- `stacks/<id>/config/`

Otherwise it prints a notice and skips the stack.

## Sharing a compose environment

`ssh-slurm` and `local-slurm` test the same Slurm cluster. The only difference is how interCEde
connects to it. Both set `compose: slurm`, so both start `stacks/slurm/compose.yml`. Each stack has
its own `intercede-client.toml`.

`htcondor`, `ssh-htcondor`, `ssh-jump-htcondor` and `local-htcondor` share
`stacks/htcondor/compose.yml` the same way, but test two backends: `htcondor` submits to the
HTCondor-CE from the host, and the other three run the composed backend on the pool's own schedd
behind that CE. `ssh-htcondor` logs in over SSH, `local-htcondor` runs in the container, and
`ssh-jump-htcondor` logs in over SSH through a jump host.

The jump host is the compose environment's `gateway` service: the same image, started with
`ROLE=gateway`, so it runs only sshd. Only the gateway's port is published. The client reaches
`backend` through it, by the name the stack's network gives that service, as a site's submit host
is reached only through its gateway. The gateway accepts the key the backend creates, and writes
the stack's `known_hosts` with both host keys.

Two compose environments can run on one laptop at once, so each publishes its sshd on a port of
its own: 2222 for Slurm, 2223 for HTCondor, and 2224 for HTCondor's gateway.

`local-slurm` uses the markers `scheduler and slurm and not ssh`. Without `and not ssh`, the SSH
tests would run in both jobs. Add the same `and not ssh` to every new `local-*` stack.

## A cloud without real VMs

The `opennebula` stack runs a real OpenNebula front end: its XML-RPC API, its scheduler and
OneGate, which a VM uses to report to the cloud. Its one host uses OpenNebula's dummy driver, so
no VM boots. `_images/opennebula/vm-runner.py` plays each VM instead: once OpenNebula says a VM
runs, it runs the VM's `START_SCRIPT_BASE64` as OpenNebula's contextualization does in a real VM,
with the VM's context variables and OneGate token, as an unprivileged user of that VM's own. The
script's `poweroff` powers the VM off through the API, as a guest's own poweroff does. Once a VM
is powered off or destroyed, every process of its user is stopped. `test_opennebula.py` checks
that the stand-in does this.

## `exec_in_container: true`

pytest runs inside the backend container, and interCEde talks to the scheduler directly, without
SSH. For this to work:

- the image contains Python and what the suite needs (`/opt/suite` in the Slurm and HTCondor-CE
  images);
- `compose.yml` mounts the repository read-only and starts there (`working_dir`), so the tests are
  the ones you have checked out;
- pytest runs as a normal user, not root, because HTCondor and Slurm refuse to run jobs as root
  (`dirac` in both images).

## Rules for a stack

Review checks these rules. `test_manifest.py` checks the file layout.

1. **It runs locally.** One `docker compose up --wait` starts it on a laptop, exactly as in CI.
2. **Every service has a healthcheck.** `up --wait` waits for the healthchecks. Do not use
   `sleep` and retry loops.
3. **No systemd.** Start daemons with a simple entrypoint script, in the foreground. systemd
   containers break easily on GitHub runners.
4. **Logs go to stdout/stderr.** On failure, CI saves only `docker compose logs`. If a daemon can
   only write to a file, use `/dev/stdout` as that file.
5. **Images come from `stacks/_images/`.** See [image rules](integration-images.md).
6. **Credentials are created when the container starts.** Never commit them. Write them, readable
   by everyone, to the `./credentials` bind mount, in `credentials/<id>/`. Do not use a Docker
   named volume: it belongs to root, so pytest on the host cannot read it. These are throwaway test
   credentials. The tests copy any file that needs strict permissions (0400/0600) to a private
   folder.
7. **A new configuration is a new folder.** Backend config and `intercede-client.toml` change
   together, in `config/<name>/`. To test something else (another auth method, queue, ...), add
   a new folder and a new name in `configs`. Do not change `basic`.
8. **The stack is listed in `stacks.yml`.** CI needs nothing else. You do not change the
   workflow.
9. **The host can reach it** (only when `exec_in_container` is `false`). Publish the backend port
   on `localhost` (compose `ports:`) and put the same `host:port` in `intercede-client.toml`. A
   TLS certificate must be valid for the name the client uses: create it for both the compose
   hostname and `localhost`. Its CA needs the `keyUsage` extension: Python 3.13 and later refuse
   a CA without it, such as the one `arcctl test-ca` makes. Write the CA in the `X509_CERT_DIR`
   layout to `certificates/` in the credentials folder: the tests then set `X509_CERT_DIR` to it.

A stack can land before its backend. Until the registry has a backend for the stack's `kind`, the
shared suite is skipped on it, with the reason, and only the stack's own tests run.

## pytest options and fixtures

Defined in `tests/conftest.py` (options) and `tests/integration/conftest.py` (fixtures):

| Name | Type | Meaning |
| --- | --- | --- |
| `--stack` | option | Stack `id` to test. Without it, tests that need a stack are skipped. |
| `--config` | option | Configuration name. Default: `basic`. |
| `stack` | fixture | The stack's entry from `stacks.yml`. |
| `stack_dir` | fixture | Folder with the stack's `compose.yml`. |
| `client_config` | fixture | The stack's `intercede-client.toml`, already parsed. For type `ssh-key`, `[backend]` also gets the `known_hosts` file the stack created when it started. |
| `refusals` | fixture | What `[refusals]` in `intercede-client.toml` says the backend cannot honour: `containers`, `url_inputs`, `url_outputs`. The shared suite checks each is refused at submit. |
| `credentials` | fixture | A credential provider holding what `[credentials]` points to (types: `token`, `ssh-key`, `api-key`). Skips the test on a stack that needs none. |
| `backend_credentials` | fixture | What a backend is built with: `credentials`, or an empty provider on a stack that needs none. |
| `backend` | fixture | The backend `[backend]` describes, built by the registry and open. |
| `credential` | fixture | The credential `[credentials]` points to, read from the stack's credentials folder. |
| `rejected_credentials` | fixture | A provider holding a credential of the right kind that the resource rejects. |
| `unreachable_config` | fixture | `[backend]`, pointed at a closed port, as when the resource is down. |
| `output_retriever`, `killable`, `purgeable`, `diagnosable` | fixture | The backend as that capability; skips the test when the backend does not have it. |
| `transport`, `remote`, `here` | fixture | A composed backend's transport on its own, an empty directory on the resource and one on this host; what `test_transport.py` runs on. |

If `intercede-client.toml` is missing, the test fails in CI (when `$CI` is set) and is skipped
locally. In CI, a job where every test is skipped would look green but test nothing.

Markers, defined in `pyproject.toml`: `contract`, `remote`, `scheduler`, `cloud`, `arc`, `htcondor`,
`slurm`, `ssh`, `opennebula`, `destructive_fetch`.

Tests marked `contract` are the shared suite and run on every stack: with `--stack`, they get the
markers that the stack's `markers` expression asks for, so `-m "<markers>"` selects them. The
other markers select tests for behaviour only some backends have.

A stack can land before its backend. Until the registry has a backend for the stack's `kind`, the
shared suite is skipped on it, with the reason, and only the stack's own tests run.
