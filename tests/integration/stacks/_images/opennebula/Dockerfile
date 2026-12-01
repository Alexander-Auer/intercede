# An OpenNebula front end with a stand-in hypervisor, for the `opennebula` stack.
# Rules: docs/dev/reference/integration-images.md
#
# The cloud's API (oned's XML-RPC) and OneGate are the real ones. The host is OpenNebula's own
# dummy driver, so no VM really boots; vm-runner.py plays each VM instead: it runs the boot script
# the VM was given, as OpenNebula's contextualization would, and powers the VM off when the script
# asks to. All of it runs in this one container, started by entrypoint.sh (no systemd).
FROM almalinux:9

# Shared by every version, so above the ARGs: an ARG is part of the cache key of each later RUN.
# dnf leaves a mirror slower than minrate after `timeout` seconds, instead of finishing on it.
RUN printf '%s\n' 'fastestmirror=True' 'max_parallel_downloads=10' 'minrate=1M' 'timeout=15' \
      >> /etc/dnf/dnf.conf
# xmlrpc-c's C++ libraries, which oned needs, are in CRB. The metadata stays cached on purpose:
# the install below reuses it instead of downloading it again.
RUN set -eux; \
    dnf install -y epel-release dnf-plugins-core; \
    dnf config-manager --set-enabled crb

# Leading edge, updated by Renovate (the `opennebula` group in renovate.json). OpenNebula tags its
# releases `release-<version>`; the Community Edition's packages are in a repository per series.
# renovate: datasource=github-tags depName=OpenNebula/one versioning=regex:^release-(?<major>\d+)\.(?<minor>\d+)\.(?<patch>\d+)$
ARG ONE_VERSION=release-7.4.1

# Long-term-support anchor, updated by hand: no `# renovate:` comment. 6.10 is OpenNebula's LTS;
# 6.10.0.1 is its last Community Edition release.
ARG ONE_LTS_VERSION=6.10.0.1

# Which of the two to build: `latest` or `lts`, from the stack's `versions` (compose passes it).
ARG BACKEND_VERSION=latest

RUN set -eux; \
    case "$BACKEND_VERSION" in \
        latest) version="${ONE_VERSION#release-}" ;; \
        lts)    version="${ONE_LTS_VERSION}" ;; \
        *)      echo "BACKEND_VERSION must be latest or lts, not '$BACKEND_VERSION'" >&2; exit 1 ;; \
    esac; \
    series="$(echo "$version" | cut -d. -f1,2)"; \
    printf '%s\n' '[opennebula]' 'name=OpenNebula Community Edition' \
        "baseurl=https://downloads.opennebula.io/repo/${series}/AlmaLinux/9/\$basearch" \
        'enabled=1' 'gpgcheck=1' 'repo_gpgcheck=1' \
        'gpgkey=https://downloads.opennebula.io/repo/repo2.key' \
        > /etc/yum.repos.d/opennebula.repo; \
    dnf install -y "opennebula-${version}" "opennebula-tools-${version}" \
        "opennebula-gate-${version}" python3 rubygem-sqlite3; \
    dnf clean all; \
    rm -rf /var/cache/dnf

# The dummy drivers ship commented out: oned.conf and monitord.conf each take one more driver.
# OpenNebula 6 does not monitor a dummy system datastore, and its dummy host's monitor needs
# Ruby's sqlite3 (installed above), which a real host brings with its node package.
# Logs go to stdout and stderr (integration-stacks.md, rule 4). The dummy transfer driver reports
# no size for the system datastore, and a datastore without free space gets no VMs, so it reports
# one. OneGate listens where the VMs reach it: here, since vm-runner.py plays them here. oned logs
# each API call at its default level, and vm-runner.py asks every second, so it logs at INFO. The
# scheduler places VMs within a second (10 s in 7, 15 s in 6 by default), which keeps tests short.
RUN set -eux; \
    sed -i 's/DEBUG_LEVEL *= *3/DEBUG_LEVEL = 2/; s/^SCHED_MAX_WND_TIME *=.*/SCHED_MAX_WND_TIME = 1/' \
        /etc/one/oned.conf; \
    sed -i 's/ -s shared,/ -s dummy,shared,/' /etc/one/oned.conf; \
    [ ! -f /etc/one/sched.conf ] || sed -i 's/^SCHED_INTERVAL *=.*/SCHED_INTERVAL = 1/' /etc/one/sched.conf; \
    printf '%s\n' \
        'VM_MAD = [ NAME = "dummy", SUNSTONE_NAME = "Testing", EXECUTABLE = "one_vmm_dummy", TYPE = "xml" ]' \
        'ONEGATE_ENDPOINT = "http://127.0.0.1:5030"' \
        >> /etc/one/oned.conf; \
    printf '%s\n' \
        'IM_MAD = [ NAME = "dummy", SUNSTONE_NAME = "Dummy", EXECUTABLE = "one_im_sh", ARGUMENTS = "-r 3 -t 15 -w 90 dummy", THREADS = 0 ]' \
        >> /etc/one/monitord.conf; \
    find /etc/one -name '*.conf' -exec sed -i 's/SYSTEM *= *"file"/SYSTEM = "std"/I' {} +; \
    sed -i "s/:system: 'file'/:system: 'std'/" /etc/one/onegate-server.conf; \
    printf '%s\n' '#!/bin/sh' 'cat > /dev/null' \
        'echo USED_MB=0' 'echo TOTAL_MB=102400' 'echo FREE_MB=102400' \
        > /var/lib/one/remotes/tm/dummy/monitor

COPY entrypoint.sh /usr/local/bin/entrypoint.sh
COPY vm-runner.py /usr/local/bin/vm-runner.py
COPY poweroff /usr/local/lib/vm-runner/bin/poweroff

# oned's XML-RPC API; OneGate stays inside the container.
EXPOSE 2633

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
