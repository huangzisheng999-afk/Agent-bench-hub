"""Check the Git index, including exactly the blobs that would be published."""
import hashlib
import json
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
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


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def main():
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
    print(f"OK: {len(files)} tracked files, {len(expected)} reference data hashes")


if __name__ == "__main__":
    main()
