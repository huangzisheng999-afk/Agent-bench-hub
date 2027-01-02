"""Check the Git index, including exactly the blobs that would be published."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

PRIVATE_PATH = re.compile(
    r"(?i)(?:^|/)(?:\.env(?:\..*)?|evidence|mcp-data|appearance\.json|"
    r"custom_providers\.json|agent-logos|\.venv|__pycache__|node_modules|build|dist|"
    r"demos|\.workbuddy[^/]*|\.impeccable|\.screenshots|AGENTS\.md|"
    r".*agenthub.*|.*superagent.*|collab_design\.py|collab-design-baseline\.json|"
    r"collaboration\.(?:css|js)|tests_collaboration\.py|verify_collab_ui\.py|"
    r"capture_collab_design\.js|build_.*penpot.*\.py)(?:/|$)"
    r"|\.(exe|dll|lnk|bak|log|db|sqlite\d*|jsonl|zip|nupkg|key|pfx|pem|penpot|pyc)$"
)
SENSITIVE = re.compile(
    rb"(?i)(?:[a-z]:[\\/]+users[\\/]+(?!public[\\/])|"
    rb"[a-z]:[\\/]+(?:AgentHub|codex_output|TraeOutput|agent-bench)(?:[\\/]|$)|"
    rb"AgentHubBridge|SuperagentBridge|BenchLink|"
    rb"(?:github_pat_|gh[pousr]_|sk-(?:proj-)?)[\w-]{32,}|"
    rb"AKIA[A-Z0-9]{16}|-----BEGIN (?:RSA |OPENSSH |EC )?PRIVATE KEY-----|"
    rb"(?:api_?key|password|secret)\s*[:=]\s*['\x22][A-Za-z0-9_+/=-]{32,}['\x22])"
)
SELF_ALLOW = {"tools/check_release.py"}
STRICT_RELEASE_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def verify_release_tag(
    ref: str,
    app_version: str,
    *,
    event_name: str = "push",
    workflow_version: str | None = None,
    require_release_notes: bool = False,
    root: Path | None = None,
) -> dict[str, object]:
    """Verify strict release version and tag alignment before allowing public publish.

    - ``workflow_dispatch`` is always treated as a verification candidate (never publishes).
    - ``push`` on a tag MUST strictly equal ``refs/tags/v<app_version>`` where ``app_version``
      matches ``version.py`` (and ``workflow_version`` if supplied) and has no prerelease suffix.
    """
    ver = str(app_version or "").strip()
    if not ver:
        raise ValueError("APP_VERSION cannot be empty")
    if workflow_version is not None and str(workflow_version).strip() != ver:
        raise ValueError(
            f"Workflow APP_VERSION ({workflow_version!r}) does not match version.py ({ver!r})"
        )
    expected_ref = f"refs/tags/v{ver}"
    ev = str(event_name or "").strip().lower()
    ref_s = str(ref or "").strip()

    if ev == "workflow_dispatch":
        return {
            "ok": True,
            "channel": "candidate",
            "publishAllowed": False,
            "version": ver,
            "expectedRef": expected_ref,
            "ref": ref_s,
        }

    if ev != "push":
        raise ValueError(f"Unsupported release trigger event for public publish: {event_name!r}")

    if not STRICT_RELEASE_VERSION_RE.fullmatch(ver):
        raise ValueError(
            f"Public release APP_VERSION must be a stable X.Y.Z version, got {ver!r}"
        )

    if ref_s != expected_ref:
        raise ValueError(
            f"Release tag mismatch: got {ref_s!r}, expected exact tag {expected_ref!r} "
            "(prerelease or mismatched tags are blocked from publishing)"
        )

    if require_release_notes:
        base = Path(root) if root is not None else ROOT
        notes = base / f"RELEASE_NOTES_{ver}.md"
        if not notes.is_file():
            raise ValueError(f"Missing release notes file for public release: {notes.name}")

    return {
        "ok": True,
        "channel": "public",
        "publishAllowed": True,
        "version": ver,
        "expectedRef": expected_ref,
        "ref": ref_s,
    }


def check_git_index() -> tuple[int, int]:
    files = [f for f in git("ls-files", "-z").decode().strip("\0").split("\0") if f]
    banks = json.loads(git("show", ":tools/banks.json"))
    expected = {"app/data/" + name for name in banks}
    problems = sorted(expected - set(files))
    for name in files:
        if PRIVATE_PATH.search(name):
            problems.append(name)
            continue
        data = git("show", ":" + name)
        if name in expected:
            rel_key = name[len("app/data/"):]
            if hashlib.sha256(data).hexdigest() != banks.get(rel_key, banks.get(Path(name).name)):
                problems.append(name)
        elif name.startswith("app/data/") and name.endswith((".bin", ".json")):
            problems.append(name)
        if name not in SELF_ALLOW and b"\0" not in data and SENSITIVE.search(data):
            problems.append(name)
    if problems:
        raise SystemExit("Review before publishing: " + ", ".join(sorted(set(problems))))
    return len(files), len(expected)


def main():
    parser = argparse.ArgumentParser(description="Verify Git release allowlist, reference hashes, and tag alignment.")
    parser.add_argument("--verify-release-tag", default=None, help="Verify a Git ref against refs/tags/v<APP_VERSION>.")
    parser.add_argument("--event-name", default="push", help="GitHub Actions event name (push or workflow_dispatch).")
    parser.add_argument("--workflow-version", default=None, help="Workflow env APP_VERSION to verify against version.py.")
    parser.add_argument("--require-release-notes", action="store_true", help="Require RELEASE_NOTES_<version>.md on public tag push.")
    args = parser.parse_args()

    if args.verify_release_tag is not None:
        import version as _ver
        try:
            res = verify_release_tag(
                args.verify_release_tag,
                _ver.APP_VERSION,
                event_name=args.event_name,
                workflow_version=args.workflow_version,
                require_release_notes=args.require_release_notes,
                root=ROOT,
            )
        except ValueError as exc:
            raise SystemExit(f"Release tag gate failed: {exc}") from None
        print(
            f"TAG_OK: channel={res['channel']} publishAllowed={res['publishAllowed']} "
            f"version={res['version']} ref={res['ref']}"
        )
        return

    file_count, bank_count = check_git_index()
    print(f"OK: {file_count} tracked files, {bank_count} reference data hashes")


if __name__ == "__main__":
    main()
