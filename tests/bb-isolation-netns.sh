#!/bin/bash
# Kernel integration check using only synthetic listeners, in a disposable network namespace.
# Requires Linux root, bubblewrap, nftables, iproute2 and Python 3; never uses a BB or host firewall.
set -euo pipefail
repo=$(cd -- "$(dirname -- "$0")/.." && pwd)
exec timeout 20s bwrap --unshare-net --unshare-pid --unshare-ipc --die-with-parent --new-session \
  --ro-bind /usr /usr --ro-bind /lib /lib --ro-bind /lib64 /lib64 --symlink usr/bin /bin \
  --ro-bind /sys/fs/cgroup /sys/fs/cgroup --dev /dev --proc /proc --size 1048576 --tmpfs /scratch --chdir /scratch \
  --ro-bind "$repo/deploy/bb-isolation.sh" /rules.sh \
  --clearenv --setenv HOME /scratch --setenv PATH /usr/sbin:/usr/bin:/sbin:/bin \
  --cap-drop ALL --cap-add CAP_NET_ADMIN --cap-add CAP_SETUID --cap-add CAP_SETGID --cap-add CAP_SETPCAP \
  /bin/bash -euc '
    ulimit -t 10 -v 131072 -n 64 -f 128 -u 16
    ip link set lo up
    group=$(sed -n "s|^0::/||p" /proc/self/cgroup)
    /bin/bash /rules.sh render 21001 45210 "$group" > a.nft
    nft -f a.nft
    nft -f a.nft  # Idempotent replacement.
    python3 -I -
  ' <<'PY'
import socket
import subprocess

OWNER, PEER, SHARED = 21001, 21002, 21003
client = """
import socket, sys
try:
    with socket.create_connection((sys.argv[1], int(sys.argv[2])), timeout=0.25):
        pass
except ConnectionRefusedError:
    sys.exit(42)
except TimeoutError:
    sys.exit(43)
"""


def as_uid(uid, code, *args):
    cmd = ['python3', '-I', '-c', code, *args]
    if uid:
        cmd = ['setpriv', f'--reuid={uid}', f'--regid={uid}', '--clear-groups',
               '--bounding-set=-all', '--no-new-privs', *cmd]
    return cmd


for family, addr, alias in ((socket.AF_INET, '0.0.0.0', '127.0.0.2'),
                            (socket.AF_INET6, '::', '::1')):
    for port in (45210, 45211, 0):
        with socket.socket(family, socket.SOCK_STREAM) as sock:
            if family == socket.AF_INET6:
                sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            sock.bind((addr, port))
            sock.listen(32)
            for uid in (0, OWNER, PEER):
                cmd = as_uid(uid, client, alias, str(sock.getsockname()[1]))
                result = subprocess.run(cmd, check=False, timeout=2).returncode
                assert result == (0 if uid in (0, OWNER) else (42 if port else 43)), (uid, alias, port, result)
    print(f'{alias}: owner/root allowed; peer denied on both fixed ports and a dynamic TCP port')

# The original client closes first. Its TIME_WAIT ACK has no full socket/UID
# for nftables to inspect; ensure the server is not stuck waiting for that ACK.
close_client = """
import socket, sys
with socket.create_connection((sys.argv[1], 45210), timeout=1) as sock:
    print(sock.getsockname()[1], flush=True)
    assert sock.recv(1) == b'x'
"""
for family, addr in ((socket.AF_INET, '127.0.0.1'), (socket.AF_INET6, '::1')):
    with socket.socket(family) as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.settimeout(2)
        listener.bind((addr, 45210))
        listener.listen()
        with subprocess.Popen(as_uid(OWNER, close_client, addr), stdout=subprocess.PIPE, text=True) as proc:
            with listener.accept()[0] as conn:
                conn.settimeout(1)
                conn.sendall(b'x')
                assert conn.recv(1) == b''
            out, _ = proc.communicate(timeout=2)
            assert proc.returncode == 0
        src = int(out.strip())
        # ss performs a kernel round trip for each sample; the old rules keep
        # LAST-ACK until retransmissions expire, rather than a brief transition.
        for _ in range(10):
            lingering = subprocess.check_output(
                ['ss', '-Hnt', 'state', 'last-ack', f'( sport = :45210 and dport = :{src} )'],
                text=True).strip()
            if not lingering:
                break
        assert not lingering, (addr, 'client final ACK blocked; server in LAST-ACK', lingering)
print('owner connections close without leaving the server in LAST-ACK (IPv4/IPv6)')

# The owner closed its socket; the kernel answers later server data with a RST
# that has no socket owner. It must reach the service, or the service keeps a
# stale flow and a new connect on the same client port hangs.
gone_client = """
import socket, sys
sock = socket.create_connection((sys.argv[1], 45210), timeout=1)
sock.close()
"""
for family, addr in ((socket.AF_INET, '127.0.0.1'), (socket.AF_INET6, '::1')):
    with socket.socket(family) as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.settimeout(2)
        listener.bind((addr, 45210))
        listener.listen()
        subprocess.run(as_uid(OWNER, gone_client, addr), check=True, timeout=2, stdout=subprocess.DEVNULL)
        with listener.accept()[0] as conn:
            conn.settimeout(1)
            assert conn.recv(1) == b''
            conn.sendall(b'x')
            reset = False
            for _ in range(20):
                try:
                    conn.sendall(b'x')
                except (ConnectionResetError, BrokenPipeError):
                    reset = True
                    break
                __import__('time').sleep(0.05)
            assert reset, (addr, 'ownerless RST from the closed client did not reach the service')
print('a RST from a closed owner socket reaches the service (IPv4/IPv6)')

udp_send = """
import socket, sys
with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
    sock.sendto(b'dummy', ('127.0.0.1', int(sys.argv[1])))
"""
with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
    sock.bind(('127.0.0.1', 0))
    sock.settimeout(0.25)
    port = str(sock.getsockname()[1])
    subprocess.run(as_uid(OWNER, udp_send, port), check=True, timeout=2)
    assert sock.recv(32) == b'dummy'
    subprocess.run(as_uid(PEER, udp_send, port), check=True, timeout=2)
    try:
        raise AssertionError(f'peer datagram reached listener: {sock.recv(32)!r}')
    except TimeoutError:
        pass
print('dynamic UDP: owner allowed; peer denied')

# Both endpoints are in the fixture cgroup. The service reply comes from a
# different UID and must be allowed because the owner initiated the connection.
shared_server = """
import socket
with socket.socket() as sock:
    sock.settimeout(2)
    sock.bind(('127.0.0.1', 0))
    sock.listen()
    print(sock.getsockname()[1], flush=True)
    client, _ = sock.accept()
    with client:
        client.sendall(b'shared dummy response')
"""
with subprocess.Popen(as_uid(SHARED, shared_server), stdout=subprocess.PIPE, text=True) as proc:
    addr = proc.stdout.readline().strip()
    cmd = as_uid(OWNER, "import socket, sys; "
                 "s=socket.create_connection(('127.0.0.1', int(sys.argv[1])), 1); "
                 "assert s.recv(64) == b'shared dummy response'", addr)
    try:
        subprocess.run(cmd, check=True, timeout=2)
    finally:
        proc.wait(timeout=3)
print('owner received the reply from a different UID on a client-initiated connection')
PY
