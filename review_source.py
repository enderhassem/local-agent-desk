"""Pin an open GitHub PR in a new checkout for each explicit review."""
from pathlib import Path
import subprocess

from snapshots import Invalid, identity, matches, require
from workspace import git


def target(scope):
    """Resolve the current pair, independently of the monitor's snapshot SHA."""
    from comments import gh

    require(identity(scope).startswith("pr/"))
    repo, number = scope["repo"], scope["number"]
    try:
        pr = gh(f"repos/{repo}/pulls/{number}")
        require(pr["number"] == number and pr["base"]["repo"]["full_name"].lower() == repo.lower()
                and pr["html_url"].lower() == f"https://github.com/{repo}/pull/{number}".lower(),
                "GitHub devolvió otro PR.")
        require(pr["state"] == "open", "El PR ya no está abierto.")
        pair = {key: pr[key]["sha"] for key in ("head", "base")}
        require(all(matches("[0-9a-fA-F]{40}", sha) for sha in pair.values()),
                "GitHub no confirmó la base y el HEAD del PR.")
        return {key: sha.lower() for key, sha in pair.items()}
    except Invalid:
        raise
    except (OSError, subprocess.SubprocessError, KeyError, TypeError, AttributeError, ValueError):
        raise Invalid("No se pudo consultar el PR. Comprueba el acceso de GitHub CLI.") from None


def prepare(store, job):
    scope = job["data"]["scope"]
    require(type(job["id"]) is int and job["id"] > 0)
    dest = (store.root / "reviews" / str(job["id"])).absolute()
    require(dest == Path(job["repo"]) and not dest.parent.is_symlink() and not dest.is_symlink())
    require(identity(scope).startswith("pr/") and scope["repo"].lower() in store.github,
            "El repositorio del PR no está configurado.")
    pair = target(scope)
    try:
        dest.parent.mkdir(mode=0o700, exist_ok=True)
        dest.mkdir(mode=0o700)
        git(dest, "init", "-q")
        git(dest, "remote", "add", "origin", f'https://github.com/{scope["repo"]}.git')
        for depth in (32, 256, 2048):
            git(dest, "fetch", "--no-tags", "--no-recurse-submodules", f"--depth={depth}",
                "origin", f'refs/pull/{scope["number"]}/head', pair["base"])
            require(git(dest, "rev-parse", "FETCH_HEAD") == pair["head"],
                    "El PR cambió mientras se descargaba. Vuelve a iniciar el review.")
            try:
                ancestor = git(dest, "merge-base", "--all", pair["base"], pair["head"])
                require(matches("[0-9a-f]{40}", ancestor), "El PR tiene más de un ancestro común óptimo.")
                # A shortcut via an older merge can conceal a better ancestor beyond
                # the shallow boundary. Both sides must be complete down to the fork.
                shallow = dest / ".git" / "shallow"
                if not shallow.exists() or set(shallow.read_text().splitlines()).isdisjoint(
                        git(dest, "rev-list", pair["base"], pair["head"], "--not", ancestor).splitlines()):
                    break
            except subprocess.CalledProcessError as exc:
                if exc.returncode != 1:
                    raise
        else:
            raise Invalid("No se pudo verificar el diff completo con una profundidad de 2048 commits.")
        git(dest, "checkout", "-q", "--detach", "--no-recurse-submodules", pair["head"])
        require(target(scope) == pair, "Cambió la base o el HEAD del PR. Vuelve a iniciar el review.")
        return dict(pair, merge_base=ancestor)
    except (OSError, subprocess.SubprocessError):
        raise Invalid("No se pudo preparar una copia nueva del PR. Revisa el acceso de Git.") from None
