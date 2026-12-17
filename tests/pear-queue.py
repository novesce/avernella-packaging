#!/usr/bin/env python3
"""Exercise the real planner with a local source repository and fake release and AUR APIs."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "https://github.com/novesce/pear-music.git"


class PearQueue(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = self.root = Path(tmp.name)
        self.app = root / "app"
        self.app.mkdir()
        self.recipe = root / "recipe"
        self.recipe.mkdir()
        self.env = dict(PATH=f"{root}:{os.environ['PATH']}", HOME=root, FIXTURE=root,
                        GH_TOKEN="fixture", GIT_ALLOW_PROTOCOL="file", GIT_CONFIG_NOSYSTEM="1",
                        GIT_CONFIG_COUNT="2", GIT_CONFIG_KEY_0=f"url.{self.app.as_uri()}.insteadOf",
                        GIT_CONFIG_KEY_1=f"url.{self.recipe.as_uri()}.insteadOf",
                        GIT_CONFIG_VALUE_1="https://aur.archlinux.org/pear-music-bin.git",
                        GIT_CONFIG_VALUE_0=ORIGIN)
        shutil.copytree(ROOT / "pear", root / "pear")
        self.git("init", "-q", "-b", "main")
        self.git("-C", self.recipe, "init", "-q", "-b", "master")
        desktop = self.app / "desktop"
        desktop.mkdir()
        (desktop / "girlie-music.desktop").write_text("Name=Girlie Music\n")
        self.git("add", "desktop")
        self.previous = self.commit("old package")
        self.git("mv", "desktop/girlie-music.desktop", "desktop/pear-music.desktop")
        self.base = self.commit("first Pear release")
        # Run the same jq filter used by gh, with local synthetic responses.
        self.stub("gh", 'exec jq -r "${!#}" "$FIXTURE/releases"')
        self.stub("curl", """
if [[ ${!#} == https://aur.archlinux.org/rpc/v5/info ]]; then
    cat "$FIXTURE/aur"
    exit
fi
url=${!#}
while [[ $1 != -o ]]; do shift; done
if jq -e --arg tag "${url##*/}" '.[] | select(.tag_name == $tag)' "$FIXTURE/releases" > "$2"; then
    echo 200
else
    echo 404
fi
""")
        self.aur(self.base)
        self.released(self.base)

    def git(self, *args):
        return subprocess.check_output(["git", "-C", self.app, "-c", "user.name=Fixture",
                                        "-c", "user.email=test@example.org", *args],
                                       text=True, env=self.env).strip()

    def commit(self, name):
        self.git("commit", "-q", "--allow-empty", "-m", name)
        return self.git("rev-parse", "HEAD")

    def stub(self, name, text):
        script = self.root / name
        script.write_text("#!/usr/bin/env bash\nset -eu\n" + text + "\n")
        script.chmod(0o755)

    def version(self, sha):
        return f"0.1+git{self.git('rev-list', '--count', sha)}.{sha[:7]}"

    def aur(self, sha, owner="novesce", cached=None):
        (self.recipe / ".SRCINFO").write_text(
            f"pkgbase = pear-music-bin\n\tpkgver = {self.version(sha)}\n\tpkgrel = 1\n")
        self.git("-C", self.recipe, "add", ".SRCINFO")
        self.git("-C", self.recipe, "commit", "-q", "--allow-empty", "-m", "publish")
        row = dict(Name="pear-music-bin", Maintainer=owner, Version=self.version(cached or sha) + "-1")
        (self.root / "aur").write_text(json.dumps(dict(type="multiinfo", resultcount=1, results=[row])))

    def released(self, *commits, incomplete=False):
        rows = []
        for sha in commits:
            files = ["pear-music-source.tar.gz", f"pear-music_{self.version(sha)}_amd64.deb"]
            if not incomplete:
                files.append("SHA256SUMS")
            rows.append(dict(tag_name=f"pear-music-{sha}", draft=False,
                             assets=[dict(name=f, size=10, state="uploaded") for f in files]))
        (self.root / "releases").write_text(json.dumps(rows))

    def plan(self, fails=False):
        run = subprocess.run([self.root / "pear/plan"], capture_output=True, env=self.env, text=True)
        if fails:
            self.assertNotEqual(run.returncode, 0)
            self.assertNotIn("build=true", run.stdout)
            return
        self.assertEqual(run.returncode, 0, run.stderr)
        return dict(line.split("=", 1) for line in run.stdout.splitlines())

    def test_empty_rpc_after_first_push(self):
        (self.root / "aur").write_text(json.dumps(dict(type="multiinfo", resultcount=0, results=[])))
        next_sha = self.commit("new accent")
        self.assertEqual(self.plan()["sha"], next_sha)
        check = subprocess.run([self.root / "pear/aur-needed", self.version(next_sha), "1"],
                               env=self.env, capture_output=True, text=True)
        self.assertNotEqual(check.returncode, 0)
        self.assertNotIn("arch=true", check.stdout)
        self.recipe.rename(self.root / "offline")
        self.plan(fails=True)

    def test_first_publication(self):
        self.git("-C", self.recipe, "update-ref", "-d", "refs/heads/master")
        (self.root / "aur").write_text(json.dumps(dict(type="multiinfo", resultcount=0, results=[])))
        self.released()
        self.commit("second Pear release")
        initial = self.plan()
        self.assertEqual(initial["sha"], self.base)
        self.assertEqual(initial["build"], "true")
        self.assertEqual(initial["tag"], f"pear-music-{self.base}")
        self.assertEqual(initial["deb"], f"pear-music_{self.version(self.base)}_amd64.deb")
        self.released(self.base)
        retry = self.plan()
        self.assertEqual((retry["sha"], retry["build"], retry["arch"]), (self.base, "false", "true"))
        self.aur(self.previous)
        self.plan(fails=True)

    def test_order_retries_and_merge(self):
        first = self.commit("one")
        self.git("switch", "-qc", "feature")
        self.commit("branch-only")
        self.git("switch", "-q", "main")
        second = self.commit("two")
        self.git("merge", "-q", "--no-ff", "feature", "-m", "merge")
        merge = self.git("rev-parse", "HEAD")
        self.assertEqual(self.plan()["sha"], first)
        self.assertEqual(self.plan()["more"], "true")  # retry after cancellation
        self.released(self.base, first)
        retry = self.plan()
        self.assertEqual((retry["sha"], retry["build"], retry["arch"]), (first, "false", "true"))
        self.aur(first)
        self.assertEqual(self.plan()["sha"], second)
        self.released(self.base, first, second)
        self.aur(second)
        tip = self.plan()
        self.assertEqual((tip["sha"], tip["build"]), (merge, "true"))
        self.assertNotIn("more", tip)
        self.assertEqual(tip["version"], f"0.1+git6.{merge[:7]}")

    def test_withhold_only_the_broken_arch_revision(self):
        bad = self.commit("crash on close")
        rule = self.root / "pear/aur-skip"
        rule.write_text(f"{bad} {'1' * 40}\n")
        self.released(self.base, bad)
        self.plan(fails=True)  # Replacement absent.
        fixed = self.commit("await the renderer")
        rule.write_text(f"{bad} {fixed}\n")
        self.released(self.base)
        self.plan(fails=True)  # Missing release still needs review.
        self.released(self.base, bad)
        later = self.commit("ordinary update")
        action = self.plan()
        self.assertEqual((action["sha"], action["build"]), (fixed, "true"))
        self.released(self.base, bad, fixed)
        action = self.plan()
        self.assertEqual((action["sha"], action["arch"]), (fixed, "true"))
        self.aur(fixed)
        self.assertEqual(self.plan()["sha"], later)

    def test_missing_deb_and_recipe_only(self):
        first = self.commit("one")
        latest = self.commit("two")
        self.aur(latest)
        self.released(self.base, latest)
        self.assertEqual(self.plan()["sha"], first)
        self.released(self.base, first, latest)
        self.assertNotIn("arch", self.plan())
        recipe = self.root / "pear/PKGBUILD.in"
        recipe.write_text(recipe.read_text().replace("pkgrel=1", "pkgrel=2"))
        action = self.plan()
        self.assertEqual((action["sha"], action["arch"], action["build"]), (latest, "true", "false"))
        result = subprocess.check_output([self.root / "pear/aur-needed", self.version(first), "2"],
                                         env=self.env, text=True, stderr=subprocess.DEVNULL)
        self.assertEqual(result, "")

    def test_delayed_rpc_does_not_republish(self):
        first = self.commit("one")
        second = self.commit("two")
        self.released(self.base, first)
        self.aur(first, cached=self.base)
        self.assertEqual(self.plan()["sha"], second)
        self.released(self.base, first, second)
        self.aur(second, cached=first)
        self.assertNotIn("arch", self.plan())
        self.recipe.rename(self.root / "offline")
        self.plan(fails=True)

    def test_fail_closed(self):
        self.released(self.base, incomplete=True)
        self.plan(fails=True)
        self.released(self.base)
        self.aur(self.base, owner="someone-else")
        self.plan(fails=True)
        self.aur(self.base)
        self.stub("gh", "exit 1")
        self.plan(fails=True)


if __name__ == "__main__":
    unittest.main()
