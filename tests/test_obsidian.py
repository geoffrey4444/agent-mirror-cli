"""Linux end-to-end test. Uses only a disposable profile and a copy of the fixture."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OBSIDIAN = os.environ.get("OBSIDIAN_BIN")


def stop(process):
    process.terminate()
    try:
        process.wait(5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


@unittest.skipUnless(OBSIDIAN and sys.platform == "linux", "set OBSIDIAN_BIN for Linux desktop tests")
class Desktop(unittest.TestCase):
    def setUp(self):
        exe = Path(OBSIDIAN).resolve(strict=True)
        self.cli = exe.with_name("obsidian-cli").resolve(strict=True)
        temp = tempfile.TemporaryDirectory(prefix="mirror-e2e-")
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.env = {
            "HOME": str(self.home), "TMPDIR": str(self.home), "XDG_RUNTIME_DIR": str(self.home),
            "XDG_CONFIG_HOME": str(self.home / ".config"), "XDG_DATA_HOME": str(self.home / "data"),
            "XDG_CACHE_HOME": str(self.home / "cache"), "PATH": os.environ["PATH"],
            "LANG": "C.UTF-8", "DISPLAY": os.environ["DISPLAY"],
        }
        if "XAUTHORITY" in os.environ:
            self.env["XAUTHORITY"] = os.environ["XAUTHORITY"]
        self.vault = self.home / ("Synthetic " + self.home.name)
        self.out = self.home / "Drive folder"
        self.out.mkdir()
        shutil.copytree(ROOT / "synthetic-vault", self.vault,
                        ignore=shutil.ignore_patterns(".obsidian", ".trash"))
        config = self.home / ".config/obsidian"
        config.mkdir(parents=True)
        settings = {
            "vaults": {os.urandom(8).hex(): {"path": str(self.vault), "ts": 1234567890, "open": True}},
            "updateDisabled": True, "cli": True, "hardwareAcceleration": False,
        }
        (config / "obsidian.json").write_text(json.dumps(settings))
        args = [exe, "--disable-gpu"]
        if os.environ.get("OBSIDIAN_TEST_NO_SANDBOX") == "1":
            args.append("--no-sandbox")
        self.process = self.launch(args)
        self.mirror = [sys.executable, "-S", ROOT / "mirror.py", self.vault, self.out, "--cli", self.cli]
        self.wait(lambda: (self.vault / ".obsidian/core-plugins.json").exists())
        self.assertEqual(self.obsidian("vault", "info=path"), str(self.vault))
        self.assertEqual(self.obsidian("plugins:enabled", "filter=community"), "")

    def launch(self, command):
        process = subprocess.Popen(command, cwd=self.home, env=self.env,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(stop, process)
        return process

    def wait(self, condition):
        for _ in range(120):
            self.assertIsNone(self.process.poll(), "Isolated Obsidian terminated")
            if condition():
                return
            time.sleep(0.2)
        self.fail(f"Timed out. Mirror contained {self.files()}")

    def run_command(self, args):
        result = subprocess.run(args, cwd=self.home, env=self.env, capture_output=True,
                                encoding="utf-8", timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(result.stdout.startswith("Error:"), result.stdout)
        return result

    def obsidian(self, *args):
        return self.run_command([self.cli, f"vault={self.vault.name}", *args]).stdout.strip()

    def files(self):
        return {p.relative_to(self.out).as_posix() for p in self.out.rglob("*") if p.is_file()}

    def test_desktop(self):
        def selected():
            return set(self.obsidian("base:query", "path=Agent-Mirror.base",
                                     "view=Mirror", "format=paths").splitlines())

        report = "Projects/Phase 1/Report.md"
        expected = {"Welcome.md", report, "Media/diagram.png", "Media/Field guide.pdf",
                    "Media/badge.svg", "Media/tone.wav", "Media/demo.mp4"}
        self.wait(lambda: selected() == {"Welcome.md", report})
        preview = self.run_command(self.mirror)
        self.assertIn("2 notes, 5 attachments", preview.stdout)
        self.assertIn("ambiguous", preview.stderr)
        self.assertIn("unrecognized media", preview.stderr)
        self.assertEqual(list(self.out.iterdir()), [])
        self.assertFalse((self.home / ".agent-mirror-cli").exists())

        self.run_command(self.mirror + ["--apply"])
        self.assertEqual(self.files(), expected)
        for name in expected:
            data = (self.out / name).read_bytes()
            self.assertEqual(data, (self.vault / name).read_bytes())
            self.assertNotIn(b"SYNTHETIC_PRIVATE_SENTINEL", data)
        self.assertTrue((self.out / "Archive/Empty").is_dir())
        self.assertTrue((self.out / "Private/Nested").is_dir())
        self.assertTrue((self.out / ".obsidian").is_dir())
        self.assertEqual(len(self.run_command(self.mirror + ["--apply"]).stdout.splitlines()), 1)

        # A real running --watch process must see checkbox changes and retain a shared image.
        watcher = self.launch(self.mirror + ["--apply", "--watch", "1"])
        self.obsidian("property:set", "path=Welcome.md", "name=agent-visible", "type=checkbox", "value=false")
        reduced = expected - {"Welcome.md", "Media/demo.mp4", "Media/tone.wav"}
        self.wait(lambda: self.files() == reduced)
        self.obsidian("property:set", "path=Welcome.md", "name=agent-visible", "type=checkbox", "value=true")
        self.wait(lambda: self.files() == expected)
        self.assertIsNone(watcher.poll())
        stop(watcher)

        # Preserve comma-containing names and Unicode, choose an explicit duplicate, ignore a missing target.
        extra = "New, 🌿.md"
        image = "Media/a, b.png"
        shutil.copyfile(self.vault / "Media/diagram.png", self.vault / image)
        data = ("---\r\nagent-visible: true\r\n---\r\n"
                "![[Media/a, b.png|35]]\r\n![[Media/Twins/duplicate.png]]\r\n![[missing.png]]")
        (self.vault / extra).write_bytes(data.encode())
        self.wait(lambda: extra in selected())
        self.run_command(self.mirror + ["--apply"])
        self.assertEqual(self.files(), expected | {image, extra, "Media/Twins/duplicate.png"})
        self.assertEqual((self.out / extra).read_bytes(), data.encode())
        moved = "Projects/Moved.md"
        self.obsidian("move", "path=" + extra, "to=" + moved)
        self.wait(lambda: moved in selected() and extra not in selected())
        self.run_command(self.mirror + ["--apply"])
        self.assertIn(moved, self.files())
        self.assertNotIn(extra, self.files())
        self.obsidian("property:remove", "path=" + moved, "name=agent-visible")
        self.wait(lambda: moved not in selected())
        self.run_command(self.mirror + ["--apply"])
        self.assertEqual(self.files(), expected)

        (self.vault / "Welcome.md").unlink()
        self.obsidian("property:remove", "path=" + report, "name=agent-visible")
        self.wait(lambda: not selected())
        self.run_command(self.mirror + ["--apply"])
        self.assertEqual(self.files(), set())
        self.assertTrue((self.out / "Archive/Empty").is_dir())
        self.assertTrue((self.vault / "Media/demo.mp4").is_file())

        # The Base will select this incoming note. It must never export the private image.
        note = "AgentInbox/Incoming.md"
        media = "Media/AgentMedia"
        self.mirror.extend(["--attachments-folder", "Media"])
        (self.out / "AgentInbox").mkdir()
        (self.out / media).mkdir(parents=True)
        (self.out / note).write_text("---\nagent-visible: true\n---\n"
                                     "[[Plot.png]]\n![[Media/secret.png]]\n")
        for image in ["Plot.png", "Unused.png"]:
            shutil.copyfile(self.vault / "Media/diagram.png", self.out / media / image)
        preview = self.run_command(self.mirror)
        self.assertIn("Import " + note, preview.stdout)
        self.assertFalse((self.vault / "AgentInbox").exists())
        self.run_command(self.mirror + ["--apply"])
        self.wait(lambda: selected() == {note})
        self.assertEqual((self.vault / note).read_bytes(), (self.out / note).read_bytes())
        self.assertEqual((self.vault / media / "Plot.png").read_bytes(),
                         (self.out / media / "Plot.png").read_bytes())
        self.assertFalse((self.vault / media / "Unused.png").exists())
        self.run_command(self.mirror + ["--apply"])
        self.assertFalse((self.out / "Media/secret.png").exists())

        # File an unmarked inbox note with Obsidian and sync in a fresh process.
        (self.out / note).write_text("Ready to file\n")
        self.run_command(self.mirror + ["--apply"])
        self.wait(lambda: not selected())
        filed = "Projects/Filed.md"
        self.obsidian("move", "path=" + note, "to=" + filed)
        self.wait(lambda: (self.vault / filed).is_file() and not (self.vault / note).exists())
        self.assertIn("Remove " + note, self.run_command(self.mirror).stdout)
        self.assertTrue((self.out / note).exists())
        self.run_command(self.mirror + ["--apply"])
        self.assertFalse((self.out / note).exists())
        self.assertFalse((self.vault / note).exists())
        self.assertEqual((self.vault / filed).read_text(), "Ready to file\n")
        self.assertTrue((self.out / media / "Plot.png").is_file())
