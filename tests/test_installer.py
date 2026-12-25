import os
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from appinstaller import detect, history, methods, stores, userinstall  # noqa: E402

DESKTOP = "[Desktop Entry]\nType=Application\nName=Demo App\nExec=/opt/demo/demo --flag %U\nTryExec=demo\nIcon=demo\n"
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 50


class TempCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name).resolve()
        self.home = self.dir / "my home"  # a space, so quoting is tested too
        self.home.mkdir()

    def file(self, name, data):
        path = self.dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes) else data.encode())
        return path

    def program(self, name):
        path = self.dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(shutil.which("true"), path)
        return path

    def helper(self, *args, code=0):
        done = subprocess.run([*methods.HELPER, *map(str, args)], env={**os.environ, "HOME": str(self.home)},
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, code, done.stdout + done.stderr)
        return done.stdout

    def tar(self, name, folder):
        with tarfile.open(self.dir / name, "w:gz") as tar:
            tar.add(self.dir / folder, arcname=folder)
        return self.dir / name

    def deb(self, arch="all", version="1.0"):
        self.file("pkg/DEBIAN/control", f"Package: demo-lai-test\nVersion: {version}\nArchitecture: {arch}\n"
                  "Maintainer: Test <t@example.com>\nDescription: Demo\n")
        self.program("pkg/opt/demo/demo")
        self.file("pkg/usr/share/applications/demo.desktop", DESKTOP)
        self.file("pkg/usr/share/icons/hicolor/64x64/apps/demo.png", PNG)
        path = self.dir / "demo_1.0_all.deb"
        subprocess.run(["dpkg-deb", "--root-owner-group", "--build", self.dir / "pkg", path], check=True,
                       stdout=subprocess.DEVNULL)
        return path


class Names(unittest.TestCase):
    def test_slug_drops_version_and_platform(self):
        for name, slug in {"Obsidian-1.5.3-x86_64.AppImage": "obsidian", "nvim-linux-x86_64.tar.gz": "nvim",
                           "firefox-121.0.tar.xz": "firefox", "Foo Armor (2).zip": "foo-armor-2",
                           "app-1.0.pkg.tar.zst": "app", "code-stable-x64-17.tar.gz": "code-stable"}.items():
            self.assertEqual(userinstall.slugify(name), slug)


class Detect(TempCase):
    def test_content_decides_over_extension(self):
        script = self.file("tool.txt", "#!/bin/sh\necho hi\n")
        self.assertEqual(detect.inspect(script).kind, "script")

    def test_archives(self):
        self.program("app-1.0/app")
        self.assertEqual(detect.inspect(self.tar("app-1.0.tar.gz", "app-1.0")).kind, "archive")
        self.file("src-1.0/CMakeLists.txt", "")
        pkg = detect.inspect(self.tar("src-1.0.tar.gz", "src-1.0"))
        self.assertEqual((pkg.kind, pkg.build), ("source", "cmake"))
        with tarfile.open(self.dir / "image.tar", "w") as tar:
            tar.add(self.file("manifest.json", "[]"), arcname="manifest.json")
        self.assertEqual(detect.inspect(self.dir / "image.tar").kind, "docker")

    def test_other_kinds(self):
        self.assertEqual(detect.inspect(self.file("a.flatpakref", "[Flatpak Ref]\nName=org.demo.App\n")).name, "org.demo.App")
        self.assertEqual(detect.inspect(self.file("a.iso", b"\0" * 32769 + b"CD001")).kind, "diskimage")
        self.assertEqual(detect.inspect(self.program("a.run")).kind, "binary")

    def test_unsupported_files_explain_themselves(self):
        for name, data, words in (("a.exe", b"MZ", "Windows"), ("a.xyz", b"??", "not a Linux package"),
                                  ("a.tar.gz", b"\x1f\x8b broken", "damaged")):
            with self.assertRaisesRegex(detect.Unsupported, words):
                detect.inspect(self.file(name, data))
        with self.assertRaisesRegex(detect.Unsupported, "No file"):
            detect.inspect(self.dir / "missing.deb")

    @unittest.skipUnless(shutil.which("apt-get"), "needs apt")
    def test_deb_details_and_wrong_architecture(self):
        pkg = detect.inspect(self.deb())
        self.assertEqual((pkg.name, pkg.version, pkg.installed, pkg.warnings), ("demo-lai-test", "1.0", "", []))
        self.assertIn("cannot be installed", detect.inspect(self.deb(arch="riscv64")).warnings[0])


class Methods(TempCase):
    def choices(self, kind, tools, name="x.bin", **extra):
        pkg = detect.Package(self.dir / name, kind, "demo", **extra)
        with mock.patch.object(methods.shutil, "which", lambda t: t if t in tools else None), \
                mock.patch.object(detect, "output", return_value="found"):
            return methods.methods_for(pkg)

    def test_every_kind_offers_one_recommended_method(self):
        tools = {"apt-get", "dpkg", "dpkg-deb", "snap", "gnome-disks", "make"}
        for kind in detect.KINDS:
            if kind == "pacman":
                continue
            found = self.choices(kind, tools, build="make" if kind == "source" else "")
            self.assertEqual([m.recommended for m in found].count(True), 1, kind)
            self.assertTrue(found[0].recommended and found[0].preview, kind)

    def test_missing_tool_is_installed_first_or_blocks(self):
        found = self.choices("flatpak", {"apt-get"})
        self.assertEqual(found[0].steps[0][-1], "flatpak")
        self.assertTrue(all(m.blocked for m in self.choices("flatpak", set())))

    def test_older_deb_is_a_downgrade(self):
        apt = self.choices("deb", {"apt-get", "dpkg", "dpkg-deb"}, order="older")[0]
        self.assertEqual(apt.action, "Downgrade")
        self.assertIn("--allow-downgrades", apt.steps[0])

    def test_appimage_without_fuse_prefers_unpacking(self):
        self.assertIn("Unpack", self.choices("appimage", {"apt-get"}, needs_fuse2=True)[0].title)

    def test_classic_snap(self):
        self.assertIn("--classic", self.choices("snap", {"snap"}, classic=True)[0].steps[0])


class UserInstall(TempCase):
    def assert_removed(self, slug):
        self.helper("remove", slug)
        left = [p for p in (self.home / ".local").rglob("*") if not p.is_dir() and p.name != "mimeinfo.cache"]
        self.assertEqual(left, [])

    def test_archive_command_line_tool(self):
        self.program("tool-1.0/bin/tool")
        self.helper("install", "archive", self.tar("tool-1.0.tar.gz", "tool-1.0"), "tool")
        subprocess.run([self.home / ".local/bin/tool"], check=True)
        self.assertFalse((self.home / ".local/share/applications/lai-tool.desktop").exists())
        self.assert_removed("tool")

    def test_zip_app_with_icon_gets_a_menu_entry(self):
        with zipfile.ZipFile(self.dir / "viewer.zip", "w") as z:  # no execute permission stored
            z.write(self.program("viewer"), "viewer/viewer")
            z.write(self.file("icon.png", PNG), "viewer/icon.png")
        (self.dir / "viewer.zip").touch()
        self.helper("install", "archive", self.dir / "viewer.zip", "viewer")
        subprocess.run([self.home / ".local/bin/viewer"], check=True)
        entry = self.home / ".local/share/applications/lai-viewer.desktop"
        self.assertIn("Name=Viewer", entry.read_text())
        self.assert_removed("viewer")

    @unittest.skipUnless(shutil.which("dpkg-deb"), "needs dpkg-deb")
    def test_deb_without_root(self):
        self.helper("install", "deb", self.deb(), "demo")
        entry = (self.home / ".local/share/applications/lai-demo.desktop").read_text()
        self.assertIn(f'Exec="{self.home}/.local/opt/demo/opt/demo/demo" --flag %U', entry)
        self.assertIn(f"Icon={self.home}/.local/opt/demo/app-icon.png", entry)
        self.assertNotIn("TryExec", entry)
        self.assert_removed("demo")

    @unittest.skipUnless(shutil.which("make"), "needs make")
    def test_build_from_source(self):
        self.file("hello-1.0/Makefile", "all:\n\tprintf '#!/bin/sh\\necho built\\n' > hello\n"
                  "install:\n\tinstall -Dm755 hello '$(PREFIX)/bin/hello'\n")
        self.helper("build", self.tar("hello-1.0.tar.gz", "hello-1.0"), "hello")
        self.assertEqual(subprocess.check_output([self.home / ".local/bin/hello"], text=True), "built\n")
        self.assert_removed("hello")

    def test_other_peoples_files_are_left_alone(self):
        mine = self.home / ".local/opt/tool/notes.txt"
        mine.parent.mkdir(parents=True)
        mine.write_text("keep")
        program = self.program("tool")
        self.assertIn("left alone", self.helper("install", "binary", program, "tool", code=1))
        self.helper("remove", "tool", code=1)
        self.assertEqual(mine.read_text(), "keep")
        command = self.home / ".local/bin/other"
        command.parent.mkdir()
        command.write_text("mine")
        self.helper("install", "binary", program, "other")
        self.assertEqual(command.read_text(), "mine")

    def test_archive_without_a_program_installs_nothing(self):
        self.file("docs/readme.txt", "hi")
        self.assertIn("No program", self.helper("install", "archive", self.tar("docs.tar.gz", "docs"), "docs", code=1))
        self.assertFalse((self.home / ".local/opt/docs").exists())


    def test_links_in_an_archive_cannot_reach_other_files(self):
        mine = self.file("my home/.bashrc", "mine")
        self.program("tool/tool")
        self.file("tool/icon.svg", "<svg/>")
        for name in ("app-icon.svg", userinstall.MARKER):
            (self.dir / "tool" / name).symlink_to(mine)
        before = mine.stat().st_mtime_ns
        self.helper("install", "archive", self.tar("tool.tar.gz", "tool"), "tool")
        self.assertEqual((mine.read_text(), mine.stat().st_mtime_ns), ("mine", before))
        self.assertEqual((self.home / ".local/opt/tool/app-icon.svg").read_text(), "<svg/>")

    def test_icon_that_links_to_a_private_file_is_not_copied(self):
        secret = self.file("my home/secret", "hidden")
        self.program("tool/tool")
        (self.dir / "tool/icon.png").symlink_to(secret)
        self.helper("install", "archive", self.tar("tool.tar.gz", "tool"), "tool")
        self.assertFalse((self.home / ".local/opt/tool/app-icon.png").exists())

    def test_extra_programs_do_not_hide_system_commands(self):
        for name in ("kit", "ls", "kit-helper"):
            self.program(f"kit-1.0/bin/{name}")
        out = self.helper("install", "archive", self.tar("kit-1.0.tar.gz", "kit-1.0"), "kit")
        self.assertEqual({p.name for p in (self.home / ".local/bin").iterdir()}, {"kit", "kit-helper"})
        self.assertRegex(out, "No terminal command ls was added, because it would hide /.*/ls")

    def test_app_named_like_a_system_command_says_so(self):
        out = self.helper("install", "binary", self.program("ls"), "ls")
        self.assertTrue((self.home / ".local/bin/ls").is_symlink())
        self.assertIn("instead of", out)

    @unittest.skipUnless(shutil.which("make"), "needs make")
    def test_cancel_leaves_no_unpacked_copy(self):
        self.file("slow-1.0/Makefile", "all:\n\ttouch started\n\tsleep 30\n")
        command = [*methods.HELPER, "build", str(self.tar("slow-1.0.tar.gz", "slow-1.0")), "slow"]
        process = subprocess.Popen(command, env={**os.environ, "HOME": str(self.home)}, start_new_session=True,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        cache = self.home / ".cache/linux-app-installer"
        end = time.time() + 15
        while not list(cache.glob("tmp*/src/*/started")) and time.time() < end:
            time.sleep(0.05)
        self.assertTrue(list(cache.iterdir()))
        os.killpg(process.pid, signal.SIGTERM)
        process.wait(10)
        self.assertEqual(list(cache.iterdir()), [])

    def test_old_unpacked_copies_are_cleared(self):
        old, new = self.dir / "tmpold", self.dir / "tmpnew"
        for folder in (old, new):
            (folder / "app").mkdir(parents=True)
        os.utime(old, (0, 0))
        with mock.patch.object(userinstall, "CACHE", self.dir):
            userinstall.clear_old_cache()
        self.assertEqual((old.exists(), new.exists()), (False, True))


class Stores(unittest.TestCase):
    def test_a_store_that_fails_is_named(self):
        def answer(*command, **_options):
            if command[0] == "snap":
                raise subprocess.CalledProcessError(1, command)
            return "vlc - media player\n"
        with mock.patch.object(stores, "output", answer), \
                mock.patch.object(stores.shutil, "which", lambda t: t if t != "flatpak" else None):
            found, silent = stores.search("vlc")
        self.assertEqual(([m.title for m in found], silent), (["APT: vlc"], ["Snap"]))

    def test_strict_output_raises(self):
        self.assertEqual(detect.output("false"), "")
        with self.assertRaises(subprocess.CalledProcessError):
            detect.output("false", strict=True)

    def test_best_match_first(self):
        text = "gem-plugin-vlc - x\nvlc-bin - y\nvlc - media player\n"
        with mock.patch.object(stores, "output", return_value=text):
            self.assertEqual(stores.apt("VLC")[0].title, "APT: vlc")

    def test_classic_snap(self):
        text = "Name  Version  Publisher  Notes  Summary\ncode  1.2  vscode**  classic  Code editing\n"
        with mock.patch.object(stores, "output", return_value=text):
            method = stores.snap("code")[0]
        self.assertIn("--classic", method.steps[0])
        self.assertIn("(verified)", method.about)


class History(TempCase):
    def test_add_twice_then_discard(self):
        method = methods.Method("Mine", "", [], undo=["/old/python", "/old/userinstall.py", "remove", "demo"])
        with mock.patch.object(history, "FILE", self.dir / "data/installed.json"):
            history.add("demo", method)
            self.assertEqual(history.load()[0]["undo"][:2], methods.HELPER)
            method.undo = [*methods.HELPER, "remove", "demo"]
            history.add("demo", method)
            self.assertEqual(len(history.load()), 1)
            history.discard(("files", "demo"))
            self.assertEqual(history.load(), [])

    def test_update_prefers_the_method_used_before(self):
        pkg = detect.Package(self.dir / "tool-2.0.tar.gz", "archive", "tool")
        with mock.patch.object(methods, "sandbox_problem", return_value=""):
            choices = methods.for_archive(pkg)
        record = {"method": "For all users", "undo": [*methods.HELPER, "remove", "tool", "--system"]}
        self.assertTrue(history.prefer(choices, record))
        self.assertEqual((choices[0].title, choices[0].action), ("For all users", "Update"))
        self.assertEqual([m.recommended for m in choices].count(True), 1)
        record["undo"] = [*methods.HELPER, "remove", "other"]
        self.assertFalse(history.prefer(choices, record))


if __name__ == "__main__":
    unittest.main()
