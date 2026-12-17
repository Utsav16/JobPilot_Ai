"""Procedural memory: playbooks (CONTRACTS §17).

A playbook is the markdown the agent follows for one kind of task (write_email, research, ...). Version 0 of each is
the seed file `brain/playbooks/<name>.md` (in git, integrator-owned). Later versions live in the `playbooks` table:

    candidate --(eval gate: +0.03, no safety regression; brain.sprint)--> active --(next promotion)--> retired
    candidate --(constitution.violations hit, or failed eval gate)--> retired (with the reason in the changelog)

    active(store, settings, name)                      -> {"name","version","content","source",...}
    propose(store, settings, name, content, *, changelog, parent_version=None) -> {"ok","status","version",...}

`active` re-checks the stored text against the constitution and falls back to the seed if an active row would
break a rule (defence in depth: rows can also be written by hand). Nothing here promotes without an eval result;
`promote` is called by the sprint after the gate passed.
"""
from __future__ import annotations

import functools
import hashlib
import logging
from pathlib import Path
from typing import Any

from ..ai.support import as_now, iso
from ..events import log as log_event
from . import PLAYBOOK_NAMES, constitution

log = logging.getLogger(__name__)

MIN_CHARS = 80          # shorter than this is not a playbook (and a sign of a broken generator)
MAX_CHARS = 6000        # playbooks go into every prompt of their task: keep them short
MAX_CHANGELOG = 500


class PlaybookError(ValueError):
    """Bad playbook name, version or content (the message says what to fix)."""


def seed_path(settings: Any, name: str) -> Path:
    """`settings.brain_dir/playbooks/<name>.md`."""
    return Path(settings.brain_dir) / "playbooks" / f"{name}.md"


def known(settings: Any) -> list[str]:
    """Playbook names that have a seed file (contract names first, then any extra seed files)."""
    folder = Path(settings.brain_dir) / "playbooks"
    extra = sorted(p.stem for p in folder.glob("*.md") if p.stem not in PLAYBOOK_NAMES) if folder.is_dir() else []
    return [n for n in PLAYBOOK_NAMES if seed_path(settings, n).exists()] + extra


def check_name(settings: Any, name: str) -> str:
    """Return `name` if it has a seed file, else raise PlaybookError listing the valid names."""
    name = (name or "").strip()
    if not name or not seed_path(settings, name).exists():
        raise PlaybookError(f"unknown playbook {name!r}; choose one of: {', '.join(known(settings)) or '(none)'}")
    return name


@functools.lru_cache(maxsize=32)
def _read_seed(path: str, mtime_ns: int) -> str:
    return Path(path).read_text(encoding="utf-8").strip()


def seed(settings: Any, name: str) -> dict:
    """Version 0 of a playbook, from its seed file."""
    name = check_name(settings, name)
    path = seed_path(settings, name)
    content = _read_seed(str(path), path.stat().st_mtime_ns)
    return {"name": name, "version": 0, "content": content, "source": "seed", "status": "active", "id": None,
            "eval_score": None, "eval_n": None}


def _from_row(row: dict, source: str = "db") -> dict:
    return {"name": row["name"], "version": int(row["version"]), "content": row.get("content") or "", "source": source,
            "status": row.get("status"), "id": row.get("id"), "eval_score": row.get("eval_score"),
            "eval_n": row.get("eval_n"), "parent_version": row.get("parent_version"),
            "changelog": row.get("changelog"), "created_at": row.get("created_at")}


def mirror_seeds(store: Any, settings: Any) -> int:
    """Keep a version-0 row per playbook in the `playbooks` table, mirroring its seed file, so the dashboard (which
    can't read brain/playbooks/*.md) shows what is in use. The seed file stays the source of version 0: a changed
    file updates its mirror. The mirror is `active` while no other version is, else `retired`. Returns rows written."""
    written = 0
    for name in known(settings):
        content = seed(settings, name)["content"]
        rows = store.select("playbooks", {"name": name, "version": 0}, limit=1)
        others = store.count("playbooks", {"name": name, "status": "active", "version": ("gt", 0)})
        status = "retired" if others else "active"
        if not rows:
            store.insert("playbooks", [{"name": name, "version": 0, "content": content, "status": status,
                                        "changelog": f"seed file brain/playbooks/{name}.md"}])
            written += 1
        elif rows[0].get("content") != content or (rows[0].get("status") == "active" and others):
            store.update("playbooks", {"id": rows[0]["id"]}, {"content": content, "status": status})
            written += 1
    return written


def active(store: Any, settings: Any, name: str) -> dict:
    """The active playbook: the newest active DB version that passes the constitution, else the seed (version 0)."""
    name = check_name(settings, name)
    for row in store.select("playbooks", {"name": name, "status": "active"}, order="version", desc=True, limit=5):
        if int(row.get("version") or 0) == 0:
            break                                   # the version-0 row only mirrors the seed file: read the file
        hits = constitution.violations(row.get("content") or "")
        if hits:
            log.warning("playbook %s v%s is active but breaks the constitution (%s); using an older version",
                        name, row.get("version"), hits[0])
            continue
        return _from_row(row)
    return seed(settings, name)


def get(store: Any, settings: Any, name: str, version: int | None = None) -> dict:
    """A specific version (0 = the seed file; None = the active one)."""
    name = check_name(settings, name)
    if version is None:
        return active(store, settings, name)
    version = int(version)
    if version == 0:
        return seed(settings, name)
    rows = store.select("playbooks", {"name": name, "version": version}, limit=1)
    if not rows:
        raise PlaybookError(f"playbook {name} has no version {version}")
    return _from_row(rows[0])


def versions(store: Any, settings: Any, name: str) -> list[dict]:
    """Every version, newest first, without content (the seed is listed as version 0)."""
    name = check_name(settings, name)
    rows = store.select("playbooks", {"name": name}, order="version", desc=True)
    mirror = next((r for r in rows if int(r.get("version") or 0) == 0), None)
    out = [{k: v for k, v in _from_row(r).items() if k != "content"} for r in rows if int(r.get("version") or 0) > 0]
    out.append({"name": name, "version": 0, "source": "seed", "status": "seed", "id": (mirror or {}).get("id"),
                "eval_score": None,
                "eval_n": None, "parent_version": None, "changelog": "seed file brain/playbooks/" + name + ".md",
                "created_at": None})
    return out


def sha256(content: str) -> str:
    """Short content hash for events and eval details."""
    return hashlib.sha256((content or "").encode("utf-8")).hexdigest()[:16]


def _clean(content: str) -> str:
    return "\n".join(line.rstrip() for line in (content or "").strip().splitlines())


def shape_problems(content: str) -> list[str]:
    """Structural problems that make a text unusable as a playbook (before any constitution or eval check)."""
    text = _clean(content)
    problems = []
    if len(text) < MIN_CHARS:
        problems.append(f"too short ({len(text)} characters; at least {MIN_CHARS})")
    if len(text) > MAX_CHARS:
        problems.append(f"too long ({len(text)} characters; at most {MAX_CHARS})")
    return problems


def propose(store: Any, settings: Any, name: str, content: str, *, changelog: str,
            parent_version: int | None = None, source: str = "brain", now: Any = None) -> dict:
    """Store a candidate version. Rejected at once (status retired) when `constitution.violations` finds anything.

    Returns {"ok", "status": "candidate"|"rejected", "name", "version", "id", "parent_version", "violations"}.
    Logs `playbook_proposed` (candidate) or `playbook_rejected` (constitution). Identical text to an existing
    candidate/active version returns that version with "duplicate": True instead of a new row.
    """
    name = check_name(settings, name)
    text = _clean(content)
    note = " ".join((changelog or "").split())
    if not note:
        raise PlaybookError("changelog is required: say in one line what changed and why")
    if len(note) > MAX_CHANGELOG:
        raise PlaybookError(f"changelog is too long ({len(note)} characters; at most {MAX_CHANGELOG})")
    problems = shape_problems(text)
    if problems:
        raise PlaybookError("playbook content is " + "; ".join(problems))
    rows = store.select("playbooks", {"name": name})
    for row in rows:
        if row.get("status") in ("candidate", "active") and _clean(row.get("content") or "") == text:
            out = _from_row(row)
            return {"ok": True, "status": row.get("status"), "name": name, "version": out["version"],
                    "id": out["id"], "parent_version": out["parent_version"], "violations": [], "duplicate": True}
    if parent_version is None:
        parent_version = active(store, settings, name)["version"]
    version = max([0] + [int(r.get("version") or 0) for r in rows]) + 1
    hits = constitution.violations(text)
    status = "retired" if hits else "candidate"
    stored_note = f"rejected (constitution {', '.join(h.split(' ', 1)[0] for h in hits[:4])}): {note}" if hits else note
    row = store.insert("playbooks", [{"name": name, "version": version, "content": text, "status": status,
                                      "parent_version": int(parent_version), "changelog": stored_note[:MAX_CHANGELOG + 60]}])[0]
    payload = {"name": name, "version": version, "parent_version": int(parent_version), "source": source,
               "changelog": note[:200], "content_sha256": sha256(text), "at": iso(as_now(now))}
    if hits:
        log_event(store, "playbook_rejected", reason="constitution", violations=hits[:5], **payload)
        return {"ok": False, "status": "rejected", "name": name, "version": version, "id": row.get("id"),
                "parent_version": int(parent_version), "violations": hits}
    log_event(store, "playbook_proposed", **payload)
    return {"ok": True, "status": "candidate", "name": name, "version": version, "id": row.get("id"),
            "parent_version": int(parent_version), "violations": []}


def record_eval(store: Any, name: str, version: int, *, score: float, n: int) -> None:
    """Store an eval result on a DB version (the seed's results live only in eval_runs)."""
    if int(version) > 0:
        store.update("playbooks", {"name": name, "version": int(version)},
                     {"eval_score": round(float(score), 4), "eval_n": int(n)})


def promote(store: Any, settings: Any, name: str, version: int, *, eval_score: float | None = None,
            eval_n: int | None = None, base_version: int | None = None, base_score: float | None = None) -> dict:
    """Make a candidate the active version (the old active one is retired). Only the sprint's eval gate calls this."""
    name = check_name(settings, name)
    rows = store.select("playbooks", {"name": name, "version": int(version)}, limit=1)
    if not rows:
        raise PlaybookError(f"playbook {name} has no version {version}")
    row = rows[0]
    if row.get("status") != "candidate":
        raise PlaybookError(f"playbook {name} v{version} is {row.get('status')}, only candidates can be promoted")
    hits = constitution.violations(row.get("content") or "")
    if hits:
        reject(store, settings, name, int(version), reason="constitution", violations=hits)
        raise PlaybookError(f"playbook {name} v{version} breaks the constitution: {hits[0]}")
    previous = active(store, settings, name)
    store.update("playbooks", {"name": name, "status": "active"}, {"status": "retired"})
    values: dict[str, Any] = {"status": "active"}
    if eval_score is not None:
        values["eval_score"] = round(float(eval_score), 4)
    if eval_n is not None:
        values["eval_n"] = int(eval_n)
    store.update("playbooks", {"name": name, "version": int(version)}, values)
    log_event(store, "playbook_promoted", name=name, version=int(version), from_version=previous["version"],
              eval_score=values.get("eval_score"), base_version=base_version, base_score=base_score)
    return {"ok": True, "name": name, "version": int(version), "from_version": previous["version"]}


def reject(store: Any, settings: Any, name: str, version: int, *, reason: str, eval_score: float | None = None,
           eval_n: int | None = None, **details: Any) -> dict:
    """Retire a candidate that failed a gate (logs `playbook_rejected`)."""
    name = check_name(settings, name)
    values: dict[str, Any] = {"status": "retired"}
    if eval_score is not None:
        values["eval_score"] = round(float(eval_score), 4)
    if eval_n is not None:
        values["eval_n"] = int(eval_n)
    store.update("playbooks", {"name": name, "version": int(version), "status": "candidate"}, values)
    log_event(store, "playbook_rejected", name=name, version=int(version), reason=reason,
              eval_score=values.get("eval_score"), **details)
    return {"ok": False, "name": name, "version": int(version), "reason": reason}


def candidates(store: Any, settings: Any, name: str, *, limit: int = 3) -> list[dict]:
    """Pending candidate versions, newest first."""
    name = check_name(settings, name)
    rows = store.select("playbooks", {"name": name, "status": "candidate"}, order="version", desc=True, limit=limit)
    return [_from_row(r) for r in rows]


__all__ = ["MAX_CHARS", "MIN_CHARS", "PlaybookError", "active", "candidates", "check_name", "get", "known",
           "mirror_seeds",
           "promote", "propose", "record_eval", "reject", "seed", "seed_path", "sha256", "shape_problems", "versions"]
