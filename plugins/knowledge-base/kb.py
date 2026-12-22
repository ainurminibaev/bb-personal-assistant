#!/usr/bin/env python3
"""Knowledge base tool: search, read and add items of the personal knowledge base.

Works on a checkout with layout topics/<topic>/items/NNN-slug.md. If the root
has no topics/ folder yet, an empty knowledge base (git repository with rules in
AGENTS.md) is created there on first use. Indexes are rebuilt by the base's own
scripts/kb-rebuild.py when present, otherwise by a built-in INDEX.md writer.
All output is JSON on stdout; errors exit non-zero with {"error": ...}.
The root comes from --root or KB_ROOT.

  kb.py topics
  kb.py search [--topic T] [--tag X] [--limit N] [query ...]
  kb.py read <ref>                 ref: path | slug | NNN-slug | topic/NNN
  kb.py add --topic T --title ... --slug ... --source ... --type ... --tags a,b
            [--status pointer] [--body-file F | body on stdin] [--force]
            [--create-topic] [--no-commit] [--dry-run]
  kb.py remove <ref> [--no-commit]  (for cleanup/tests)
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

ITEM_RE = re.compile(r"^(\d{3})-(.+)\.md$")
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,80}$")
TOPIC_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,60}$")
DERIVED = ["INDEX.md", "tags-index.md", "backlinks.md", ".kb-rebuild.log"]

CHUNK_VERSION = "v1"
CHUNK_MAX_CHARS = 1500
INLINE_EMBED_LIMIT = 16
INDEX_BATCH_SIZE = 4
INDEX_BATCH_TIMEOUT = 300.0
INDEX_BUSY_WAIT = 60.0
RRF_K = 60
WORDS_WEIGHT = 0.1
DEFAULT_SEARCH_TIMEOUT = 20.0
WORD_RE = re.compile(r"[a-zа-яё0-9]+", re.IGNORECASE)
FILLER_WORDS = frozenset(
    "а без бы был была были было быть в вам вас весь во вот все всего всех вы где да даже для до его ее если есть еще же "
    "за и из или им их к как какая какие какой когда кто ли меня мне мной мое моего моей мои мой моя мы на над надо нас "
    "не него нее нет ни них но ну о об он она они оно от очень по под почему при про с сам себя со сколько так также "
    "такой там то того тоже только том ты у уже хотя чего чей чем что чтобы чья эта эти это этот я зачем "
    "a an and are as at be by for from has have how in is it of on or that the this to was what when where which who why with".split()
)


class KbError(Exception):
    pass


def out(data) -> None:
    json.dump(data, sys.stdout, ensure_ascii=False, indent=1)
    sys.stdout.write("\n")


def parse_frontmatter(text: str) -> tuple[dict, str]:
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end < 0:
        return {}, text
    meta: dict = {}
    for line in text[3:end].strip("\n").splitlines():
        m = re.match(r"^([A-Za-z_][\w-]*):\s*(.*)$", line)
        if not m:
            continue
        key, value = m.group(1), m.group(2).strip()
        if value.startswith("[") and value.endswith("]"):
            meta[key] = [v.strip().strip("'\"") for v in value[1:-1].split(",") if v.strip()]
        else:
            meta[key] = value.strip("'\"")
    body = text[end + 4:].lstrip("\n")
    return meta, body


def title_of(body: str, fallback: str) -> str:
    for line in body.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return fallback


def items(root: Path, topic: str | None = None) -> list[dict]:
    result = []
    topics_dir = root / "topics"
    for topic_dir in sorted(p for p in topics_dir.iterdir() if p.is_dir()):
        if topic and topic_dir.name != topic:
            continue
        items_dir = topic_dir / "items"
        if not items_dir.is_dir():
            continue
        for path in sorted(items_dir.glob("*.md")):
            m = ITEM_RE.match(path.name)
            if not m:
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            meta, body = parse_frontmatter(text)
            tags = meta.get("tags") or []
            if isinstance(tags, str):
                tags = [t.strip() for t in tags.split(",") if t.strip()]
            result.append({
                "path": path.relative_to(root).as_posix(),
                "topic": topic_dir.name,
                "id": m.group(1),
                "slug": str(meta.get("slug") or m.group(2)),
                "title": title_of(body, m.group(2)),
                "tags": tags,
                "source": str(meta.get("source", "")),
                "type": str(meta.get("type", "")),
                "status": str(meta.get("status", "")),
                "date_added": str(meta.get("date_added", "")),
                "_body": body,
            })
    return result


def public(item: dict) -> dict:
    return {k: v for k, v in item.items() if not k.startswith("_")}


def cmd_topics(root: Path, _args) -> None:
    rows = []
    for topic_dir in sorted(p for p in (root / "topics").iterdir() if p.is_dir()):
        count = len([p for p in (topic_dir / "items").glob("*.md") if ITEM_RE.match(p.name)]) if (topic_dir / "items").is_dir() else 0
        rows.append({"topic": topic_dir.name, "items": count})
    rules = {}
    for name in ("AGENTS.md", "CLAUDE.md"):
        path = root / name
        if path.is_file():
            text = path.read_text(encoding="utf-8", errors="replace")
            rules = {"file": name, "text": text[:12000]}
            break
    out({"root": str(root), "topics": rows, "rules": rules})


def snippet(body: str, terms: list[str], width: int = 220) -> str:
    flat = re.sub(r"\s+", " ", body)
    low = flat.lower()
    pos = min([low.find(t) for t in terms if low.find(t) >= 0] or [0])
    start = max(0, pos - 60)
    return ("…" if start else "") + flat[start:start + width].strip() + ("…" if start + width < len(flat) else "")


def without_filler(query: str) -> str:
    """Drop filler words; a query made only of them stays as it is."""
    kept = [w for w in WORD_RE.findall(query) if w.lower().replace("ё", "е") not in FILLER_WORDS]
    return " ".join(kept) or query


def _split_body_sections(body: str, default_heading: str) -> list[tuple[str, str]]:
    lines = body.splitlines()
    sections: list[tuple[str, str]] = []
    heading = default_heading
    buf: list[str] = []
    in_fence = False
    saw_heading = False
    for line in lines:
        if line.strip().startswith("```"):
            in_fence = not in_fence
            buf.append(line)
            continue
        if not in_fence:
            m = re.match(r"^(#{1,2})\s+(.+?)\s*$", line)
            if m:
                if saw_heading or any(x.strip() for x in buf):
                    sections.append((heading, "\n".join(buf).strip()))
                heading = m.group(2).strip()
                buf = []
                saw_heading = True
                continue
        buf.append(line)
    if saw_heading or any(x.strip() for x in buf) or not sections:
        sections.append((heading, "\n".join(buf).strip()))
    return sections


def _chunk_id(chunk_text: str) -> str:
    return hashlib.sha256(f"{CHUNK_VERSION}\n{chunk_text}".encode("utf-8")).hexdigest()


def chunk_item(item: dict, max_chars: int = CHUNK_MAX_CHARS) -> list[dict]:
    """Split an item into chunks <= max_chars with title, tags and section heading."""
    title = item["title"]
    tags_line = ", ".join(item["tags"])
    sections = _split_body_sections(item["_body"], title)
    chunks: list[dict] = []

    for heading, sec_body in sections:
        header_parts = [title]
        if tags_line:
            header_parts.append(f"Tags: {tags_line}")
        if heading and heading != title:
            header_parts.append(f"Section: {heading}")
        prefix = "\n".join(header_parts)

        if not sec_body:
            text = prefix[:max_chars]
            chunks.append({"id": _chunk_id(text), "text": text, "body": sec_body or title, "item": item})
            continue

        full = f"{prefix}\n\n{sec_body}"
        if len(full) <= max_chars:
            chunks.append({"id": _chunk_id(full), "text": full, "body": sec_body, "item": item})
            continue

        header_block = f"{prefix}\n\n"
        budget = max(200, max_chars - len(header_block))
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", sec_body) if p.strip()]
        pieces: list[str] = []
        for para in paragraphs:
            if len(para) <= budget:
                pieces.append(para)
            else:
                start = 0
                while start < len(para):
                    end = min(len(para), start + budget)
                    if end < len(para):
                        space = para.rfind(" ", start + budget // 2, end)
                        if space > start:
                            end = space
                    pieces.append(para[start:end].strip())
                    start = end
                    while start < len(para) and para[start].isspace():
                        start += 1

        current = ""
        for piece in pieces:
            if not current:
                current = piece
            elif len(current) + 2 + len(piece) <= budget:
                current = f"{current}\n\n{piece}"
            else:
                text = f"{header_block}{current}"
                chunks.append({"id": _chunk_id(text), "text": text, "body": current, "item": item})
                current = piece
        if current:
            text = f"{header_block}{current}"
            chunks.append({"id": _chunk_id(text), "text": text, "body": current, "item": item})
    return chunks


def _socket_rpc(socket_path: Path, req: dict, deadline: float) -> dict:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("semantic search timeout")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(remaining)
        sock.connect(str(socket_path))
        sock.sendall((json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8"))
        buf: list[bytes] = []
        while True:
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise TimeoutError("semantic search timeout")
            sock.settimeout(rem)
            data = sock.recv(65536)
            if not data:
                break
            buf.append(data)
            if b"\n" in data:
                break
        raw = b"".join(buf).split(b"\n", 1)[0].decode("utf-8")
        resp = json.loads(raw)
        if not isinstance(resp, dict) or not resp.get("ok"):
            raise RuntimeError(str(resp.get("error", "semantic daemon error") if isinstance(resp, dict) else "bad response"))
        return resp


def _ensure_daemon(
    socket_path: Path,
    db_path: Path,
    binary_path: Path | None,
    model_path: Path | None,
    deadline: float,
    wait_busy_secs: float = 0.0,
) -> bool:
    first_ping_budget = wait_busy_secs if wait_busy_secs > 0 else 1.0
    try:
        _socket_rpc(socket_path, {"op": "ping"}, min(deadline, time.monotonic() + first_ping_budget))
        return True
    except TimeoutError:
        if wait_busy_secs > 0:
            while time.monotonic() < deadline:
                try:
                    _socket_rpc(socket_path, {"op": "ping"}, deadline)
                    return True
                except TimeoutError:
                    return False
                except Exception:
                    time.sleep(0.1)
            return False
    except Exception:
        pass

    if not binary_path or not binary_path.is_file() or not os.access(binary_path, os.X_OK):
        return False
    if not model_path or not model_path.is_file():
        return False

    proc = subprocess.Popen(
        [
            str(binary_path),
            "serve",
            "--socket",
            str(socket_path),
            "--db",
            str(db_path),
            "--model",
            str(model_path),
            "--idle",
            "300",
            "--threads",
            "2",
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
    )

    while time.monotonic() < deadline:
        try:
            ping_cap = deadline if wait_busy_secs > 0 else min(deadline, time.monotonic() + 0.5)
            _socket_rpc(socket_path, {"op": "ping"}, ping_cap)
            return True
        except Exception:
            if proc.poll() is not None:
                if wait_busy_secs > 0:
                    time.sleep(0.1)
                    continue
                try:
                    _socket_rpc(socket_path, {"op": "ping"}, min(deadline, time.monotonic() + 0.5))
                    return True
                except Exception:
                    return False
            time.sleep(0.05)
    return False


def _rrf_merge(
    words_paths: list[str],
    sem_paths: list[str],
    items_by_path: dict[str, dict],
    k: int = RRF_K,
) -> list[tuple[float, dict]]:
    scores: dict[str, float] = {}
    for idx, path in enumerate(words_paths, start=1):
        scores[path] = scores.get(path, 0.0) + WORDS_WEIGHT / (k + idx)
    for idx, path in enumerate(sem_paths, start=1):
        scores[path] = scores.get(path, 0.0) + 1.0 / (k + idx)
    ordered = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
    return [(round(sc, 6), items_by_path[path]) for path, sc in ordered if path in items_by_path]


def _semantic_rank_pool(
    query: str,
    pool: list[dict],
    socket_path: Path,
    db_path: Path,
    binary_path: Path | None,
    model_path: Path | None,
    timeout_secs: float,
) -> tuple[list[str], dict[str, str]] | None:
    if not query.strip() or not pool:
        return None
    deadline = time.monotonic() + max(0.1, timeout_secs)
    try:
        if not _ensure_daemon(socket_path, db_path, binary_path, model_path, deadline):
            return None

        all_chunks: list[dict] = []
        chunk_by_id: dict[str, dict] = {}
        for item in pool:
            for ch in chunk_item(item):
                if ch["id"] not in chunk_by_id:
                    chunk_by_id[ch["id"]] = ch
                    all_chunks.append(ch)

        ids = [ch["id"] for ch in all_chunks]
        if not ids:
            return None

        miss_resp = _socket_rpc(socket_path, {"op": "missing", "ids": ids}, deadline)
        missing_ids = miss_resp.get("missing", [])
        if isinstance(missing_ids, list) and missing_ids:
            to_embed = [
                {"id": cid, "text": chunk_by_id[cid]["text"]}
                for cid in missing_ids[:INLINE_EMBED_LIMIT]
                if cid in chunk_by_id
            ]
            if to_embed:
                _socket_rpc(socket_path, {"op": "embed", "items": to_embed}, deadline)

        score_resp = _socket_rpc(socket_path, {"op": "score", "query": query, "ids": ids}, deadline)
        raw_scores = score_resp.get("scores", [])
        if not isinstance(raw_scores, list):
            return None

        best_per_item: dict[str, tuple[float, str]] = {}
        for entry in raw_scores:
            if not isinstance(entry, dict):
                continue
            cid = entry.get("id")
            sc = entry.get("score")
            if not isinstance(cid, str) or not isinstance(sc, (int, float)):
                continue
            ch = chunk_by_id.get(cid)
            if ch is None:
                continue
            path = ch["item"]["path"]
            prev = best_per_item.get(path)
            if prev is None or float(sc) > prev[0]:
                best_per_item[path] = (float(sc), ch["body"])

        if not best_per_item:
            return None

        ordered = sorted(best_per_item.items(), key=lambda kv: (-kv[1][0], kv[0]))
        sem_paths = [path for path, _ in ordered]
        best_bodies = {path: body for path, (_, body) in ordered}
        return sem_paths, best_bodies
    except Exception:
        return None


def _word_rank(pool: list[dict], terms: list[str]) -> tuple[str, list[tuple[int, dict]]]:
    def score(item: dict, require_all: bool) -> int:
        head = f'{item["title"]} {item["slug"]} {item["source"]}'.lower()
        tags = " ".join(item["tags"]).lower()
        body = item["_body"].lower()
        total, hits = 0, 0
        for t in terms:
            s = head.count(t) * 5 + tags.count(t) * 4 + min(body.count(t), 10)
            hits += 1 if s else 0
            total += s
        if require_all and hits < len(terms):
            return 0
        return total

    mode = "all-terms"
    ranked = [(score(i, True), i) for i in pool]
    ranked = [r for r in ranked if r[0] > 0]
    if not ranked:
        mode = "any-term"
        ranked = [(score(i, False), i) for i in pool]
        ranked = [r for r in ranked if r[0] > 0]
    ranked.sort(key=lambda r: (-r[0], r[1]["path"]))
    return mode, ranked


def _resolve_search_paths(args) -> tuple[Path | None, Path | None, Path | None, Path | None]:
    bin_path = Path(args.search_binary).expanduser() if args.search_binary else None
    mod_path = Path(args.search_model).expanduser() if args.search_model else None
    sock_path = Path(args.search_socket).expanduser() if args.search_socket else None
    db_path = Path(args.search_db).expanduser() if args.search_db else None
    return bin_path, mod_path, sock_path, db_path


def cmd_search(root: Path, args) -> None:
    raw_query = " ".join(args.query).strip()
    query = raw_query.lower()
    terms = [t for t in re.split(r"\s+", query) if t]
    tag = args.tag.lower() if args.tag else None
    pool = items(root, args.topic)
    if tag:
        pool = [i for i in pool if any(tag == t.lower() or tag in t.lower() for t in i["tags"])]

    best_bodies: dict[str, str] = {}
    if terms:
        bin_path, mod_path, sock_path, db_path = _resolve_search_paths(args)
        sem_result = None
        if args.semantic and sock_path and db_path:
            timeout_secs = args.search_timeout if args.search_timeout is not None else DEFAULT_SEARCH_TIMEOUT
            sem_result = _semantic_rank_pool(
                raw_query,
                pool,
                sock_path,
                db_path,
                bin_path,
                mod_path,
                timeout_secs,
            )

        if sem_result is not None:
            sem_paths, best_bodies = sem_result
            clean_terms = [t for t in re.split(r"\s+", without_filler(query).lower()) if t]
            _, words_ranked = _word_rank(pool, clean_terms)
            words_paths = [item["path"] for _, item in words_ranked]
            items_by_path = {i["path"]: i for i in pool}
            ranked = _rrf_merge(words_paths, sem_paths, items_by_path, k=RRF_K)
            mode = "hybrid"
        else:
            mode, ranked = _word_rank(pool, terms)
    else:
        mode = "list"
        ranked = [(0, i) for i in sorted(pool, key=lambda i: (i["date_added"], i["path"]), reverse=True)]

    results = []
    for s, item in ranked[: args.limit]:
        row = public(item)
        row["score"] = s
        snip_source = best_bodies.get(item["path"], item["_body"])
        row["snippet"] = snippet(snip_source, terms)
        results.append(row)
    out({"query": query, "topic": args.topic, "tag": args.tag, "mode": mode,
         "total": len(ranked), "results": results})


def cmd_index(root: Path, args) -> None:
    bin_path, mod_path, sock_path, db_path = _resolve_search_paths(args)
    pool = items(root)
    all_chunks: list[dict] = []
    chunk_by_id: dict[str, dict] = {}
    for item in pool:
        for ch in chunk_item(item):
            if ch["id"] not in chunk_by_id:
                chunk_by_id[ch["id"]] = ch
                all_chunks.append(ch)
    ids = [ch["id"] for ch in all_chunks]

    if not sock_path or not db_path:
        out({
            "error": "search_unconfigured",
            "message": "Semantic search socket and db paths are required.",
            "total_chunks": len(ids),
            "embedded": 0,
            "remaining": len(ids),
        })
        sys.exit(1)

    batch_timeout = max(0.2, float(args.search_timeout if args.search_timeout is not None else INDEX_BATCH_TIMEOUT))
    busy_wait = min(INDEX_BUSY_WAIT, max(batch_timeout, 1.0)) if batch_timeout < INDEX_BUSY_WAIT else INDEX_BUSY_WAIT

    if not _ensure_daemon(sock_path, db_path, bin_path, mod_path, time.monotonic() + busy_wait, wait_busy_secs=busy_wait):
        out({
            "error": "search_unavailable",
            "message": "Semantic search daemon is unavailable or busy past wait limit.",
            "total_chunks": len(ids),
            "embedded": 0,
            "remaining": len(ids),
        })
        sys.exit(1)

    try:
        miss_resp = _socket_rpc(sock_path, {"op": "missing", "ids": ids}, time.monotonic() + batch_timeout)
        missing_ids = [cid for cid in miss_resp.get("missing", []) if cid in chunk_by_id]
    except Exception as exc:
        out({
            "error": "index_failed",
            "message": f"Failed to query missing vectors: {exc}",
            "total_chunks": len(ids),
            "embedded": 0,
            "remaining": len(ids),
        })
        sys.exit(1)

    embedded_total = 0
    total_missing = len(missing_ids)
    for i in range(0, total_missing, INDEX_BATCH_SIZE):
        batch_ids = missing_ids[i : i + INDEX_BATCH_SIZE]
        batch_items = [{"id": cid, "text": chunk_by_id[cid]["text"]} for cid in batch_ids]
        try:
            emb_resp = _socket_rpc(sock_path, {"op": "embed", "items": batch_items}, time.monotonic() + batch_timeout)
            embedded_total += int(emb_resp.get("embedded", 0))
        except Exception as exc:
            out({
                "error": "index_interrupted",
                "message": f"Indexing interrupted: {exc}",
                "total_chunks": len(ids),
                "embedded": embedded_total,
                "remaining": max(0, total_missing - embedded_total),
            })
            sys.exit(1)

    try:
        gc_resp = _socket_rpc(sock_path, {"op": "gc", "ids": ids}, time.monotonic() + batch_timeout)
        gc_deleted = int(gc_resp.get("deleted", 0))
    except Exception as exc:
        out({
            "error": "gc_failed",
            "message": f"Vectors saved, but garbage collection failed: {exc}",
            "total_chunks": len(ids),
            "embedded": embedded_total,
            "remaining": 0,
        })
        sys.exit(1)

    out({
        "status": "ok",
        "total_items": len(pool),
        "total_chunks": len(ids),
        "embedded": embedded_total,
        "skipped_existing": len(ids) - total_missing,
        "gc_deleted": gc_deleted,
    })


def resolve(root: Path, ref: str) -> dict:
    ref = ref.strip().removeprefix("[[").removesuffix("]]").split("|")[0]
    pool = items(root)
    candidate = (root / ref).resolve() if not ref.startswith("/") else Path(ref).resolve()
    for item in pool:
        if (root / item["path"]).resolve() == candidate:
            return item
    name = ref.removesuffix(".md")
    m = re.match(r"^([a-z0-9-]+)/(\d{1,3})$", name)
    matches = []
    if m:
        matches = [i for i in pool if i["topic"] == m.group(1) and int(i["id"]) == int(m.group(2))]
    else:
        base = name.rsplit("/", 1)[-1]
        matches = [i for i in pool if base in (i["slug"], f'{i["id"]}-{i["slug"]}', Path(i["path"]).stem)]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise KbError(f"Ambiguous ref {ref!r}: " + ", ".join(i["path"] for i in matches))
    raise KbError(f"Item not found: {ref!r}. Use search first.")


def cmd_read(root: Path, args) -> None:
    item = resolve(root, args.ref)
    text = (root / item["path"]).read_text(encoding="utf-8", errors="replace")
    row = public(item)
    row["content"] = text
    out(row)


def normalize_source(source: str) -> str:
    s = source.strip()
    if not re.match(r"^https?://", s):
        return s.lower()
    parts = urlsplit(s)
    host = parts.netloc.lower().removeprefix("www.").removeprefix("m.")
    path = parts.path.rstrip("/")
    m = re.match(r"^/(?:[^/]+/)?(?:reel|reels|p|tv)/([A-Za-z0-9_-]+)", path)
    if host.endswith("instagram.com") and m:
        return f"instagram:{m.group(1)}"
    if host in ("youtu.be",):
        return f"youtube:{path.strip('/')}"
    if host.endswith("youtube.com"):
        v = re.search(r"(?:^|&)v=([^&]+)", parts.query)
        if v:
            return f"youtube:{v.group(1)}"
    if host == "github.com":
        return "github:" + "/".join(path.strip("/").split("/")[:2]).lower()
    return f"{host}{path}".lower()


@contextmanager
def lock(root: Path):
    git_dir = root / ".git"
    lock_path = git_dir / "kb-add.lock" if git_dir.is_dir() else Path("/tmp") / f"kb-add-{abs(hash(str(root)))}.lock"
    with open(lock_path, "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def git(root: Path, *argv: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(root), *argv], capture_output=True, text=True, check=check)


def derived_paths(root: Path) -> list[str]:
    paths = [p for p in DERIVED if (root / p).exists()]
    paths += [p.relative_to(root).as_posix() for p in sorted((root / "topics").glob("*/INDEX.md"))]
    return paths


def clean_derived(root: Path) -> set[str]:
    """Derived files with no uncommitted changes (safe to include in our commit)."""
    tracked = set(git(root, "ls-files", "--", *derived_paths(root)).stdout.split())
    dirty = set()
    for line in git(root, "status", "--porcelain", "--", *derived_paths(root)).stdout.splitlines():
        dirty.add(line[3:].strip())
    return tracked - dirty


DEFAULT_RULES = """# Knowledge base

One item is one Markdown file in topics/<topic>/items/NNN-slug.md with frontmatter
(id, slug, source, type, date_added, status, topic, tags) and a # title.
Add items with kb_add: it checks duplicates, assigns the id, rebuilds INDEX.md
and commits. Do not edit indexes by hand.
"""


def ensure_base(root: Path) -> bool:
    """Create an empty knowledge base at root on first use. Returns True if created."""
    if (root / "topics").is_dir():
        return False
    if root.exists() and (not root.is_dir() or any(p.name != ".git" for p in root.iterdir())):
        raise KbError(f"{root} exists and is not a knowledge base (no topics/ folder); choose an empty or new folder")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    (root / "topics").mkdir()
    (root / "topics" / ".gitkeep").write_text("", encoding="utf-8")
    (root / "AGENTS.md").write_text(DEFAULT_RULES, encoding="utf-8")
    builtin_rebuild(root)
    if git(root, "rev-parse", "--git-dir", check=False).returncode != 0:
        git(root, "init", "-q")
    git(root, "add", "--", "AGENTS.md", "INDEX.md", "topics/.gitkeep")
    identity = [] if git(root, "config", "user.email", check=False).stdout.strip() else \
        ["-c", "user.name=Knowledge Base", "-c", "user.email=kb@localhost"]
    git(root, *identity, "commit", "-q", "-m", "KB: empty knowledge base", check=False)
    return True


def builtin_rebuild(root: Path) -> None:
    lines = ["# Index", ""]
    pool = items(root)
    for topic in sorted({i["topic"] for i in pool}):
        lines += [f"## {topic}", ""]
        lines += [f"- [{i['id']} {i['title']}]({i['path']})" + (f" — {', '.join(i['tags'])}" if i["tags"] else "")
                  for i in pool if i["topic"] == topic]
        lines.append("")
    (root / "INDEX.md").write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")


def rebuild_and_commit(root: Path, paths: list[str], message: str, clean_before: set[str], commit: bool) -> dict:
    script = root / "scripts" / "kb-rebuild.py"
    if script.is_file():
        proc = subprocess.run([sys.executable, str(script)], cwd=root, capture_output=True, text=True)
        result = {"rebuild": "ok" if proc.returncode == 0 else "failed",
                  "rebuild_output": (proc.stdout + proc.stderr).strip()[-800:]}
    else:
        builtin_rebuild(root)
        proc = subprocess.CompletedProcess([], 0)
        result = {"rebuild": "ok", "rebuild_output": "built-in INDEX.md"}
    if proc.returncode != 0 or not commit:
        result["commit"] = None
        return result
    if git(root, "rev-parse", "--git-dir", check=False).returncode != 0:
        result["commit"] = None
        result["commit_note"] = "not a git repository"
        return result
    changed_derived = {line[3:].strip() for line in git(root, "status", "--porcelain", "--", *derived_paths(root)).stdout.splitlines()}
    included = sorted(clean_before & changed_derived)
    skipped = sorted(changed_derived - clean_before)
    files = paths + included
    git(root, "add", "--", *[p for p in files if (root / p).exists()])
    identity = [] if git(root, "config", "user.email", check=False).stdout.strip() else \
        ["-c", "user.name=Knowledge Base", "-c", "user.email=kb@localhost"]
    done = git(root, *identity, "commit", "--only", "-m", message, "--", *files, check=False)
    if done.returncode != 0:
        result["commit"] = None
        result["commit_error"] = (done.stdout + done.stderr).strip()[-800:]
        return result
    result["commit"] = git(root, "rev-parse", "--short", "HEAD").stdout.strip()
    result["committed_files"] = files
    if skipped:
        result["not_committed_indexes"] = skipped
        result["commit_note"] = ("Regenerated indexes already had someone else's uncommitted changes, "
                                 "so only the item was committed; indexes stay regenerated in the working tree.")
    return result


def cmd_add(root: Path, args) -> None:
    topic = args.topic.strip()
    slug = args.slug.strip().lower()
    if not TOPIC_RE.match(topic):
        raise KbError("topic must be kebab-case")
    if not SLUG_RE.match(slug):
        raise KbError("slug must be kebab-case latin, e.g. video-editing-workflows")
    topic_dir = root / "topics" / topic
    if not topic_dir.is_dir() and not args.create_topic:
        existing = sorted(p.name for p in (root / "topics").iterdir() if p.is_dir())
        raise KbError(f"Unknown topic {topic!r}. Existing: {', '.join(existing)}. Pass create_topic only if none fits.")
    body = Path(args.body_file).read_text(encoding="utf-8") if args.body_file else (sys.stdin.read() if not sys.stdin.isatty() else "")
    body = body.strip()
    if body.startswith("---"):
        raise KbError("Pass only the markdown body; frontmatter is generated")
    if body.startswith("# "):
        body = body.split("\n", 1)[1].strip() if "\n" in body else ""
    tags = [t.strip().lower().replace(" ", "-") for t in args.tags.split(",") if t.strip()]
    if not tags:
        raise KbError("At least one tag is required")
    with lock(root):
        pool = items(root)
        norm = normalize_source(args.source)
        is_url = bool(re.match(r"^https?://", args.source.strip()))
        dups = [i for i in pool if i["slug"] == slug or (is_url and normalize_source(i["source"]) == norm)]
        if dups and not args.force:
            out({"status": "duplicate", "message": "Similar item already exists; update it instead or pass force with a distinct slug.",
                 "duplicates": [public(i) for i in dups]})
            sys.exit(3)
        if any(i["slug"] == slug for i in pool):
            raise KbError(f"Slug {slug!r} already used; choose another")
        ids = [int(i["id"]) for i in pool if i["topic"] == topic]
        new_id = f"{(max(ids) + 1) if ids else 1:03d}"
        rel = f"topics/{topic}/items/{new_id}-{slug}.md"
        status = args.status or "pointer"
        title = args.title.strip()
        frontmatter = "\n".join([
            "---", f"id: {new_id}", f"slug: {slug}", f"source: {args.source.strip()}",
            f"type: {args.type.strip()}", f"date_added: {args.date or date.today().isoformat()}",
            f"status: {status}", f"topic: {topic}", f"tags: [{', '.join(tags)}]", "---", "", "",
        ])
        text = f"{frontmatter}# {title}\n\n{body}\n" if body else f"{frontmatter}# {title}\n"
        if args.dry_run:
            out({"status": "dry-run", "path": rel, "content": text})
            return
        clean_before = clean_derived(root) if (root / ".git").exists() else set()
        (root / "topics" / topic / "items").mkdir(parents=True, exist_ok=True)
        path = root / rel
        with open(path, "x", encoding="utf-8") as handle:
            handle.write(text)
        result = rebuild_and_commit(root, [rel], f"KB: {new_id} {slug} — {title}", clean_before, not args.no_commit)
        out({"status": "added", "path": rel, "abs_path": str(path), "id": new_id, "topic": topic, "slug": slug, **result})


def cmd_remove(root: Path, args) -> None:
    with lock(root):
        item = resolve(root, args.ref)
        clean_before = clean_derived(root) if (root / ".git").exists() else set()
        tracked = git(root, "ls-files", "--error-unmatch", item["path"], check=False).returncode == 0
        (root / item["path"]).unlink()
        paths = [item["path"]] if tracked else []
        result = rebuild_and_commit(root, paths, f"KB: remove {item['id']} {item['slug']}", clean_before,
                                    not args.no_commit and tracked)
        out({"status": "removed", "path": item["path"], **result})


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", default=os.environ.get("KB_ROOT"), required=not os.environ.get("KB_ROOT"))
    parser.add_argument("--semantic", action="store_true")
    parser.add_argument("--search-binary", default=None)
    parser.add_argument("--search-model", default=None)
    parser.add_argument("--search-socket", default=None)
    parser.add_argument("--search-db", default=None)
    parser.add_argument("--search-timeout", type=float, default=None)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("topics")
    sub.add_parser("index")
    s = sub.add_parser("search")
    s.add_argument("query", nargs="*")
    s.add_argument("--topic")
    s.add_argument("--tag")
    s.add_argument("--limit", type=int, default=10)
    r = sub.add_parser("read")
    r.add_argument("ref")
    a = sub.add_parser("add")
    for name in ("topic", "title", "slug", "source", "type", "tags"):
        a.add_argument(f"--{name}", required=True)
    a.add_argument("--status")
    a.add_argument("--date")
    a.add_argument("--body-file")
    a.add_argument("--force", action="store_true")
    a.add_argument("--create-topic", action="store_true")
    a.add_argument("--no-commit", action="store_true")
    a.add_argument("--dry-run", action="store_true")
    d = sub.add_parser("remove")
    d.add_argument("ref")
    d.add_argument("--no-commit", action="store_true")
    args = parser.parse_args()
    root = Path(args.root).expanduser().resolve()
    try:
        ensure_base(root)
        {"topics": cmd_topics, "index": cmd_index, "search": cmd_search, "read": cmd_read, "add": cmd_add, "remove": cmd_remove}[args.cmd](root, args)
    except KbError as error:
        out({"error": str(error)})
        sys.exit(2)


if __name__ == "__main__":
    main()
