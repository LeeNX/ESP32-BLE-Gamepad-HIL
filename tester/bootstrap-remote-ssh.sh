#!/usr/bin/env bash
# Second BLE host (docs/remote-ble-host.md): the ssh keys and restricted authorized_keys lines between the rig (which
# holds the boards) and a second host (a BLE central testing them over RFC2217). Run as the TEST USER on each side,
# no sudo. Idempotent: a key that exists is kept, a line for the same key is replaced, a config block is rewritten.
#
# Manual sessions -- the second host opens the tunnel to the rig (-L):
#   [second host]  tester/bootstrap-remote-ssh.sh tunnel-key
#                    creates ~/.ssh/id_hil-tunnel and prints its public key
#   [rig]          tester/bootstrap-remote-ssh.sh allow-tunnel <pubkey file, or - for stdin> [--ports 4001,4002,4003]
#                    forward-only line: no shell, no pty, only 127.0.0.1:<port> forwards
#
# CI (the arm64 target, tester/ci-arm64.sh) -- the rig ssh's to the second host and forwards the ports back (-R):
#   [rig]          tester/bootstrap-remote-ssh.sh ci-hop <address> [--alias hil-arm64] [--user <test user there>]
#                    creates ~/.ssh/id_<alias>, a "Host <alias>" block in ~/.ssh/config, records the second host's
#                    host key in known_hosts (prints its fingerprint: compare it on that host) and prints the public key
#   [second host]  tester/bootstrap-remote-ssh.sh allow-ci-hop <pubkey file, or -> --from <rig address,...> [--ports ...]
#                    from=<rig>,restrict,port-forwarding,permitlisten=<ports>: commands run (the CI job is a script on
#                    stdin), so the key only works from the rig's addresses
#
# The ports are the board ports rfc2217_serve.py serves (one per board, same numbers as hil_config.local.toml's
# rfc2217://localhost:<port> on the second host). A different alias than hil-arm64 goes in the repo variable
# HIL_ARM64_HOST.
set -euo pipefail

SSH_DIR="$HOME/.ssh"
AUTH="$SSH_DIR/authorized_keys"
PORTS=4001,4002,4003

die() { echo "$*" >&2; exit 2; }
usage() { awk 'NR == 1 { next } !/^#/ { exit } { sub(/^# ?/, ""); print }' "$0"; exit 2; }  # the header comment

ensure_dir() { mkdir -p "$SSH_DIR"; chmod 700 "$SSH_DIR"; }

ensure_key() {  # ensure_key <path> <comment>
  if [[ -f $1 ]]; then echo "key exists, kept: $1"
  else ssh-keygen -q -t ed25519 -N "" -C "$2" -f "$1"; echo "key created: $1"; fi
}

read_pubkey() {  # read_pubkey <file or -> -> "type base64 [comment]" on one line
  local line
  if [[ $1 == - ]]; then line=$(head -n1); else line=$(head -n1 "$1"); fi
  [[ $line =~ ^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp[0-9]+)\ [A-Za-z0-9+/=]+ ]] || die "not an ssh public key: ${line:0:40}..."
  printf '%s\n' "$line"
}

ports_csv() {  # validate --ports
  [[ $1 =~ ^[0-9]+(,[0-9]+)*$ ]] || die "--ports: comma-separated port numbers, not '$1'"
  printf '%s' "$1"
}

put_auth_line() {  # put_auth_line <options> <pubkey line>: replace any line for the same key, else append
  local opts=$1 key=$2 blob tmp
  blob=$(awk '{print $2}' <<<"$key")
  ensure_dir; touch "$AUTH"; chmod 600 "$AUTH"
  tmp=$(mktemp "$SSH_DIR/.authorized_keys.XXXXXX")
  grep -vF -- "$blob" "$AUTH" >"$tmp" || true
  printf '%s %s\n' "$opts" "$key" >>"$tmp"
  chmod 600 "$tmp"; mv "$tmp" "$AUTH"
  echo "$AUTH: $opts ${key:0:30}..."
}

cmd=${1:-}; [[ -n $cmd ]] || usage; shift

case $cmd in
  tunnel-key)
    [[ $# -eq 0 ]] || usage
    ensure_dir
    ensure_key "$SSH_DIR/id_hil-tunnel" "$(hostname -s) HIL serial tunnel"
    echo
    echo "On the rig, as the test user:"
    echo "  tester/bootstrap-remote-ssh.sh allow-tunnel - <<'EOF'"
    cat "$SSH_DIR/id_hil-tunnel.pub"
    echo "EOF"
    ;;

  allow-tunnel)
    [[ $# -ge 1 ]] || usage
    src=$1; shift
    while [[ $# -gt 0 ]]; do case $1 in --ports) PORTS=$(ports_csv "$2"); shift 2 ;; *) usage ;; esac; done
    key=$(read_pubkey "$src")
    opts="restrict,port-forwarding"
    for p in ${PORTS//,/ }; do opts+=",permitopen=\"127.0.0.1:$p\""; done
    opts+=",command=\"/bin/false\""
    put_auth_line "$opts" "$key"
    echo "Check from the second host: a shell is refused, and only these ports forward."
    ;;

  ci-hop)
    [[ $# -ge 1 ]] || usage
    addr=$1; shift
    alias=hil-arm64 user=$(id -un)
    while [[ $# -gt 0 ]]; do
      case $1 in --alias) alias=$2; shift 2 ;; --user) user=$2; shift 2 ;; *) usage ;; esac
    done
    [[ $alias =~ ^[A-Za-z0-9._-]+$ ]] || die "--alias: letters, digits, . _ - only"
    [[ $addr =~ ^[A-Za-z0-9.:-]+$ ]] || die "not a host name or address: $addr"
    ensure_dir
    key="$SSH_DIR/id_$alias"
    ensure_key "$key" "$(hostname -s) CI hop to $alias"
    cfg="$SSH_DIR/config"; touch "$cfg"; chmod 600 "$cfg"
    begin="# BEGIN $alias (tester/bootstrap-remote-ssh.sh)" end="# END $alias"
    tmp=$(mktemp "$SSH_DIR/.config.XXXXXX")
    awk -v b="$begin" -v e="$end" '$0==b{skip=1} !skip{print} $0==e{skip=0}' "$cfg" >"$tmp"
    if grep -qiE "^[[:space:]]*Host[[:space:]]+(.*[[:space:]])?$alias([[:space:]]|$)" "$tmp"; then
      rm -f "$tmp"; die "$cfg already has its own 'Host $alias' entry: remove it first"
    fi
    cat >>"$tmp" <<EOF
$begin
Host $alias
    HostName $addr
    User $user
    IdentityFile $key
    IdentitiesOnly yes
    StrictHostKeyChecking yes
$end
EOF
    chmod 600 "$tmp"; mv "$tmp" "$cfg"
    echo "$cfg: Host $alias -> $user@$addr"
    kh="$SSH_DIR/known_hosts"; touch "$kh"
    scanned=$(ssh-keyscan -t ed25519 "$addr" 2>/dev/null | grep -v '^#') || true
    [[ -n $scanned ]] || die "ssh-keyscan $addr returned nothing: is sshd up there?"
    ssh-keygen -R "$addr" -f "$kh" >/dev/null 2>&1 || true
    rm -f "$kh.old"
    printf '%s\n' "$scanned" >>"$kh"
    echo "known_hosts: $addr recorded as"
    ssh-keygen -lf - <<<"$scanned" | sed 's/^/  /'
    echo "  compare with the second host's own:  ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub"
    echo
    echo "On the second host, as $user (from = this rig's addresses as the second host sees them):"
    echo "  tester/bootstrap-remote-ssh.sh allow-ci-hop - --from <rig address,...> --ports $PORTS <<'EOF'"
    cat "$key.pub"
    echo "EOF"
    echo "Then from here: ssh $alias true"
    ;;

  allow-ci-hop)
    [[ $# -ge 1 ]] || usage
    src=$1; shift
    from=""
    while [[ $# -gt 0 ]]; do
      case $1 in --from) from=$2; shift 2 ;; --ports) PORTS=$(ports_csv "$2"); shift 2 ;; *) usage ;; esac
    done
    [[ -n $from ]] || die "--from <rig address,...> is required: the key runs commands, so it must be pinned to the rig"
    # Addresses or CIDR blocks only: no * / ? wildcards and no /0, or the key would run commands from anywhere.
    [[ $from =~ ^[0-9A-Fa-f.:/,]+$ ]] || die "--from: comma-separated addresses or CIDR blocks (no wildcards), not '$from'"
    for f in ${from//,/ }; do [[ $f != */0 && $f != */00 ]] || die "--from: $f covers every address"; done
    key=$(read_pubkey "$src")
    opts="from=\"$from\",restrict,port-forwarding"
    for p in ${PORTS//,/ }; do opts+=",permitlisten=\"$p\""; done
    put_auth_line "$opts" "$key"
    ;;

  -h | --help | help) usage ;;
  *) usage ;;
esac
