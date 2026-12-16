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
ORIGIN = "https://github.com/novesce/girlie-music.git"
BASE = "9ea89656a37562d2c731d29de6c007af50bed020"


class GirlieQueue(unittest.TestCase):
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
                        GIT_CONFIG_VALUE_1="https://aur.archlinux.org/girlie-music-bin.git",
                        GIT_CONFIG_VALUE_0=ORIGIN)
        shutil.copytree(ROOT / "girlie", root / "girlie")
        self.git("init", "-q", "-b", "main")
        self.git("-C", self.recipe, "init", "-q", "-b", "master")
        self.base = self.commit("baseline")
        pending = root / "girlie/pending"
        pending.write_text(pending.read_text().replace(BASE, self.base))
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
            f"pkgbase = girlie-music-bin\n\tpkgver = {self.version(sha)}\n\tpkgrel = 1\n")
        self.git("-C", self.recipe, "add", ".SRCINFO")
        self.git("-C", self.recipe, "commit", "-q", "--allow-empty", "-m", "publish")
        row = dict(Name="girlie-music-bin", Maintainer=owner, Version=self.version(cached or sha) + "-1")
        (self.root / "aur").write_text(json.dumps(dict(type="multiinfo", resultcount=1, results=[row])))

    def released(self, *commits, incomplete=False):
        rows = []
        for sha in commits:
            files = ["girlie-music-source.tar.gz", f"girlie-music_{self.version(sha)}_amd64.deb"]
            if not incomplete:
                files.append("SHA256SUMS")
            rows.append(dict(tag_name=f"girlie-music-{sha}", draft=False,
                             assets=[dict(name=f, size=10, state="uploaded") for f in files]))
        (self.root / "releases").write_text(json.dumps(rows))

    def plan(self, fails=False):
        run = subprocess.run([self.root / "girlie/plan"], capture_output=True, env=self.env, text=True)
        if fails:
            self.assertNotEqual(run.returncode, 0)
            self.assertNotIn("build=true", run.stdout)
            return
        self.assertEqual(run.returncode, 0, run.stderr)
        return dict(line.split("=", 1) for line in run.stdout.splitlines())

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
        self.released(first)
        retry = self.plan()
        self.assertEqual((retry["sha"], retry["build"], retry["arch"]), (first, "false", "true"))
        self.aur(first)
        self.assertEqual(self.plan()["sha"], second)
        self.released(first, second)
        self.aur(second)
        tip = self.plan()
        self.assertEqual((tip["sha"], tip["build"]), (merge, "true"))
        self.assertNotIn("more", tip)
        self.assertEqual(tip["version"], f"0.1+git5.{merge[:7]}")

    def test_missing_deb_and_recipe_only(self):
        first = self.commit("one")
        latest = self.commit("two")
        self.aur(latest)
        self.released(latest)
        self.assertEqual(self.plan()["sha"], first)
        self.released(first, latest)
        self.assertNotIn("arch", self.plan())
        recipe = self.root / "girlie/PKGBUILD.in"
        recipe.write_text(recipe.read_text().replace("pkgrel=1", "pkgrel=2"))
        action = self.plan()
        self.assertEqual((action["sha"], action["arch"], action["build"]), (latest, "true", "false"))
        result = subprocess.check_output([self.root / "girlie/aur-needed", self.version(first), "2"],
                                         env=self.env, text=True, stderr=subprocess.DEVNULL)
        self.assertEqual(result, "")

    def test_delayed_rpc_does_not_republish(self):
        first = self.commit("one")
        second = self.commit("two")
        self.released(first)
        self.aur(first, cached=self.base)
        self.assertEqual(self.plan()["sha"], second)
        self.released(first, second)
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
