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
        self.retire = root / "pear/superseded"
        self.retire.write_text("")  # The fixture has its own first-parent history.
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

    @unittest.skipUnless(shutil.which("bsdtar") and shutil.which("dpkg-deb"), "needs bsdtar and dpkg-deb")
    def test_native_payload_cutover(self):
        # Exercise the actual DEB builder and AUR extraction with tiny stand-ins
        # for the compiled clients. No SDK, GPU, installed files or network.
        # git41 added the native player beside the C# client; git44 dropped C#.
        for name in ["LICENSE", "assets/pear-music.svg", "assets/pear-music.png", "assets/fonts/OFL.txt",
                     "decoder/README.md", "native/README.md", "third_party/Kapple-Music/LICENSE",
                     "third_party/liquid-glass-core/LICENSE", "third_party/SharpCaster/LICENSE.txt"]:
            path = self.app / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("fixture\n")
        (self.app / "native/tools").mkdir()
        (self.app / "obj").mkdir()
        (self.app / "obj/project.assets.json").write_text('{"packageFolders":{}}')
        calls = self.root / "dotnet-calls"
        self.stub("dotnet", """
echo "$*" >> "$FIXTURE/dotnet-calls"
out=${!#}
mkdir -p "$out"
for f in pear-music createdump libcoreclr.so pear-music.dll; do echo fake > "$out/$f"; done
echo '{"libraries":{}}' > "$out/pear-music.deps.json"
""")
        self.stub("app/build-decoder.sh", """
for f in pear-atmos MIT-KEMAR-data.txt THIRD-PARTY-NOTICES.txt; do echo fake > "$1/$f"; done
chmod 755 "$1/pear-atmos"
""")
        beside = """
for f in pear-native pear-cider-worker pear-studio-worker; do
    install -m755 /bin/true "$1/usr/lib/pear-music/$f"
done
ln -s ../lib/pear-music/pear-native "$1/usr/bin/pear-native"
echo Exec=pear-native > "$1/usr/share/applications/pear-music-native.desktop"
echo license > "$1/usr/share/doc/pear-music/libjpeg-copyright"
"""
        alone = """
for f in pear-native pear-cider-worker pear-studio-worker; do
    install -Dm755 /bin/true "$1/usr/lib/pear-music/$f"
done
mkdir -p "$1/usr/share/applications" "$1/usr/share/icons/hicolor/scalable/apps" \\
    "$1/usr/share/icons/hicolor/256x256/apps"
echo Exec=pear-music > "$1/usr/share/applications/pear-music.desktop"
echo svg > "$1/usr/share/icons/hicolor/scalable/apps/pear-music.svg"
echo png > "$1/usr/share/icons/hicolor/256x256/apps/pear-music.png"
ln -s ../lib/pear-music/pear-native "$1/usr/bin/pear-music"
ln -s ../lib/pear-music/pear-native "$1/usr/bin/pear-native"
echo license > "$1/usr/share/doc/pear-music/libjpeg-copyright"
"""
        for revision in [40, 41, 43, 44]:
            native, avalonia = revision > 40, revision <= 43
            self.stub("app/native/tools/package.sh", beside if avalonia else alone)
            if not avalonia:
                # The native-only build must need nothing from the C# tree.
                shutil.rmtree(self.app / "third_party/SharpCaster")
                shutil.rmtree(self.app / "obj")
            calls.unlink(missing_ok=True)
            version = f"0.1+git{revision}.{self.base[:7]}"
            out = self.root / str(revision)
            subprocess.run([self.root / "pear/deb", self.app, version, out], env=self.env, check=True)
            self.assertEqual(calls.exists(), avalonia)
            deb = out / f"pear-music_{version}_amd64.deb"
            deps = subprocess.check_output(["dpkg-deb", "-f", deb, "Depends"], text=True)
            self.assertEqual("libvulkan1" in deps, native)
            self.assertEqual("libicu" in deps, avalonia)
            recipe = subprocess.check_output([self.root / "pear/recipe", self.base, version, "f" * 64],
                                             env=self.env, text=True)
            self.assertEqual("_native=" in recipe, avalonia)
            self.assertNotRegex(recipe, r"@[A-Z]+@")
            (out / "PKGBUILD").write_text(recipe)
            if not avalonia:
                for name in ("libfontconfig1", "libfribidi0", "libharfbuzz0b", "libgtk-3-0t64", "curl", "libasound2t64", "libxtst6"):
                    self.assertIn(name, deps)
                dependencies = subprocess.check_output(
                    ["bash", "-ec", 'source ./PKGBUILD; printf "%s\\n" "${depends[@]}"'],
                    cwd=out, text=True, env=self.env).splitlines()
                self.assertNotIn("firefox", dependencies)
                for name in ("alsa-lib", "gtk3", "libxtst", "gnupg", "curl", "fontconfig", "fribidi", "harfbuzz"):
                    self.assertIn(name, dependencies)
            stage = out / "pkg"
            stage.mkdir()
            subprocess.run(["bash", "-ec", 'source ./PKGBUILD; package'], cwd=out, check=True,
                           env=dict(self.env, srcdir=out, pkgdir=stage))
            self.assertTrue(os.access(stage / "usr/bin/pear-music", os.X_OK))
            self.assertEqual((stage / "usr/bin/pear-music").is_symlink(), not avalonia)
            self.assertTrue((stage / "usr/share/applications/pear-music.desktop").is_file())
            for path in ["usr/bin/pear-native", "usr/lib/pear-music/pear-cider-worker",
                         "usr/lib/pear-music/pear-studio-worker"]:
                self.assertEqual(os.access(stage / path, os.X_OK), native)
            self.assertEqual((stage / "usr/share/applications/pear-music-native.desktop").is_file(),
                             native and avalonia)
            self.assertEqual((stage / "usr/lib/pear-music/pear-music.dll").is_file(), avalonia)
            if not avalonia:
                units = stage / "usr/lib/systemd/user"
                timer = units / "timers.target.wants/pear-music-gecko-update.timer"
                self.assertIn("OnCalendar=*-*-* *:00,30:00", timer.read_text())
                self.assertIn("--scheduled-gecko", (units / "pear-music-gecko-update.service").read_text())
            licenses = stage / "usr/share/licenses/pear-music-bin"
            self.assertEqual((licenses / "libjpeg-copyright").is_file(), native)
            self.assertEqual((licenses / "sharpcaster-copyright").is_file(), avalonia)
            self.assertEqual((licenses / "third-party-notices").is_file(), avalonia)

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

    def test_desktop_url_handler(self):
        file = self.root / "pear-music.desktop"
        for command, schemes, valid in [
            ("pear-music", False, True), ("pear-music %U", True, True),
            ("pear-music", True, False), ("pear-music %U", False, False),
            ("pear-music --other %U", True, False), ("other %U", True, False),
        ]:
            with self.subTest(command=command, schemes=schemes):
                file.write_text(f"[Desktop Entry]\nExec={command}\nIcon=pear-music\n" +
                                ("MimeType=x-scheme-handler/pear;\n" if schemes else ""))
                result = subprocess.run([self.root / "pear/check-launcher", file], env=self.env)
                self.assertEqual(result.returncode == 0, valid)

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

    def test_retire_backlog_without_skipping_the_replacement_or_new_commits(self):
        start = self.commit("broken adapter")
        middle = self.commit("old unpublished package")
        self.retire.write_text(f"{start} {'1' * 40}\n")
        self.plan(fails=True)
        resume = self.commit("tested replacement")
        later = self.commit("next package")
        self.retire.write_text(f"{resume} {start}\n")
        self.plan(fails=True)
        self.retire.write_text(f"{start} {resume}\n")
        action = self.plan()
        self.assertEqual((action["sha"], action["build"], action["more"]), (resume, "true", "true"))
        self.released(self.base, resume)
        for current in (self.base, middle):
            self.aur(current)
            retry = self.plan()
            self.assertEqual((retry["sha"], retry["arch"], retry["build"]), (resume, "true", "false"))
        self.aur(resume)
        self.assertEqual(self.plan()["sha"], later)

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
