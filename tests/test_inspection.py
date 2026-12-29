"""Exercise the permission decision without executing any agent commands."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from inspection import allows


class InspectionTest(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name).resolve() / "repo"
        (self.repo / "src").mkdir(parents=True)
        self.file = self.repo / "src/example.py"
        self.file.write_text("pattern = 1\n")

    def test_allow_project_inspection(self):
        for tool, args in (
            ("Read", dict(file_path=str(self.file))),
            ("Grep", dict(pattern="pattern", path="src")),
            ("Glob", dict(pattern="*.py", path="src")),
            ("Bash", dict(command="git diff --stat")),
            ("Bash", dict(command="git grep -n pattern -- src")),
            ("Bash", dict(command="cd src && cat example.py | head -10")),
            ("Bash", dict(command="sed -n '1,20p' src/example.py")),
            ("Bash", dict(command="rg -n pattern src")),
        ):
            with self.subTest(tool=tool, args=args):
                self.assertTrue(allows(tool, args, self.repo))

    def test_require_confirmation_for_effects_or_dynamic_commands(self):
        self.assertFalse(allows("Unknown", dict(command="git diff --stat"), self.repo))
        for command in (
            "cat src/example.py && touch marker",
            "cat src/example.py > marker",
            "cat $(echo src/example.py)",
            "sh -c 'cat src/example.py'",
            "cat src/example.py | sort -o marker",
            "cat src/example.py | uniq input output",
            "git config user.name Example",
            "git diff --output=marker",
            "sed -n '1e echo marker' src/example.py",
            "rg --pre cat pattern src",
        ):
            with self.subTest(command=command):
                self.assertFalse(allows("Bash", dict(command=command), self.repo))

    def test_require_confirmation_for_outside_or_sensitive_paths(self):
        sibling = self.repo.with_name("repo-copy")
        sibling.mkdir()
        (sibling / "example.py").touch()
        (self.repo / "link").symlink_to(sibling, target_is_directory=True)
        (self.repo / ".env").touch()
        for tool, args in (
            ("Read", dict(file_path=str(sibling / "example.py"))),
            ("Glob", dict(pattern="*.py", path="../repo-copy")),
            ("Grep", dict(pattern="pattern", path="link")),
            ("Bash", dict(command="cat link/example.py")),
            ("Bash", dict(command="cd src && cat ../../repo-copy/example.py")),
            ("Read", dict(file_path=str(self.repo / ".env"))),
            ("Bash", dict(command="cat src/example.py .env")),
        ):
            with self.subTest(tool=tool, args=args):
                self.assertFalse(allows(tool, args, self.repo))

    def test_github_reads_stay_on_the_review_repository(self):
        def check(cmd):
            return allows("Bash", {"command":cmd}, self.repo, "demo/project")
        self.assertTrue(check("gh run view --repo demo/project --job 42 --log | grep -i 'pass|fail' | head -20"))
        self.assertTrue(check("gh api repos/demo/project/pulls/42/files --jq '.[]|.filename'"))
        self.assertFalse(check("gh pr view 2 --repo demo/other"))
        self.assertFalse(check("gh api repos/demo/project/pulls/42 -f state=closed"))
        self.assertFalse(check("gh pr merge 42"))
