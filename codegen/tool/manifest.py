"""Incremental generation: content hashing, pruning, and a reproducible check mode.

The unit of incrementality is a *file*, not a query. A render pass produces a complete map of
relative path to text; this module decides which of those need to reach the disk. That is enough to
make a small edit cheap (one query file plus the metadata changes) without tracking a dependency
graph between inputs, and it makes the decision verifiable from the manifest alone.

Three properties matter more than speed here:

* unchanged files are not rewritten, so a build does not dirty the tree or invalidate a compiler
  cache the user did not ask it to;
* files this generator owned and no longer produces are deleted, so a removed query cannot keep
  compiling from its stale output;
* a file the generator never owned is left alone and only reported, because deleting someone's
  hand-written file is not what a build tool gets to decide.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field

MANIFEST_NAME = "manifest.json"
TOOL_ID = "codegen/tool"


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass
class Entry:
    """One recorded output: what we last wrote there, and how big it was."""

    sha256: str
    bytes: int

    def to_dict(self) -> dict[str, object]:
        return {"sha256": self.sha256, "bytes": self.bytes}


@dataclass
class Manifest:
    """Last successful render of a group, as recorded on disk."""

    tool: str = TOOL_ID
    contract: int = 0
    inputs: dict[str, str] = field(default_factory=dict)
    files: dict[str, Entry] = field(default_factory=dict)

    @staticmethod
    def load(path: str) -> "Manifest | None":
        try:
            with open(path, "rb") as handle:
                raw = json.loads(handle.read().decode("utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            # A manifest we cannot read is not evidence that nothing changed.
            raise ManifestUnreadable(path, str(exc)) from exc
        if not isinstance(raw, dict):
            raise ManifestUnreadable(path, "manifest is not an object")
        return Manifest(
            tool=str(raw.get("tool", "")),
            contract=int(raw.get("contract", 0) or 0),
            inputs={str(k): str(v) for k, v in dict(raw.get("inputs", {})).items()},
            files={str(k): Entry(str(v.get("sha256", "")), int(v.get("bytes", 0) or 0))
                   for k, v in dict(raw.get("files", {})).items()},
        )



class ManifestUnreadable(Exception):
    def __init__(self, path: str, why: str) -> None:
        super().__init__(f"{path}: unreadable manifest ({why})")
        self.path = path
        self.why = why


@dataclass
class Plan:
    """What a render would do to the output directory, before any of it happens."""

    out_dir: str
    write: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    prune: list[str] = field(default_factory=list)
    keep_foreign: list[str] = field(default_factory=list)
    stale_manifest: bool = False
    unreadable: str | None = None

    @property
    def changed(self) -> bool:
        return bool(self.write or self.prune or self.stale_manifest)

    def counts(self) -> dict[str, int]:
        return {"write": len(self.write), "unchanged": len(self.unchanged),
                "prune": len(self.prune), "foreign": len(self.keep_foreign)}

    def describe(self) -> str:
        parts = [f"{k}={v}" for k, v in sorted(self.counts().items())]
        if self.stale_manifest:
            parts.append("manifest=rewrite")
        return " ".join(parts)


def plan(out_dir: str, files: dict[str, str], inputs: dict[str, str], contract: int,
         manifest_path: str | None = None) -> Plan:
    """Decide which of `files` need writing into `out_dir`.

    A file is skipped only when the bytes on disk already equal what we would write; the recorded
    hash is used to detect a tool-version change, and re-rendering every file, not to protect an
    edited output.
    """
    result = Plan(out_dir=out_dir)
    path = manifest_path or os.path.join(out_dir, MANIFEST_NAME)
    try:
        previous = Manifest.load(path)
    except ManifestUnreadable as exc:
        result.unreadable = str(exc)
        previous = None

    recorded = previous.files if previous is not None else {}
    result.stale_manifest = previous is None or previous.contract != contract or \
        previous.tool != TOOL_ID or previous.inputs != dict(sorted(inputs.items()))

    for rel in sorted(files):
        want = files[rel]
        full = os.path.join(out_dir, rel)
        if not os.path.exists(full):
            result.write.append(rel)
            continue
        try:
            with open(full, "rb") as handle:
                have = handle.read().decode("utf-8")
        except OSError:
            result.write.append(rel)
            continue
        if have == want:
            result.unchanged.append(rel)
        else:
            result.write.append(rel)

    owned = set(recorded)
    for rel in sorted(owned - set(files)):
        full = os.path.join(out_dir, rel)
        if os.path.exists(full):
            result.prune.append(rel)

    result.keep_foreign = sorted(_unowned_blood(out_dir, owned | set(files)))
    return result


def manifest_text(inputs: dict[str, str], files: dict[str, str], contract: int) -> str:
    """The recorded state of a group, sorted so a regenerated manifest is byte-identical."""
    body = {
        "tool": TOOL_ID,
        "contract": contract,
        "inputs": {k: inputs[k] for k in sorted(inputs)},
        "files": {k: {"sha256": digest(files[k]), "bytes": len(files[k].encode())}
                  for k in sorted(files)},
    }
    return json.dumps(body, indent=2, sort_keys=True) + "\n"


def _unowned_blood(out_dir: str, known: set[str]) -> list[str]:
    """`.blood` files in the output tree that this generator never wrote."""
    if not os.path.isdir(out_dir):
        return []
    out: list[str] = []
    for root, dirs, names in os.walk(out_dir):
        dirs.sort()
        for name in sorted(names):
            if not name.endswith(".blood"):
                continue
            rel = os.path.relpath(os.path.join(root, name), out_dir).replace(os.sep, "/")
            if rel not in known:
                out.append(rel)
    return out


def apply(out_dir: str, files: dict[str, str], inputs: dict[str, str], contract: int,
          check: bool = False, prune: bool = True) -> tuple[Plan, list[str]]:
    """Run the plan. Returns the plan and any failures, each naming the full path it could not use."""
    result = plan(out_dir, files, inputs, contract)
    if check or not result.changed:
        return result, []
    failures: list[str] = []
    if result.write or result.prune or result.stale_manifest:
        try:
            os.makedirs(out_dir, exist_ok=True)
        except OSError as exc:
            # An output path that is a regular file, or a directory we may not create. A build step
            # that traces back has told the user less than one that names the path.
            return result, [f"{out_dir}: {exc}"]
    for rel in result.write:
        full = os.path.join(out_dir, rel)
        try:
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "wb") as handle:
                handle.write(files[rel].encode("utf-8"))
        except OSError as exc:
            failures.append(f"{full}: {exc}")
    if prune:
        for rel in result.prune:
            try:
                os.remove(os.path.join(out_dir, rel))
            except OSError as exc:
                failures.append(f"{os.path.join(out_dir, rel)}: {exc}")
    manifest = os.path.join(out_dir, MANIFEST_NAME)
    try:
        with open(manifest, "wb") as handle:
            handle.write(manifest_text(inputs, files, contract).encode("utf-8"))
    except OSError as exc:
        failures.append(f"{manifest}: {exc}")
    return result, failures
