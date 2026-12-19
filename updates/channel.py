"""Releases, channels and their signatures (update-architecture §3, §7).

Files of the showcase (a folder or an https address with the same layout):
    keys.json      + keys.json.sig       list of the center's keys, signed by the root key (namespace vallis-updates-keys)
    releases/<n>.json + .sig             one release: exact version and artifact of every installation-level component
    channels/<ring>.json + .sig          what release a ring gets, the share of the wave, stop, freezes, generation, expiry

Signatures are `ssh-keygen -Y sign/verify` (OpenSSH): no own cryptography. The root key lives off the servers with the
owner; the server keeps only its public half. The executor rejects a channel with a smaller generation than it has
seen, an expired one, or one not signed by a valid center key. The schema is closed: no free text in published files.
"""
import json
import re
import subprocess
import tempfile
import time
import urllib.request
from email.utils import parsedate_to_datetime
from pathlib import Path

FORMAT = 1
NS_KEYS, NS_RELEASE, NS_CHANNEL = "vallis-updates-keys", "vallis-updates-release", "vallis-updates-channel"
CHANNEL_TTL = 72 * 3600          # a channel lives 72 hours; the center re-signs it daily
CLOCK_SKEW = 120                 # seconds between the server's clock and the showcase's Date header
RINGS = ("stand", "canary", "early", "main", "owner")
CLASSES = ("fix", "feature", "major")
DATA = ("none", "adds", "changes")
ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}$")
TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:+@/-]{0,159}$")   # versions, hashes, commits, digests
URL = re.compile(r"https://[A-Za-z0-9.-]+(/[A-Za-z0-9._~/%-]*)?$")


class Rejected(Exception):
    """The showcase is not trusted: the code says why (closed list of reasons)."""

    def __init__(self, code, detail=""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code, self.detail = code, detail


def canonical(data):
    return (json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()


# --- schema: what may be in a published file ----------------------------------------------------------------

def _fail(where, text):
    raise Rejected("schema", f"{where}: {text}")


def _token(value, where):
    if not isinstance(value, str) or not TOKEN.match(value):
        _fail(where, "only versions, hashes and identifiers are allowed")


def check_release(data):
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        _fail("release", "format")
    allowed = {"format", "number", "created", "platform", "components", "class", "data", "order", "notes", "stand"}
    if set(data) - allowed:
        _fail("release", f"unknown fields {sorted(set(data) - allowed)}")
    if not isinstance(data.get("number"), int) or data["number"] < 0:
        _fail("release", "number")
    if not isinstance(data.get("created"), int):
        _fail("release", "created")
    _token(data.get("platform", ""), "release.platform")
    if data.get("class") not in CLASSES or data.get("data") not in DATA:
        _fail("release", "class or data")
    components = data.get("components")
    if not isinstance(components, dict):
        _fail("release", "components")
    for name, spec in components.items():
        if not ID.match(name) or not isinstance(spec, dict) or set(spec) - {"version", "artifact"}:
            _fail(f"release.components.{name}", "id, version and artifact only")
        for key, value in spec.items():
            _token(value, f"release.components.{name}.{key}")
    order = data.get("order", [])
    if not isinstance(order, list) or any(o not in components for o in order):
        _fail("release.order", "only components of the release")
    if data.get("notes") is not None and not (isinstance(data["notes"], str) and URL.match(data["notes"])):
        _fail("release.notes", "an https address of the public notes page")
    stand = data.get("stand")
    if stand is not None:
        if not isinstance(stand, dict) or set(stand) - {"receipt", "at"}:
            _fail("release.stand", "receipt and at only")
        _token(stand.get("receipt", ""), "release.stand.receipt")
    return data


def check_channel(data):
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        _fail("channel", "format")
    allowed = {"format", "ring", "generation", "issued", "expires", "release", "share", "stop", "frozen", "stops"}
    if set(data) - allowed:
        _fail("channel", f"unknown fields {sorted(set(data) - allowed)}")
    if data.get("ring") not in RINGS:
        _fail("channel.ring", "unknown ring")
    for key in ("generation", "issued", "expires", "release", "share"):
        if not isinstance(data.get(key), int) or data[key] < 0:
            _fail(f"channel.{key}", "a whole number")
    if data["share"] > 100:
        _fail("channel.share", "0..100")
    if not isinstance(data.get("stop", False), bool):
        _fail("channel.stop", "true or false")
    for pair in data.get("frozen", []):
        if not (isinstance(pair, dict) and set(pair) == {"component", "version"} and ID.match(pair["component"])):
            _fail("channel.frozen", "component and version")
        _token(pair["version"], "channel.frozen.version")
    if not all(isinstance(n, int) for n in data.get("stops", [])):
        _fail("channel.stops", "release numbers")
    return data


def check_keys(data):
    if not isinstance(data, dict) or data.get("format") != FORMAT or not isinstance(data.get("generation"), int):
        _fail("keys", "format and generation")
    for key in data.get("keys", []):
        if not (isinstance(key, dict) and ID.match(str(key.get("id", ""))) and str(key.get("public", "")).startswith("ssh-")):
            _fail("keys", "every key: id and an OpenSSH public key")
    if not all(isinstance(r, str) for r in data.get("revoked", [])):
        _fail("keys.revoked", "key ids")
    return data


# --- signatures (OpenSSH) -----------------------------------------------------------------------------------

def sign(private_key, data, namespace):
    """Signature of the canonical bytes of data (armored text)."""
    with tempfile.TemporaryDirectory() as folder:
        target = Path(folder) / "file"
        target.write_bytes(canonical(data))
        subprocess.run(["ssh-keygen", "-q", "-Y", "sign", "-f", str(private_key), "-n", namespace, str(target)],
                       check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        return (Path(folder) / "file.sig").read_text()


def verify(payload, signature, public_keys, namespace):
    """True when one of public_keys ({id: 'ssh-ed25519 AAAA…'}) signed payload (bytes) in this namespace."""
    with tempfile.TemporaryDirectory() as folder:
        signers, sig = Path(folder) / "signers", Path(folder) / "file.sig"
        signers.write_text("".join(f"{key_id} namespaces=\"{namespace}\" {key}\n" for key_id, key in public_keys.items()))
        sig.write_text(signature)
        for key_id in public_keys:
            done = subprocess.run(["ssh-keygen", "-Y", "verify", "-f", str(signers), "-I", key_id, "-n", namespace,
                                   "-s", str(sig)], input=payload, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            if done.returncode == 0:
                return key_id
    return None


def keygen(path, comment):
    """A new ed25519 key pair (path, path.pub) without a passphrase: the root key's passphrase is the owner's choice."""
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", comment, "-f", str(path)], check=True)
    return Path(f"{path}.pub").read_text().strip()


def public_line(text):
    parts = text.split()
    return " ".join(parts[:2])


# --- writing the showcase (the center) ----------------------------------------------------------------------

def write_signed(folder, relative, data, private_key, namespace):
    target = Path(folder) / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(canonical(data))
    Path(f"{target}.sig").write_text(sign(private_key, data, namespace))
    return target


def publish_keys(folder, root_private, keys, generation, revoked=()):
    data = check_keys({"format": FORMAT, "generation": generation,
                       "keys": [{"id": k, "public": public_line(v)} for k, v in keys.items()],
                       "revoked": list(revoked)})
    return write_signed(folder, "keys.json", data, root_private, NS_KEYS)


def publish_release(folder, center_private, release):
    check_release(release)
    return write_signed(folder, f"releases/{release['number']}.json", release, center_private, NS_RELEASE)


def make_channel(ring, generation, release, share=100, stop=False, frozen=(), stops=(), now=None, ttl=CHANNEL_TTL):
    now = int(time.time() if now is None else now)
    return check_channel({"format": FORMAT, "ring": ring, "generation": generation, "issued": now,
                          "expires": now + ttl, "release": release, "share": share, "stop": stop,
                          "frozen": list(frozen), "stops": list(stops)})


def publish_channel(folder, center_private, channel):
    check_channel(channel)
    return write_signed(folder, f"channels/{channel['ring']}.json", channel, center_private, NS_CHANNEL)


# --- reading the showcase (the executor) --------------------------------------------------------------------

def fetch(base, relative, timeout=20):
    """(bytes, server time or None): a file of the showcase from a folder, file:// or https://."""
    if base.startswith("https://") or base.startswith("http://"):
        url = base.rstrip("/") + "/" + relative
        with urllib.request.urlopen(url, timeout=timeout) as answer:
            body, date = answer.read(), answer.headers.get("Date")
        return body, (parsedate_to_datetime(date).timestamp() if date else None)
    folder = Path(base.removeprefix("file://"))
    try:
        return (folder / relative).read_bytes(), None
    except OSError as error:
        raise Rejected("unreachable", f"{relative}: {error.strerror}") from None


def _signed(base, relative, keys, namespace):
    try:
        body, date = fetch(base, relative)
        signature, _ = fetch(base, relative + ".sig")
    except Rejected:
        raise
    except Exception as error:  # network, TLS, HTTP status: the showcase is unreachable, nothing changes
        reason = getattr(error, "reason", None) or getattr(error, "code", None)
        raise Rejected("unreachable", f"{relative}: {type(error).__name__}" + (f" {reason}" if reason else "")) from None
    if not verify(body, signature.decode(), keys, namespace):
        raise Rejected("signature", relative)
    try:
        return json.loads(body), date
    except ValueError:
        raise Rejected("schema", f"{relative}: not JSON") from None


def center_keys(base, root_public):
    """The valid center keys, checked by the root key: {id: public key}."""
    data, date = _signed(base, "keys.json", {"root": public_line(root_public)}, NS_KEYS)
    check_keys(data)
    revoked = set(data.get("revoked", []))
    return {k["id"]: k["public"] for k in data["keys"] if k["id"] not in revoked}, data["generation"], date


def read_channel(base, ring, root_public, seen_generation=0, now=None):
    """The ring's channel if it can be trusted, else Rejected with a code:
    unreachable, signature, schema, generation (older than already seen), expired, clock."""
    keys, _, date = center_keys(base, root_public)
    channel, channel_date = _signed(base, f"channels/{ring}.json", keys, NS_CHANNEL)
    check_channel(channel)
    if channel["ring"] != ring:
        raise Rejected("schema", "channel of another ring")
    now = time.time() if now is None else now
    server_time = channel_date or date
    if server_time is not None and abs(now - server_time) > CLOCK_SKEW:
        raise Rejected("clock", f"{int(now - server_time)} s from the showcase's time")
    if channel["generation"] < seen_generation:
        raise Rejected("generation", f"{channel['generation']} < {seen_generation}")
    if channel["expires"] <= now:
        raise Rejected("expired", f"{int(now - channel['expires'])} s ago")
    return channel, keys


def read_release(base, number, keys):
    release, _ = _signed(base, f"releases/{number}.json", keys, NS_RELEASE)
    check_release(release)
    if release["number"] != number:
        raise Rejected("schema", "release number differs from its file")
    return release


def in_share(installation_id, release, share):
    """Whether an installation is in the open share of a wave: a hash of its number and the release number."""
    import hashlib
    digest = hashlib.sha256(f"{installation_id}:{release}".encode()).digest()
    return int.from_bytes(digest[:4], "big") % 100 < share

