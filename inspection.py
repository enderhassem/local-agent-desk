"""Recognize a small language of inspections. Never run or rewrite the command."""
from pathlib import Path
import re

# Consume every character. Quotes can enclose search patterns but not substitutions.
TOKEN = re.compile(r'''([ \t]+)|(&&|[;|])|([a-zA-Z0-9_.,:/@%+=-]+)|'([^'\r\n]*)'|"([^"$!\\\x60\r\n]*)"''')
SENSITIVE = re.compile(r"\.env(?:\..*)?|\.git|\.ssh|\.aws|\.gnupg|\.netrc|\.npmrc|\.pypirc|"
                       r"id_(?:rsa|ed25519)|.*\.(?:pem|p12|key)|(?:secrets?|credentials?|auth)\.json", re.I)


def local(root, cwd, value):
    if not isinstance(value, str) or not value or value.startswith(("~", "-")):
        return False
    path = cwd / value
    if ".." in path.parts or not path.is_relative_to(root):
        return False
    path = path.resolve(strict=True)
    return (path.is_relative_to(root) and (path.is_dir() or path.is_file())
            and not any(SENSITIVE.fullmatch(part) for part in path.relative_to(root).parts))


def search(args, root, cwd):
    while args and re.fullmatch(r"-[inEHhFlwvcIo]+|--(?:line-number|ignore-case|fixed-strings|no-heading)", args[0]):
        args = args[1:]
    if not args or args[0].startswith("-"):
        return False
    paths = args[2:] if args[1:2] == ["--"] else args[1:]
    return all(local(root, cwd, p) for p in paths)


def git_read(args, root, cwd):
    if args[:1] == ["--no-pager"]:
        args = args[1:]
    if not args:
        return False
    name, args = args[0], args[1:]
    if name == "grep":
        return search(args, root, cwd)
    if name == "rev-parse":
        return args in (["--show-toplevel"], ["HEAD"])
    if name not in ("diff", "log", "show", "status", "ls-files", "ls-tree", "rev-list", "merge-base"):
        return False
    for value in args:
        if value.startswith("-"):
            if not re.fullmatch(r"--|-(?:[rsp]|U\d+|n\d+|\d+)|--(?:stat|short|porcelain|name-only|name-status|"
                                r"oneline|no-color|no-ext-diff|no-textconv|no-patch|check|cached|staged|numstat)", value):
                return False
        elif not (re.fullmatch(r"(?:HEAD|[a-fA-F0-9]+)(?:\.{2,3}(?:HEAD|[a-fA-F0-9]+))?", value)
                  or local(root, cwd, value)):
            return False
    return True


FLAGS = {"ls":r"-[alh1]+", "wc":r"-[clw]+", "nl":r"-ba", "cat":r"-[nb]+", "sort":r"-[rnu]+"}


def github_read(args, github):
    """Only built-in GitHub CLI reads of the configured PR repository."""
    if not github or len(args) < 2:
        return False
    if args[0] == "api":
        prefix = "repos/" + github.lower() + "/"
        endpoint = args[1].lower()
        if not endpoint.startswith(prefix) or not re.fullmatch(
                r"pulls/\d+(?:/files|/comments|/reviews)?|issues/\d+/comments|"
                r"compare/[a-f0-9]{40}\.{3}[a-f0-9]{40}|commits/[a-f0-9]{40}", endpoint[len(prefix):]):
            return False
        args = args[2:]
        return not args or (len(args) == 2 and args[0] == "--jq" and projection(args[1]))
    if args[:2] not in (["pr","view"], ["pr","diff"], ["pr","checks"], ["run","view"], ["run","list"]):
        return False
    args = args[2:]
    while args:
        arg, args = args[0], args[1:]
        if arg.isdigit() or arg in ("--comments","--log","--log-failed","--name-only","--patch"):
            continue
        if not args:
            return False
        value, args = args[0], args[1:]
        if arg in ("--repo","-R"):
            if value.lower() != github.lower():
                return False
        elif arg in ("--job","--limit"):
            if not value.isdigit():
                return False
        elif arg in ("--branch","--json"):
            if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9,_./-]*", value):
                return False
        elif arg != "--jq" or not projection(value):
            return False
    return True


def projection(value):
    return bool(re.fullmatch(r"[a-zA-Z0-9_.:\[\]{},| \-]+", value) and
                not re.search(r"\b(env|input|inputs|import|include|module)\b", value))


def command(words, root, cwd, github):
    name, args = words[0], words[1:]
    if name == "gh":
        return github_read(args, github)
    if name == "git":
        return git_read(args, root, cwd)
    if name in ("grep", "rg"):
        return search(args, root, cwd)
    if name == "echo":
        return all(re.fullmatch(r"[a-zA-Z0-9_ =.:-]*", v) for v in args)
    if name == "uniq":
        return args in ([], ["-c"])
    if name == "pwd":
        return not args
    if name == "sed":
        if len(args) < 2 or args[0] != "-n" or not re.fullmatch(r"\d+(?:,\d+)?p", args[1]):
            return False
        args = args[2:]
    elif name in ("head", "tail"):
        if args[:1] == ["-n"] and len(args) >= 2 and args[1].isdigit():
            args = args[2:]
        elif args and re.fullmatch(r"-\d+", args[0]):
            args = args[1:]
    elif name == "cut":
        if not args or not re.fullmatch(r"-c\d+-\d+", args[0]):
            return False
        args = args[1:]
    elif name in FLAGS:
        if args and re.fullmatch(FLAGS[name], args[0]):
            args = args[1:]
    else:
        return False
    return all(local(root, cwd, p) for p in args)


def shell(text, root, github):
    if not isinstance(text, str) or len(text) > 8192:
        return False
    pos, words, cwd, piped = 0, [], root, False
    while pos < len(text):
        match = TOKEN.match(text, pos)
        if not match:
            return False
        pos = match.end()
        if match[1]:
            continue
        if not match[2]:
            if pos < len(text) and text[pos] not in " \t|;&":
                return False
            words.append(match[match.lastindex])
            continue
        if not words:
            return False
        if words[0] == "cd":
            if piped or match[2] != "&&" or len(words) != 2 or not local(root, cwd, words[1]):
                return False
            cwd = (cwd / words[1]).resolve()
            if not cwd.is_dir():
                return False
        elif not command(words, root, cwd, github):
            return False
        piped = match[2] == "|"
        words = []
    return bool(words and command(words, root, cwd, github))


def allows(tool, arguments, repo, github=None):
    """A non-match means ask, never an implicit grant to a broader tool."""
    try:
        root = Path(repo).resolve(strict=True)
        if tool == "Bash":
            return (arguments.keys() <= {"command","description","timeout","run_in_background"}
                    and not arguments.get("run_in_background") and shell(arguments.get("command"), root, github))
        if tool == "Read":
            return (arguments.keys() <= {"file_path","limit","offset","pages"}
                    and local(root, root, arguments.get("file_path")))
        if tool in ("Glob","Grep"):
            pattern = arguments.get("pattern")
            if not isinstance(pattern, str) or not local(root, root, arguments.get("path",".")):
                return False
            if tool == "Grep":
                return arguments.keys() <= {"pattern","path","glob","type","output_mode","-i","-n","-A","-B","-C",
                                            "context","multiline","head_limit","offset"}
            return (arguments.keys() <= {"pattern","path"} and not pattern.startswith(("/", "~")) and ".." not in pattern and "\\" not in pattern
                    and not any(SENSITIVE.fullmatch(p) for p in Path(pattern).parts))
        return False
    except (OSError, ValueError, RuntimeError):
        return False
