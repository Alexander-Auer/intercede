#!/bin/bash
# Start the HTCondor pool, the HTCondor-CE and sshd in the foreground (no systemd), after writing a
# fresh client token and SSH key to the shared credentials folder. Exits as soon as any of them
# stops, so `docker compose` and the healthcheck see the failure.
#
# With ROLE=gateway it is a site's SSH gateway instead: sshd alone, which lets the backend's SSH
# client through to the backend (integration-images.md, rule 6: one image, the role picks).
set -euo pipefail

ROLE="${ROLE:-backend}"

CREDENTIALS="${CREDENTIALS_DIR:-/shared/credentials/htcondor}"
IDENTITY="${CLIENT_IDENTITY:-submituser@users.htcondor.org}"
SSH_CREDENTIALS="${SSH_CREDENTIALS_DIR:-/shared/credentials/ssh-htcondor}"
# How the harness on the host reaches sshd (compose.yml publishes it there).
PUBLISHED_AS="${PUBLISHED_AS:-[127.0.0.1]:2223}"
SSH_USER=dirac
# The gateway's: where it writes the `ssh-jump-htcondor` stack's credentials, and how the harness
# reaches it.
JUMP_CREDENTIALS="${JUMP_CREDENTIALS_DIR:-/shared/credentials/ssh-jump-htcondor}"
GATEWAY_PUBLISHED_AS="${GATEWAY_PUBLISHED_AS:-[127.0.0.1]:2224}"
BACKEND_HOST="${BACKEND_HOST:-backend}"

# The gateway starts once the backend is healthy (compose.yml `depends_on`), so the backend's key
# and host key are in its credentials folder. It lets in the same key, as a site's gateway takes
# the login of its submit host, and the client must know both host keys: its own as the harness
# reaches it, the backend's under the name the gateway reaches it by.
gateway() {
    ssh-keygen -q -t ed25519 -N '' -f /etc/ssh/ssh_host_ed25519_key <<<y >/dev/null
    install -d -m 0700 -o "$SSH_USER" -g "$SSH_USER" "/home/$SSH_USER/.ssh"
    install -m 0600 -o "$SSH_USER" -g "$SSH_USER" \
        "$SSH_CREDENTIALS/id_ed25519.pub" "/home/$SSH_USER/.ssh/authorized_keys"
    install -d -m 0755 "$JUMP_CREDENTIALS"
    install -m 0644 "$SSH_CREDENTIALS/id_ed25519" "$JUMP_CREDENTIALS/id_ed25519"
    {
        echo "$GATEWAY_PUBLISHED_AS $(cut -d' ' -f1,2 /etc/ssh/ssh_host_ed25519_key.pub)"
        echo "$BACKEND_HOST $(cut -d' ' -f2,3 "$SSH_CREDENTIALS/known_hosts")"
    } > "$JUMP_CREDENTIALS/known_hosts"
    chmod 0644 "$JUMP_CREDENTIALS/known_hosts"
    exec /usr/sbin/sshd -D -e
}

case "$ROLE" in
    backend) ;;
    gateway) gateway ;;
    *) echo "ROLE must be backend or gateway, not '$ROLE'" >&2; exit 1 ;;
esac

# The CE has no condor_ce_* wrapper for these two tools: run them with the CE's configuration.
ce() { CONDOR_CONFIG=/etc/condor-ce/condor_config "$@"; }

# The CE signs ID tokens with its pool key. Create a new one at every start: credentials are
# throwaway and never part of the image (integration-images.md, rule 7).
install -d -m 0700 -o root -g root /etc/condor-ce/passwords.d
rm -f /etc/condor-ce/passwords.d/POOL
openssl rand -base64 48 | tr -d '\n' | ce condor_store_cred add -c -i - >/dev/null

# The client's token, readable by everyone: the harness on the host copies it to a private file
# itself (integration-stacks.md, rule 6).
install -d -m 0755 "$CREDENTIALS"
ce condor_token_create -identity "$IDENTITY" > "$CREDENTIALS/token"
chmod 0644 "$CREDENTIALS/token"

# The SSH client's key and the host key to expect, for `ssh-htcondor`; readable by everyone, as
# the token is.
ssh-keygen -q -t ed25519 -N '' -f /etc/ssh/ssh_host_ed25519_key <<<y >/dev/null
install -d -m 0755 "$SSH_CREDENTIALS"
rm -f "$SSH_CREDENTIALS/id_ed25519" "$SSH_CREDENTIALS/id_ed25519.pub"
ssh-keygen -q -t ed25519 -N '' -C "$SSH_USER@intercede-test" -f "$SSH_CREDENTIALS/id_ed25519"
chmod 0644 "$SSH_CREDENTIALS/id_ed25519"
echo "$PUBLISHED_AS $(cut -d' ' -f1,2 /etc/ssh/ssh_host_ed25519_key.pub)" \
    > "$SSH_CREDENTIALS/known_hosts"
chmod 0644 "$SSH_CREDENTIALS/known_hosts"
install -d -m 0700 -o "$SSH_USER" -g "$SSH_USER" "/home/$SSH_USER/.ssh"
install -m 0600 -o "$SSH_USER" -g "$SSH_USER" \
    "$SSH_CREDENTIALS/id_ed25519.pub" "/home/$SSH_USER/.ssh/authorized_keys"

condor_master -f &                          # the pool
pool_pid=$!
/usr/share/condor-ce/condor_ce_startup -f & # the CE (checks its config, then runs its master)
ce_pid=$!
/usr/sbin/sshd -D -e > >(sed -u "s/^/[sshd] /") 2>&1 &
sshd_pid=$!

# Daemon logs to stdout, so `docker compose logs` holds them all (integration-stacks.md, rule 4).
# HTCondor daemons can only log to files, and cannot open /dev/stdout as that file: they switch
# from root to the condor user, which may not reopen root's stdout. So the files are followed
# instead. `tail -F` waits for files that do not exist yet and prints a header per file.
follow() {
    local tag="$1" dir="$2"; shift 2
    tail -n +1 -F "${@/#/$dir/}" 2>/dev/null | sed -u "s/^/[$tag] /" &
}
follow pool /var/log/condor MasterLog CollectorLog NegotiatorLog SchedLog StartLog \
    SharedPortLog ShadowLog StarterLog.slot1_1 StarterLog.slot1_2 StarterLog.slot1_3 StarterLog.slot1_4
follow ce /var/log/condor-ce MasterLog CollectorLog SchedLog JobRouterLog SharedPortLog AuditLog

trap 'kill "$pool_pid" "$ce_pid" "$sshd_pid" 2>/dev/null; wait' TERM INT
status=0
wait -n "$pool_pid" "$ce_pid" "$sshd_pid" || status=$?
echo "a daemon stopped (exit $status); stopping the container" >&2
kill "$pool_pid" "$ce_pid" "$sshd_pid" 2>/dev/null || true
exit "$status"
