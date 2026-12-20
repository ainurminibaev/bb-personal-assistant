#!/bin/bash
# Protect all BB service TCP/UDP listeners on a shared Linux host.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin

fail() { printf '%s\n' "bb-isolation: $*" >&2; exit 1; }
valid_user() { [[ $1 =~ ^[a-z_][a-z0-9_-]{0,30}$ ]]; }
valid_uid() { [[ $1 =~ ^[1-9][0-9]{0,9}$ ]] && (( $1 <= 4294967294 )); }
valid_port() { [[ $1 =~ ^[1-9][0-9]{3,4}$ ]] && (( $1 >= 1024 && $1 <= 65534 )); }

render() {
  local uid=$1 port=$2 group=$3 depth class
  valid_uid "$uid" && valid_port "$port" || fail 'expected a non-root UID and TCP port in 1024..65534'
  [[ $group =~ ^[a-zA-Z0-9._-]+(/[a-zA-Z0-9._-]+)*$ ]] && [[ -d /sys/fs/cgroup/$group ]] ||
    fail 'expected an existing cgroup v2 path'
  depth=${group//[^\/]/}
  depth=$((${#depth} + 1))
  printf -v class '%x:%x' "$((uid >> 16))" "$((uid & 65535))"
  cat <<RULES
# Two priority bands classify only locally generated packets. Reserve skb priority
# on loopback; do not use skb mark (the bb_agents firewall already uses it).
destroy table inet vallis_bb_classify
destroy table inet vallis_bb_$uid
table inet vallis_bb_classify {
    chain local_identity {
        type filter hook output priority -10; policy accept;
        oifname "lo" meta priority set ffff:ffff
        oifname "lo" meta skuid 0 meta priority set 0:0
    }
}
table inet vallis_bb_$uid {
    chain local_clients {
        type filter hook output priority filter; policy accept;
        oifname "lo" meta skuid $uid meta priority set $class
        oifname "lo" tcp dport { $port, $((port + 1)) } meta skuid { 0, $uid } return
        # Never grant a socket owned by another UID access to either listener.
        oifname "lo" tcp dport { $port, $((port + 1)) } meta skuid 0-4294967294 reject with tcp reset
        # A Linux TIME_WAIT socket has no skuid. Let its final ACK finish an
        # already authenticated loopback flow, not a SYN or a new connection.
        oifname "lo" tcp dport { $port, $((port + 1)) } ct direction original ct state established ct status assured tcp flags == ack meta priority set $class counter return
        # The kernel sends a RST for a closed client socket without a socket
        # owner. It carries no data; mark it so the service drops a stale flow
        # instead of a later connect from the same client port hanging.
        oifname "lo" tcp dport { $port, $((port + 1)) } tcp flags & rst == rst meta priority set $class counter return
        oifname "lo" tcp dport { $port, $((port + 1)) } reject with tcp reset
    }
    chain service_sockets {
        type filter hook input priority filter; policy accept;
        iifname != "lo" tcp dport { $port, $((port + 1)) } reject with tcp reset
        # Do not filter replies to connections initiated by the service itself.
        ct direction reply return
        iifname "lo" meta priority { 0:0, $class } return
        socket cgroupv2 level $depth "$group" counter drop
    }
}
RULES
}

install_rules() {
  local user=$1 port=$2 uid base file current entry owner other extra listeners
  (( EUID == 0 )) || fail 'run the installer as root'
  valid_user "$user" && valid_port "$port" || fail 'invalid user or port'
  uid=$(id -u "$user")
  valid_uid "$uid" || fail 'BB needs a dedicated non-root Linux user'
  base=/etc/vallis-bb-isolation
  file=$base/$uid.conf
  umask 077
  install -d -o root -g root -m 0700 "$base"
  exec 9>"$base/lock"
  flock -x 9
  shopt -s nullglob
  for entry in "$base"/*.conf; do
    read -r owner other extra < "$entry" || fail "cannot read registration in $entry"
    [[ -z $extra ]] && valid_user "$owner" && valid_port "$other" ||
      fail "invalid registration in $entry"
    if [[ $entry == "$file" ]]; then
      [[ $owner == "$user" && $other == "$port" ]] || fail "UID $uid already registered for another account or port pair"
    elif [[ $owner == "$user" ]] || (( port <= other + 1 && other <= port + 1 )); then
      fail "account or port pair overlaps $entry"
    fi
  done
  if [[ ! -f $file ]]; then
    listeners=$(ss -H -ltn "( sport = :$port or sport = :$((port + 1)) )")
    [[ -z $listeners ]] || fail 'stop the existing BB and verify both ports are free before registering this pair'
  fi
  current=$(mktemp "$base/.setup.XXXXXXXX")
  trap 'rm -f -- "${current:-}"' EXIT
  printf '%s %s\n' "$user" "$port" > "$current"
  mv -T -- "$current" "$file"
  install -m 0700 -o root -g root -- "$0" "$current"
  mv -T -- "$current" "$base/$uid-activate"
  trap - EXIT
}

activate() {
  local uid=$1 user port group
  (( EUID == 0 )) && valid_uid "$uid" || fail 'expected root and a non-root service UID'
  read -r user port < "/etc/vallis-bb-isolation/$uid.conf"
  valid_user "$user" && [[ $(id -u "$user") == "$uid" ]] || fail 'account no longer owns registered UID'
  group=$(sed -n 's|^0::/||p' /proc/self/cgroup)
  [[ $group == */"$user-bb.service" ]] || fail 'activate must run from its systemd service cgroup'
  # The cgroup ID can change on each restart. Resolve it in ExecStartPre and
  # replace the two tables in one transaction, before the service opens sockets.
  render "$uid" "$port" "$group" | nft -f -
}

case ${1:-} in
  render) [[ $# == 4 ]] && render "$2" "$3" "$4" ;;
  install) [[ $# == 3 ]] && install_rules "$2" "$3" ;;
  activate) [[ $# == 2 ]] && activate "$2" ;;
  *) fail 'expected render <uid> <port> <cgroup>, install <user> <port>, or activate <uid>' ;;
esac
