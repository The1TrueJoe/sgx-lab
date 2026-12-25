#!/bin/sh
# enroll.sh BOARD LEASE: add the lab's ssh public key to BOARD's root authorized_keys, from a machine whose
# key the board already accepts. LEASE is your lab lease on BOARD (sgx-lab lease acquire BOARD ...), or
# FORCE=1 when the board's owner says so. One small write to the board's root filesystem, once.
set -eu
B=$1 L=${2:-}
LAB=${SGXLAB_SSH:?set SGXLAB_SSH}
APP=${SGXLAB_APP:-/srv/sgx-lab/app}
case $B$L in *[!A-Za-z0-9_.-]*) echo "bad board or lease name"; exit 2 ;; esac
if [ "${FORCE:-}" != 1 ]; then
	[ -n "$L" ] || { echo "give your lease id on $B (or FORCE=1)"; exit 2; }
	lb=$(ssh -o BatchMode=yes "$LAB" "$APP/bin/sgx-lab lease show '$L' --box-only") || { echo "no lease $L"; exit 1; }
	[ "$lb" = "$B" ] || { echo "$L is a lease on ${lb:-nothing}, not $B: not touching it"; exit 1; }
fi
ip=$(ssh -o BatchMode=yes "$LAB" "$APP/bin/sgx-lab find '$B'")
case $ip in *[!0-9.]* | "") echo "$B not found: $ip"; exit 1 ;; esac
key=$(ssh -o BatchMode=yes "$LAB" 'cat ~/.ssh/id_ed25519.pub')
body=$(echo "$key" | cut -d' ' -f2)
case $body in *[!A-Za-z0-9+/=]* | "") echo "unexpected lab key"; exit 1 ;; esac
ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR root@"$ip" \
	"mkdir -p /root/.ssh && chmod 700 /root/.ssh && touch /root/.ssh/authorized_keys && \
	 (grep -qF '$body' /root/.ssh/authorized_keys || echo '$key' >> /root/.ssh/authorized_keys) && \
	 chmod 600 /root/.ssh/authorized_keys && grep -c . /root/.ssh/authorized_keys"
ssh -o BatchMode=yes "$LAB" "ssh -i ~/.ssh/id_ed25519 -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR root@$ip 'echo lab key works on \$(uname -n)'"
