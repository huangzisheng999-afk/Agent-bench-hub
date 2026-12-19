"""Check the Git index, including exactly the blobs that would be published."""
import hashlib
import json
from pathlib import Path
import re
import subprocess
from io import BytesIO
from zipfile import BadZipFile, ZipFile

ROOT = Path(__file__).resolve().parents[1]
DESIGN_MANIFEST = "demos/snowy-release/release-files.txt"
PRIVATE_PATH = re.compile(
    r"(?i)(?:^|/)(?:\.env(?:\..*)?|evidence|mcp-data|appearance\.json|"
    r"agent-logos|\.venv|__pycache__|node_modules|build|dist)(?:/|$)"
    r"|\.(exe|dll|lnk|bak|log|db|sqlite\d*|jsonl|zip|nupkg|key|pfx|pem|penpot|pyc)$"
)
SENSITIVE = re.compile(
    rb"(?i)(?:[a-z]:[\\/]+users[\\/]+(?!public[\\/])|"
    rb"(?:github_pat_|gh[pousr]_|sk-(?:proj-)?)[\w-]{32,}|"
    rb"AKIA[A-Z0-9]{16}|-----BEGIN (?:RSA |OPENSSH |EC )?PRIVATE KEY-----|"
    rb"(?:api_?key|password|secret)\s*[:=]\s*['\x22][A-Za-z0-9_+/=-]{32,}['\x22])"
)


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def main():
    files = git("ls-files", "-z").decode().strip("\0").split("\0")
    banks = json.loads(git("show", ":tools/banks.json"))
    expected = {"app/data/" + name for name in banks}
    problems = sorted(expected - set(files))
    try:
        records = git("show", ":" + DESIGN_MANIFEST).decode("utf8").splitlines()
        approved_designs = {
            "demos/snowy-release/" + name
            for scope, name in (line.split(" ", 1) for line in records)
            if scope == "source" and name.lower().endswith(".penpot")
        }
    except (subprocess.CalledProcessError, UnicodeError, ValueError):
        approved_designs = set()
    indexed_designs = {name for name in files if name.lower().endswith(".penpot")}
    problems.extend(sorted(approved_designs - set(files)))
    problems.extend(sorted(indexed_designs - approved_designs))
    for name in files:
        if PRIVATE_PATH.search(name) and name not in approved_designs:
            problems.append(name)
            continue
        data = git("show", ":" + name)
        if name in approved_designs:
            try:
                with ZipFile(BytesIO(data)) as archive:
                    members = [member for member in archive.infolist() if not member.is_dir()]
                    if not members or any(
                        Path(member.filename).is_absolute()
                        or ".." in Path(member.filename).parts
                        or Path(member.filename).suffix.lower() not in {".json", ".png"}
                        for member in members
                    ):
                        problems.append(name)
                    for member in members:
                        payload = archive.read(member)
                        if SENSITIVE.search(payload):
                            problems.append(name)
            except (BadZipFile, OSError, RuntimeError):
                problems.append(name)
        if name in expected:
            if hashlib.sha256(data).hexdigest() != banks[Path(name).name]:
                problems.append(name)
        elif name.startswith("app/data/") and name.endswith((".bin", ".json")):
            problems.append(name)
        if b"\0" not in data and SENSITIVE.search(data):
            problems.append(name)
    if problems:
        raise SystemExit("Review before publishing: " + ", ".join(sorted(set(problems))))
    print(f"OK: {len(files)} tracked files, {len(expected)} reference data hashes")


if __name__ == "__main__":
    main()
