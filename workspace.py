"""One local checkout per problem. No changes to the operator's existing checkouts."""
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from snapshots import ID, matches, require


def settings(root, override=None):
    file = root / "repositories.json"
    data = json.loads(file.read_text()) if file.is_file() else {}
    require(isinstance(data, dict) and data.keys() <= {"default", "github"})
    default = override or data.get("default")
    if not default:
        return None, set()
    source = Path(default).expanduser().resolve()
    require((source / ".git").exists(), "No se encontró el repositorio local configurado.")
    repos = data.get("github", [])
    require(isinstance(repos, list) and all(matches(ID + "/" + ID, r) for r in repos))
    return source, {r.lower() for r in repos}


def path(root, pid):
    require(matches("[0-9a-f]{32}", pid))
    return (root / "repos" / pid).absolute()


def git(folder, *args):
    return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=folder,
                          env=dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0"),
                          check=True, timeout=180, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          stdin=subprocess.DEVNULL, text=True).stdout.strip()


def prepare(store, job):
    """A PR is pinned to the approved remote and exact HEAD. No fetch on panel startup."""
    dest = path(store.root, job["problem"])
    require(str(dest) == job["repo"] and not dest.parent.is_symlink() and not dest.is_symlink())
    scope = job["data"]["scope"]
    pr = scope["kind"] == "pr"
    source, ref = str(store.repo), "HEAD"
    if pr:
        require(scope["repo"].lower() in store.github, "El repositorio del PR no está configurado.")
        source = "https://github.com/" + scope["repo"] + ".git"
        ref = "refs/pull/" + str(scope["number"]) + "/head"
    if not dest.exists():
        dest.parent.mkdir(mode=0o700, exist_ok=True)
        with TemporaryDirectory(dir=dest.parent) as tmp:
            checkout = Path(tmp) / "work"
            checkout.mkdir(mode=0o700)
            git(checkout, "init", "-q")
            git(checkout, "remote", "add", "origin", source)
            git(checkout, "fetch", "--depth=1", "--no-tags", "origin", ref)
            if pr:
                require(git(checkout,"rev-parse","FETCH_HEAD") == scope["sha"].lower(),
                        "El PR cambió de revisión. Actualiza el caso antes de investigar.")
            git(checkout, "checkout", "-q", "-b", "case/" + job["problem"][:12], "FETCH_HEAD")
            checkout.rename(dest)
    require((dest / ".git").is_dir() and not (dest / ".git").is_symlink())
    require(git(dest,"remote","get-url","origin") == source, "Cambió el origen de esta copia local.")
    head = git(dest, "rev-parse", "HEAD")
    if pr:
        require(head == scope["sha"].lower(), "La copia local ya no corresponde al PR.")
    if job["action"] == "implement":
        require(not git(dest, "status", "--porcelain"), "Hay cambios locales. Revísalos antes de implementar.")
    return head


def changed(repo, base):
    return bool(git(repo, "status", "--porcelain") or git(repo, "rev-parse", "HEAD") != base)
