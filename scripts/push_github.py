"""Push local job-hunter changes to GitHub in a single atomic commit via `gh api`.

Respects ignore rules so secrets and personal data (.env, data/, reports/, output/,
personal config JSONs) are never uploaded.
"""
from __future__ import annotations

import base64
import datetime
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

REPO = "leduardobeltrao/job-hunter"
BRANCH = "main"
ROOT = Path(__file__).resolve().parent.parent

SECRET_PATTERNS = [
    re.compile(r"gh[po]_[A-Za-z0-9]{20,}"),
    re.compile(r"AIza[0-9A-Za-z\-_]{30,}"),
    re.compile(r"gsk_[A-Za-z0-9]{20,}"),
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"apify_api_[A-Za-z0-9]{20,}"),
    re.compile(r"dudu1198dudu@gmail\.com", re.IGNORECASE),
]

IGNORED_DIRS = {
    ".venv",
    "__pycache__",
    ".git",
    "data",
    "reports",
    "output",
}

IGNORED_FILES = {
    ".env",
    "=",
    ".DS_Store",
    "Thumbs.db",
    "config/portfolio_agentes.txt",
    "config/profile.json",
    "config/resume_master.json",
    "config/candidate_profile.json",
    "config/contacts.json",
}

IGNORED_SUFFIXES = (".pyc", ".pyo", ".pyd", ".log", ".lnk")


def gh_api(endpoint: str, method: str = "GET", payload: dict | None = None) -> dict:
    cmd = ["gh", "api", endpoint, "-X", method]
    stdin_data = None
    if payload is not None:
        cmd.extend(["--input", "-"])
        stdin_data = json.dumps(payload).encode("utf-8")
    proc = subprocess.run(cmd, input=stdin_data, capture_output=True)
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace")
        raise RuntimeError(f"gh api {method} {endpoint} failed: {err}")
    return json.loads(proc.stdout.decode("utf-8"))


def git_blob_sha(data: bytes) -> str:
    header = f"blob {len(data)}\0".encode("utf-8")
    return hashlib.sha1(header + data).hexdigest()


def collect_local_files() -> dict[str, Path]:
    files: dict[str, Path] = {}
    for path in ROOT.rglob("*"):
        if not path.is_file():
            continue
        rel_parts = path.relative_to(ROOT).parts
        if any(part in IGNORED_DIRS for part in rel_parts[:-1]):
            continue
        rel_posix = "/".join(rel_parts)
        if rel_posix in IGNORED_FILES:
            continue
        if path.name in IGNORED_FILES or path.name.endswith(IGNORED_SUFFIXES):
            continue
        files[rel_posix] = path
    return files


def has_secret(data: bytes) -> str | None:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    for pat in SECRET_PATTERNS:
        if pat.search(text):
            return pat.pattern
    return None


def main() -> int:
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    today = datetime.date.today().isoformat()
    custom_message = " ".join(sys.argv[1:]).strip() if len(sys.argv) > 1 else ""

    ref = gh_api(f"repos/{REPO}/git/ref/heads/{BRANCH}")
    head_sha = ref["object"]["sha"]
    head_commit = gh_api(f"repos/{REPO}/git/commits/{head_sha}")
    base_tree_sha = head_commit["tree"]["sha"]

    remote_tree = gh_api(f"repos/{REPO}/git/trees/{base_tree_sha}?recursive=1")
    remote_blobs = {
        item["path"]: item["sha"]
        for item in remote_tree.get("tree", [])
        if item.get("type") == "blob"
    }

    local_files = collect_local_files()
    changed_files: list[tuple[str, bytes, bool]] = []

    for rel_path, file_path in sorted(local_files.items()):
        data = file_path.read_bytes()
        sha = git_blob_sha(data)
        if remote_blobs.get(rel_path) == sha:
            continue

        matched = has_secret(data)
        if matched:
            print(f"[{now}] [ABORTADO] Possivel segredo/PII detectado em {rel_path} (padrao: {matched}).")
            return 2

        changed_files.append((rel_path, data, rel_path in remote_blobs))

    if not changed_files:
        print(f"[{now}] Nenhuma alteracao para subir — repositorio ja esta atualizado.")
        return 0

    tree_entries: list[dict] = []
    added: list[str] = []
    modified: list[str] = []

    for rel_path, data, existed in changed_files:
        blob = gh_api(
            f"repos/{REPO}/git/blobs",
            method="POST",
            payload={
                "content": base64.b64encode(data).decode("ascii"),
                "encoding": "base64",
            },
        )
        tree_entries.append(
            {
                "path": rel_path,
                "mode": "100644",
                "type": "blob",
                "sha": blob["sha"],
            }
        )
        if existed:
            modified.append(rel_path)
        else:
            added.append(rel_path)

    if custom_message:
        message = custom_message
    else:
        summary_parts = []
        if added:
            summary_parts.append(f"{len(added)} added")
        if modified:
            summary_parts.append(f"{len(modified)} modified")
        header = f"Daily sync ({today}): {', '.join(summary_parts)}"
        details = [f"+ {p}" for p in added] + [f"~ {p}" for p in modified]
        message = header + "\n\n" + "\n".join(details[:30])

    print(f"[{now}] Subindo {len(added)} novos e {len(modified)} modificados...")
    new_tree = gh_api(
        f"repos/{REPO}/git/trees",
        method="POST",
        payload={"base_tree": base_tree_sha, "tree": tree_entries},
    )
    new_commit = gh_api(
        f"repos/{REPO}/git/commits",
        method="POST",
        payload={
            "message": message,
            "tree": new_tree["sha"],
            "parents": [head_sha],
        },
    )
    gh_api(
        f"repos/{REPO}/git/refs/heads/{BRANCH}",
        method="PATCH",
        payload={"sha": new_commit["sha"], "force": False},
    )

    print(f"[{now}] Commit publicado: {new_commit['sha'][:7]} — {message.splitlines()[0]}")
    if added:
        print("Novos:")
        for p in added:
            print(f"  + {p}")
    if modified:
        print("Modificados:")
        for p in modified:
            print(f"  ~ {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
