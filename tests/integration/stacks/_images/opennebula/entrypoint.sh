#!/bin/bash
# Start the OpenNebula front end in the foreground (no systemd): oned, OneGate and vm-runner.py,
# which plays the VMs. On the first start, give the cloud a dummy host, an image, a template (the
# flavor), a network and the user `dirac`; at every start, give `dirac` a fresh password and
# write it to the shared credentials folder. Exits as soon as one of them stops, so
# `docker compose` and the healthcheck see the failure.
set -euo pipefail

CREDENTIALS="${CREDENTIALS_DIR:-/shared/credentials/opennebula}"
export ONE_AUTH=/var/lib/one/.one/one_auth

admin() { runuser -u oneadmin -- "$@"; }
random() { python3 -c 'import secrets; print(secrets.token_hex(24))'; }

install -d -o oneadmin -g oneadmin /var/log/one /var/lock/one /var/run/one
rm -f /var/lock/one/one # left by a container that was stopped, not shut down

admin oned -f &
pids=($!)
# OpenNebula 6 schedules in a daemon of its own; from 7 on, oned runs its scheduler itself.
if command -v mm_sched >/dev/null; then
    admin mm_sched &
    pids+=($!)
fi
until admin onezone list >/dev/null 2>&1; do sleep 1; done

if [ ! -e /var/lib/one/.intercede-ready ]; then
    admin onehost create dummy0 -i dummy -v dummy
    # The dummy drivers keep images and disks nowhere: there is nothing to copy for them.
    printf '%s\n' 'TM_MAD = "dummy"' 'DS_MAD = "dummy"' > /tmp/dummy-ds
    for datastore in 0 1 2; do admin onedatastore update "$datastore" /tmp/dummy-ds --append; done
    image=$(admin oneimage create --datastore default --name alma9 --type OS --size 1024 \
        --path /etc/hostname --no_check_capacity | awk '{print $2}')
    # A tenth of a CPU each, so the one dummy host takes every VM a test run starts.
    printf '%s\n' 'NAME = "small"' 'CPU = "0.1"' 'VCPU = "1"' 'MEMORY = "512"' \
        "DISK = [ IMAGE_ID = \"$image\" ]" > /tmp/small
    template=$(admin onetemplate create /tmp/small | awk '{print $2}')
    printf '%s\n' 'NAME = "public"' 'VN_MAD = "dummy"' 'BRIDGE = "br0"' \
        'AR = [ TYPE = "IP4", IP = "10.0.0.10", SIZE = "250" ]' > /tmp/public
    network=$(admin onevnet create /tmp/public | awk '{print $2}')
    # Others may use them: `dirac` is not their owner, as on a real cloud.
    admin oneimage chmod "$image" 604
    admin onetemplate chmod "$template" 604
    admin onevnet chmod "$network" 604
    admin oneuser create dirac "$(random)" >/dev/null
    touch /var/lib/one/.intercede-ready
fi

# The client's key and secret, readable by everyone: the harness on the host reads them
# (integration-stacks.md, rule 6). A new secret at every start: credentials are throwaway.
secret=$(random)
admin oneuser passwd dirac "$secret"
install -d -m 0755 "$CREDENTIALS"
printf '%s\n' dirac > "$CREDENTIALS/key"
printf '%s\n' "$secret" > "$CREDENTIALS/secret"
chmod 0644 "$CREDENTIALS/key" "$CREDENTIALS/secret"

admin ruby /usr/lib/one/onegate/onegate-server.rb &
pids+=($!)
python3 -u /usr/local/bin/vm-runner.py &
pids+=($!)

trap 'kill "${pids[@]}" 2>/dev/null; wait' TERM INT
status=0
wait -n "${pids[@]}" || status=$?
echo "a daemon stopped (exit $status); stopping the container" >&2
kill "${pids[@]}" 2>/dev/null || true
exit "$status"
