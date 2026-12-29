"""Real Git history, with GitHub metadata mocked and HTTPS mapped to a file."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import review_source
from snapshots import Invalid
from workspace import git


class ReviewSourceTest(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.source = root / "remote"
        self.source.mkdir()
        self.store = SimpleNamespace(root=root, github={"sample/tools"})
        self.scope = dict(kind="pr", repo="sample/tools", number=7, sha="a"*40)
        env = patch.dict("os.environ", GIT_ALLOW_PROTOCOL="file", GIT_CONFIG_NOSYSTEM="1",
                         GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_COUNT="1",
                         GIT_CONFIG_KEY_0=f"url.{self.source.as_uri()}.insteadOf",
                         GIT_CONFIG_VALUE_0="https://github.com/sample/tools.git")
        env.start()
        self.addCleanup(env.stop)
        git(self.source, "init", "-q")
        self.common = self.commit("before")
        self.base = self.commit("base change")
        git(self.source, "checkout", "-q", "--detach", self.common)
        self.head = self.commit("first version")
        git(self.source, "update-ref", "refs/pull/7/head", self.head)
        self.pr = dict(number=7, html_url="https://github.com/sample/tools/pull/7", state="open",
                       base=dict(sha=self.base, repo=dict(full_name="Sample/Tools")), head=dict(sha=self.head))
        github = patch("comments.gh", return_value=self.pr)
        github.start()
        self.addCleanup(github.stop)

    def commit(self, value):
        (self.source / "example").write_text(value)
        git(self.source, "add", "example")
        git(self.source, "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
            "commit", "-qm", value)
        return git(self.source, "rev-parse", "HEAD")

    def job(self, attempt):
        return dict(id=attempt, repo=str(self.store.root/"reviews"/str(attempt)), data=dict(scope=self.scope))

    def test_repeat_uses_live_head_and_merge_base_without_touching_previous_checkout(self):
        first, second = self.job(1), self.job(2)
        self.assertEqual(review_source.prepare(self.store, first),
                         dict(base=self.base, head=self.head, merge_base=self.common))
        old = Path(first["repo"]) / "example"
        old.write_text("preserve me")
        updated = self.commit("second version")
        git(self.source, "update-ref", "refs/pull/7/head", updated)
        self.pr["head"]["sha"] = updated
        self.assertEqual(review_source.prepare(self.store, second),
                         dict(base=self.base, head=updated, merge_base=self.common))
        self.assertEqual(git(second["repo"], "rev-parse", "HEAD"), updated)
        self.assertEqual(git(second["repo"], "show", self.base + ":example"), "base change")
        self.assertEqual((Path(second["repo"]) / "example").read_text(), "second version")
        self.assertEqual(old.read_text(), "preserve me")

    def test_ref_move_or_closed_pr_cannot_start_a_review(self):
        self.pr["head"]["sha"] = self.common
        with self.assertRaises(Invalid):
            review_source.prepare(self.store, self.job(1))
        self.pr.update(state="closed", head=dict(sha=self.head))
        with self.assertRaises(Invalid):
            review_source.prepare(self.store, self.job(2))

    def test_shallow_merge_shortcut_does_not_include_unrelated_base_changes(self):
        # The long path already contains the base. A shallower clone sees only
        # the older common commit via the merge's second parent.
        def node(*parents):
            args = [arg for sha in parents for arg in ("-p", sha)]
            return git(self.source, "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                       "commit-tree", "HEAD^{tree}", *args, "-m", "History")

        tip = self.base
        for _ in range(40):
            tip = node(tip)
        merged = node(tip, self.common)
        git(self.source, "update-ref", "refs/pull/7/head", merged)
        self.pr["head"]["sha"] = merged
        self.assertEqual(review_source.prepare(self.store, self.job(1))["merge_base"], self.base)

    def test_changed_base_after_checkout_blocks_outdated_review(self):
        changed = dict(self.pr, base=dict(self.pr["base"], sha=self.common))
        with patch("comments.gh", side_effect=[self.pr, changed]), self.assertRaises(Invalid):
            review_source.prepare(self.store, self.job(1))
