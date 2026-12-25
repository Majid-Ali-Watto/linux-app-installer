"""Tests for downloads, checks, updates, repairs, batches and the list of installed apps."""
import hashlib
import io
import json
import re
import shutil
import subprocess
import sys
import time
import unittest
from email.message import Message
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from appinstaller import (apps, batch, contents, detect, download, failures, history, methods,  # noqa: E402
                          updates, userinstall, verify)
from tests.test_installer import TempCase  # noqa: E402


class Reply(io.BytesIO):
    def __init__(self, data=b"", url="https://example.com/app.deb", **headers):
        super().__init__(data)
        self.url, self.headers = url, Message()
        for name, value in {"Content_Length": str(len(data)), "Content_Type": "application/octet-stream", **headers}.items():
            self.headers[name.replace("_", "-")] = value

    def geturl(self):
        return self.url


def web(pages):
    """Replaces open_url with fixed answers."""
    def answer(url, method="GET"):
        if url not in pages:
            raise download.DownloadError("Nothing was found at this address.")
        page = pages[url]
        return page if isinstance(page, Reply) else Reply(page if isinstance(page, bytes) else json.dumps(page).encode(), url)
    return mock.patch.object(download, "open_url", answer)


def release(tag, *names, digests=None):
    return {"tag_name": tag, "assets": [{"name": n, "size": 3, "digest": (digests or {}).get(n),
                                         "browser_download_url": f"https://dl/{tag}/{n}"} for n in names]}


LATEST = "https://api.github.com/repos/o/app/releases/latest"


class Verify(TempCase):
    def test_find_sum_formats(self):
        a, b = "a" * 64, "B" * 128
        self.assertEqual(verify.find_sum(f"{a}  other\n{a[:-1]}c *app.deb\n", "app.deb"), a[:-1] + "c")
        self.assertEqual(verify.find_sum(f"SHA512 (app.deb) = {b}", "app.deb"), b.lower())
        self.assertIsNone(verify.find_sum(f"{a}  other", "app.deb"))
        self.assertEqual(verify.find_sum(a, "app.deb", only_file=True), a)

    def test_crafted_names_and_lists_are_read_quickly(self):
        start = time.time()
        self.assertFalse(verify.SUMS_FILE.match("checksums" + "_a" * 40 + "!"))
        verify.find_sum("a" * 64 + "  x" + " " * 20_000 + "y", "app.deb")
        self.assertLess(time.time() - start, 1)
        for name in ("SHA256SUMS", "checksums.txt", "sha512sum-v1.2_linux.txt", "app_checksums"):
            self.assertEqual(bool(verify.SUMS_FILE.match(name)), not name.startswith("app"), name)

    def test_checksum_beside_the_file(self):
        script = self.file("tool.sh", "#!/bin/sh\n")
        self.file("SHA256SUMS", f"{verify.digest(script)}  tool.sh\n")
        pkg = detect.inspect(script)
        self.assertIn(("Checksum", "Matches SHA256SUMS"), pkg.facts)
        self.file("SHA256SUMS", f"{'0' * 64}  tool.sh\n")
        pkg = detect.inspect(script)
        self.assertIn("does not match", pkg.damaged)
        self.assertTrue(all(m.blocked for m in methods.methods_for(pkg)))

    @unittest.skipUnless(shutil.which("gpg"), "needs gpg")
    def test_signature(self):
        keys = self.dir / "keys"
        keys.mkdir(mode=0o700)
        with mock.patch.dict("os.environ", GNUPGHOME=str(keys)):
            gpg = ["gpg", "--batch", "--quiet", "--pinentry-mode", "loopback", "--passphrase", ""]
            subprocess.run([*gpg, "--quick-gen-key", "Tester <t@example.com>", "ed25519"], check=True, capture_output=True)
            script = self.file("tool.sh", "#!/bin/sh\n")
            subprocess.run([*gpg, "--armor", "--detach-sign", script], check=True, capture_output=True)
            self.assertIn("Signed by Tester", dict(detect.inspect(script).facts)["Signature"])
            script.write_text("#!/bin/sh\nevil\n")
            self.assertIn("does not match", detect.inspect(script).damaged)
            subprocess.run(["gpgconf", "--kill", "all"])


class Download(TempCase):
    def test_ranks_files_for_this_computer(self):
        names = ["App-1.0-arm64.AppImage", "App-1.0.AppImage", "app_1.0_amd64.deb", "App.exe", "App-1.0-mac.zip",
                 "app-darwin-x64.tar.gz", "app-riscv64gc-linux.tar.gz", "app-powerpc64le-linux.tar.gz", "app-1.0-linux-x64.tar.gz", "app.deb.sha256", "app-1.0.x86_64.rpm", "App.apk"]
        with mock.patch.object(download.platform, "machine", return_value="x86_64"), \
                mock.patch.object(download, "manager", return_value="apt-get"):
            self.assertEqual(download.rank(names), ["app_1.0_amd64.deb", "App-1.0.AppImage", "app-1.0-linux-x64.tar.gz",
                                                    "app-1.0.x86_64.rpm"])

    def test_github_links(self):
        with web({LATEST: release("v2", "app.AppImage"),
                  "https://api.github.com/repos/o/app/releases/tags/v1": release("v1", "app.AppImage")}):
            for link, tag in (("https://github.com/o/app", "v2"), ("github.com/o/app.git", "v2"),
                              ("https://github.com/o/app/releases/tag/v1", "v1"),
                              ("https://github.com/o/app/releases/download/v1/app.AppImage", "v1")):
                self.assertEqual(download.resolve(link)[0].source["tag"], tag, link)
            with self.assertRaisesRegex(download.DownloadError, "no such published release"):
                download.resolve("https://github.com/o/none")

    def test_download_is_checked_and_never_replaces_a_file(self):
        mine = self.file("app.deb", "mine")
        good = hashlib.sha256(b"new").hexdigest()
        with web({"https://dl/app.deb": Reply(b"new")}):
            path = download.fetch(download.Remote("https://dl/app.deb", "app.deb", sha256=good), self.dir)
        self.assertEqual((path.name, path.read_bytes(), mine.read_text()), ("app-1.deb", b"new", "mine"))
        before = set(self.dir.iterdir())
        with web({"https://dl/app.deb": Reply(b"bad")}), self.assertRaisesRegex(download.DownloadError, "deleted"):
            download.fetch(download.Remote("https://dl/app.deb", "app.deb", sha256=good), self.dir)
        with web({"https://dl/app.deb": Reply(b"new")}):
            self.assertIsNone(download.fetch(download.Remote("https://dl/app.deb"), self.dir, cancelled=lambda: True))
        self.assertEqual(set(self.dir.iterdir()), before)

    def test_unreachable_checksum_is_reported(self):
        def fetch(pages, **options):
            with web({"https://dl/a.deb": Reply(b"new"), **pages}):
                remote = download.Remote("https://dl/a.deb", "a.deb", **options)
                download.fetch(remote, self.dir)
            return remote.verified, bool(remote.warning)
        source, sums = {"repo": "o/app"}, "https://dl/SHA256SUMS"
        good = f"{hashlib.sha256(b'new').hexdigest()}  a.deb".encode()
        self.assertEqual(fetch({}, sums=[sums], source=source), ("Not checked: no checksum was found for it", True))
        self.assertEqual(fetch({sums: good}, sums=[sums], source=source), ("Matches the published checksum", False))
        self.assertFalse(fetch({}, beside={".sha256": "https://dl/a.deb.sha256"})[1])  # only a guess for a plain link

    def test_web_pages_and_plain_http_are_refused(self):
        with web({"https://a/b": Reply(b"<html>", Content_Type="text/html")}):
            with self.assertRaisesRegex(download.DownloadError, "web page"):
                download.fetch(download.Remote("https://a/b"), self.dir)
        with self.assertRaisesRegex(download.DownloadError, "https"):
            download.open_url("http://example.com/app.deb")

    def test_server_cannot_choose_the_folder(self):
        reply = Reply(b"x", Content_Disposition='attachment; filename="../../.bashrc"')
        self.assertEqual(download.file_name(reply, "https://a/b"), "bashrc")


class Updates(unittest.TestCase):
    SOURCE = {"repo": "o/app", "tag": "v1", "asset": "App-1.0-x64.AppImage", "sha256": "a" * 64}

    def test_github(self):
        name = "App-2.0-x64.AppImage"
        with web({LATEST: release("v2", "App-2.0-arm64.AppImage", name, digests={name: "sha256:" + "b" * 64})}):
            self.assertEqual(updates.newer(self.SOURCE).name, name)
        with web({LATEST: release("v1", self.SOURCE["asset"], digests={self.SOURCE["asset"]: "sha256:" + "a" * 64})}):
            self.assertIsNone(updates.newer(self.SOURCE))

    def test_fixed_address(self):
        url = "https://a/app.deb"
        for known, update in (("one", True), ("two", False)):
            with web({url: Reply(ETag="two")}):
                self.assertEqual(bool(updates.newer({"url": url, "etag": known})), update)

    def test_failures_are_counted(self):
        with web({}):
            self.assertEqual(updates.check([{"source": self.SOURCE}, {}]), ([], 1))


class Failures(unittest.TestCase):
    def test_known_errors(self):
        with mock.patch.object(failures, "manager", return_value="apt-get"), \
                mock.patch.object(failures, "output", lambda *c: "yes" if c[-1] == "libgtk-3-0" else ""):
            for log, words, step in (
                    ("E: Could not get lock /var/lib/dpkg/lock-frontend", "right now", None),
                    ("E: dpkg was interrupted, you must manually run", "interrupted", "--configure"),
                    ("write error: No space left on device", "disk is full", "clean"),
                    ("app: error while loading shared libraries: libgtk-3.so.0: cannot", "libgtk-3-0", "libgtk-3-0"),
                    ("E: Failed to fetch http://x  404  Not Found", "out of date", "update"),
                    ("package a-1.0 does not verify: no signature", "not signed", None),
                    ("a.c:1:10: fatal error: zlib.h: No such file", "zlib.h", None)):
                fix = failures.explain("some output\n" + log)
                self.assertIn(words, fix.message)
                self.assertEqual(any(step in s for s in fix.steps) if step else fix.steps, True if step else [], log)
        self.assertIsNone(failures.explain("all fine"))


class Contents(TempCase):
    @unittest.skipUnless(shutil.which("dpkg-deb"), "needs dpkg-deb")
    def test_deb_scripts_and_files(self):
        self.file("pkg/DEBIAN/postinst", "#!/bin/sh\necho configure me\n").chmod(0o755)
        scripts, files = contents.look(detect.Package(self.deb(), "deb", "demo"))
        self.assertEqual(scripts, [("postinst", "#!/bin/sh\necho configure me\n")])
        self.assertTrue(any(f.endswith("./opt/demo/demo") for f in files))


class Batches(TempCase):
    def plan(self):
        def item(kind, name, *steps):
            return detect.Package(self.dir / name, kind, name), methods.Method(name, "", list(steps))
        return batch.Batch([
            item("deb", "a b.deb", ["unused"]), item("deb", "c.deb", ["unused"]),
            item("snap", "d.snap", ["pkexec", "false", "$(touch x)"]),
            item("archive", "e.zip", ["true"], ["false"], ["true"]), item("archive", "f.zip", ["true"])])

    def test_one_root_command_with_all_debs(self):
        plan = self.plan()
        self.assertEqual([s[0] for s in plan.steps].count("pkexec"), 1)
        self.assertIn(f"'{self.dir}/a b.deb' {self.dir}/c.deb", plan.steps[0][-1])
        self.assertIn("'$(touch x)'", plan.steps[0][-1])

    def test_failures_do_not_stop_the_others(self):
        plan = self.plan()
        log = subprocess.run(["sh", "-c", plan.root_script().replace("env DEBIAN_FRONTEND", "true DEBIAN_FRONTEND")],
                             capture_output=True, text=True, cwd=self.dir).stdout
        self.assertFalse((self.dir / "x").exists())
        codes = [0]
        for step in plan.steps[1:]:
            codes.append(1 if plan.skip(log, codes) else subprocess.run(step).returncode)
        self.assertEqual(plan.failed(log, codes), {2, 3})

    def test_warnings_of_every_file_are_kept(self):
        plan = self.plan()
        plan.items[0][0].warnings.append("Built for arm.")
        plan.items[1][0].installed, plan.items[1][0].version, plan.items[1][1].action = "2.0", "1.0", "Downgrade"
        with mock.patch.object(batch, "simulate_apt", return_value=("", [], ["libx"])):
            self.assertEqual(plan.warnings(), ["a b.deb: Built for arm.",
                                               "c.deb: this replaces the installed 2.0 with the older 1.0.",
                                               "Installing these REMOVES: libx"])

    @unittest.skipUnless(shutil.which("apt-get"), "needs apt")
    def test_apt_trial_run_can_be_skipped(self):
        path = self.deb()
        with mock.patch.object(detect, "simulate_apt", return_value=("", [], [])) as trial:
            detect.inspect(path, simulate=False)
            trial.assert_not_called()
            detect.inspect(path)
            trial.assert_called_once()

    def test_scripts_are_left_out(self):
        script = detect.inspect(self.file("a.sh", "#!/bin/sh\n"))
        self.assertIsNone(batch.recommended(methods.methods_for(script)))


class Apps(TempCase):
    def test_target_of_every_removal(self):
        for source in apps.SOURCES:
            self.assertEqual(apps.target(apps.removal(source, "demo")), (source, "demo"))

    def test_rpm_owners_are_asked_for_in_one_call(self):
        paths = [self.file(f"{n}.desktop", "[Desktop Entry]\nType=Application\nName=A\nExec=a\n") for n in ("a", "bb", "ccc")]
        answers = "one\nfile x is not owned by any package\nthree\n"
        for text, single_calls in ((answers, 0), (answers + "extra\n", 3)):
            with mock.patch.object(apps, "Path", lambda p: self.dir if p == "/usr/share/applications" else Path(p)), \
                    mock.patch.object(apps.shutil, "which", lambda t: t if t == "rpm" else None), \
                    mock.patch.object(apps, "output_even_if_partial", return_value=text) as together, \
                    mock.patch.object(apps, "output", return_value="solo") as single:
                found = [a.target[1] for a in apps.packaged()]
            together.assert_called_once_with("rpm", "-qf", "--qf", "%{NAME}\n", *map(str, paths))
            self.assertEqual(sum(c.args[1] == "-qf" for c in single.call_args_list), single_calls)
            self.assertEqual(found, ["solo"] if single_calls else ["one", "three"])

    def test_leftovers_need_the_exact_name(self):
        for name in (".config/Demo-App", ".cache/demo-app", ".config/demo", ".local/share/applications", ".demoapp"):
            (self.home / name).mkdir(parents=True)
        app = apps.Installed("Demo App", ("apt", "demo-app-stable"), [])
        with mock.patch.object(apps, "HOME", self.home):
            found = {str(p.relative_to(self.home)) for p in apps.leftovers(app)}
            self.assertEqual(found, {".config/Demo-App", ".cache/demo-app", ".demoapp"})
            self.assertEqual(apps.leftovers(apps.Installed("Applications", ("apt", "applications"), [])), [])

    def test_history_keeps_the_source_and_one_entry_per_app(self):
        with mock.patch.object(history, "FILE", self.dir / "installed.json"):
            for options in ([], ["-o", "New=1"]):  # the command may change between versions
                history.add("a", methods.Method("APT", "", [], undo=["pkexec", "apt-get", *options, "remove", "-y", "a"]),
                            {"url": "https://a"})
            self.assertEqual([r["source"] for r in history.load()], [{"url": "https://a"}])


@unittest.skipIf(not shutil.which("bwrap") or methods.sandbox_problem(), "sandboxes are not allowed here")
class Sandbox(TempCase):
    def test_no_access_to_the_home_folder(self):
        secret = self.home / "secret.txt"
        secret.write_text("hidden")
        script = self.file("app/bin/peek", f"#!/bin/sh\ncat '{secret}' || echo blocked\ntouch /usr/x || echo readonly\n")
        script.chmod(0o755)
        out = self.helper("sandbox", "archive", self.tar("app.tar.gz", "app"))
        self.assertIn("blocked", out)
        self.assertIn("readonly", out)
        self.assertNotIn("hidden", out.replace(str(secret), ""))


class SandboxCommand(TempCase):
    def test_opt_is_only_shared_when_it_is_a_real_folder(self):
        (self.dir / "real/opt").mkdir(parents=True)
        (self.dir / "fake").mkdir()
        (self.dir / "fake/opt").symlink_to(self.home)
        for name, shared in (("real", True), ("fake", False)):
            self.assertEqual("/opt" in userinstall.sandbox_command(self.dir / name, "app"), shared, name)


class Desktop(unittest.TestCase):
    def test_file_managers_send_all_files_at_once(self):
        entry = Path(__file__).parent.parent / "packaging/deb/org.linuxappinstaller.App.desktop"
        self.assertIn("Exec=linux-app-installer %F\n", entry.read_text())


class AppImageInfo(TempCase):
    def test_update_information(self):
        program, info = self.program("tool"), self.file("info", b"gh-releases-zsync|o|app|latest|App-*.AppImage.zsync\0")
        if not shutil.which("objcopy"):
            self.skipTest("needs objcopy")
        subprocess.run(["objcopy", "--add-section", f".upd_info={info}", program], check=True)
        source = detect.appimage_source(program)
        self.assertEqual((source["repo"], source["glob"]), ("o/app", "App-*.AppImage"))
        self.assertTrue(re.fullmatch(r"[0-9a-f]{64}", source["sha256"]))


if __name__ == "__main__":
    unittest.main()
