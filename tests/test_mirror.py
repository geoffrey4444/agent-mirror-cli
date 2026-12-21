import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import call, patch

import mirror
from media import valid_media

FIXTURE = Path(__file__).resolve().parents[1] / "synthetic-vault"
YES = b"---\nagent-visible: true\n---\n"
EMBED = "[[photo.png|150]]\tMedia/photo.png"
PNG = (FIXTURE / "Media/diagram.png").read_bytes()
VAULT_NOT_READY = 'Error: Command "vault" not found. Did you mean: daily?'


class Safety(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.root, self.vault, self.out = root, root / "Notes", root / "Mirror"
        (self.vault / "Media").mkdir(parents=True)
        self.out.mkdir()
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(Path, "home", return_value=root))
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
        self.system_log = stack.enter_context(patch.object(mirror, "system_log"))
        shutil.copyfile(FIXTURE / mirror.BASE, self.vault / mirror.BASE)
        self.note = self.vault / "Open.md"
        self.note.write_bytes(YES + b"![[photo.png|150]]\n")
        self.photo = self.vault / "Media/photo.png"
        self.photo.write_bytes(PNG)
        (self.vault / "Private.md").write_bytes(b"private")
        self.rows = [self.row()]

    def row(self, name="Open.md", attachments=EMBED):
        stat = (self.vault / name).stat()
        return {"path": name, "approved": "true", "attachments": attachments,
                "bytes": str(stat.st_size), "modified": str(round(stat.st_mtime * 1000))}

    def sync(self, apply=True, **kwargs):
        with patch.object(mirror, "query", return_value=self.rows):
            mirror.sync(self.vault, self.out, apply=apply, **kwargs)

    def files(self):
        return {p.relative_to(self.out).as_posix() for p in self.out.rglob("*") if p.is_file()}

    def test_same_base_in_demo(self):
        self.assertEqual((FIXTURE / mirror.BASE).read_bytes(), (FIXTURE.parent / mirror.BASE).read_bytes())

    def test_checkbox_guard(self):
        for value in ["false", '"true"', "'true'", "yes", "on", "1", "null", "", "[true]", "*alias",
                      "!!bool true", "true#not-a-comment", "true\nagent-visible: true", "true\nagent-visible: false"]:
            with self.subTest(value=value):
                self.assertFalse(mirror.direct_checkbox(f"---\nagent-visible: {value}\n---".encode()))
        for text in [b"", b"no header\n" + YES, b"---\nagent-visible: true",
                     b"---\n  agent-visible: true\n---", b"---\nAgent-Visible: true\n---"]:
            self.assertFalse(mirror.direct_checkbox(text))
        for text in [YES, b"\xef\xbb\xbf" + YES.replace(b"\n", b"\r\n"),
                     b'---\n"agent-visible": True # comment\n---']:
            self.assertTrue(mirror.direct_checkbox(text))

    def test_preview_has_no_side_effects(self):
        self.sync(apply=False)
        self.assertFalse((self.root / ".agent-mirror-cli").exists())
        self.assertFalse(list(self.out.iterdir()))

    def test_system_log_counts_changes_and_noop_without_growing_change_log(self):
        self.sync(apply=False)
        self.system_log.assert_not_called()
        self.sync()
        self.assertEqual(self.system_log.call_args_list, [
            call("Sync started"),
            call("Sync completed: 2 of 2 files new or updated (2/2 mirrored, 0/0 imported)"),
        ])
        log = next((self.root / ".agent-mirror-cli").glob("*.log"))
        original = log.read_bytes()
        self.system_log.reset_mock()
        self.sync()
        self.assertEqual(self.system_log.call_args_list, [
            call("Sync started"),
            call("Sync completed: 0 of 2 files new or updated (0/2 mirrored, 0/0 imported)"),
        ])
        self.assertEqual(log.read_bytes(), original)
        self.system_log.reset_mock()
        self.note.write_bytes(self.note.read_bytes() + b"new text")
        self.rows = [self.row()]
        (self.out / "AgentInbox").mkdir()
        (self.out / "AgentInbox/New.md").write_bytes(b"inbox")
        self.sync()
        self.assertEqual(self.system_log.call_args_list, [
            call("Sync started"),
            call("Sync completed: 2 of 3 files new or updated (1/2 mirrored, 1/1 imported)"),
        ])

    def test_failed_sync_does_not_log_completion(self):
        self.rows = []
        with patch.object(mirror, "query", side_effect=ValueError("test error")):
            with self.assertRaises(ValueError):
                mirror.sync(self.vault, self.out, apply=True)
        self.system_log.assert_called_once_with("Sync started")

    def test_vault_command_retried_during_startup(self):
        responses = [VAULT_NOT_READY, str(self.vault), json.dumps(self.rows)]
        with patch("time.sleep") as sleep, patch("subprocess.run", side_effect=[
            subprocess.CompletedProcess([], 0, text) for text in responses
        ]) as run:
            self.assertEqual(mirror.query("obsidian", self.vault), self.rows)
        sleep.assert_called_once_with(0.25)
        self.assertEqual([c.args[0][1:] for c in run.call_args_list], [
            ["vault=Notes", "vault", "info=path"],
            ["vault=Notes", "vault", "info=path"],
            ["vault=Notes", "base:query", "path=Agent-Mirror.base", "view=Mirror", "format=json"],
        ])

    def test_vault_command_retries_are_bounded(self):
        self.sync()
        failure = subprocess.CompletedProcess([], 0, VAULT_NOT_READY)
        with patch("time.sleep") as sleep, patch("subprocess.run", side_effect=[failure] * 3) as run:
            with self.assertRaises(ValueError) as error:
                mirror.sync(self.vault, self.out, apply=True)
        self.assertEqual(str(error.exception), VAULT_NOT_READY)
        self.assertEqual(run.call_count, 3)
        self.assertEqual(sleep.call_count, 2)
        self.assertEqual(self.files(), {"Open.md", "Media/photo.png"})

    def test_other_cli_errors_are_not_retried(self):
        for responses in [
            ['Error: Command "vaults" not found.'],
            ["Error: Vault not found."],
            [str(self.vault), VAULT_NOT_READY],
            [str(self.vault), 'Error: Command "base:query" not found.'],
        ]:
            with self.subTest(responses=responses), patch("time.sleep") as sleep, patch(
                "subprocess.run", side_effect=[subprocess.CompletedProcess([], 0, text) for text in responses]
            ) as run:
                with self.assertRaises(ValueError) as error:
                    mirror.query("obsidian", self.vault)
                self.assertEqual(str(error.exception), responses[-1])
                self.assertEqual(run.call_count, len(responses))
                sleep.assert_not_called()

    def test_invalid_cli_responses_do_not_delete(self):
        self.sync()
        for text in ["Error: Base file not found", "", "bad json", "{}", "null", "[{}]",
                     json.dumps([dict(self.row(), approved="false")])]:
            with self.subTest(text=text), patch("subprocess.run", side_effect=[
                subprocess.CompletedProcess([], 0, str(self.vault)), subprocess.CompletedProcess([], 0, text)
            ]):
                with self.assertRaises(ValueError):
                    mirror.sync(self.vault, self.out, apply=True)
                self.assertEqual(self.files(), {"Open.md", "Media/photo.png"})

    def test_wrong_vault_rejected_before_query(self):
        with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, str(self.root))) as run:
            with self.assertRaisesRegex(ValueError, "different vault"):
                mirror.sync(self.vault, self.out, apply=True)
            self.assertEqual(run.call_count, 1)
            self.assertEqual(run.call_args.args[0][1], "vault=Notes")

    def test_refuse_missing_overlapping_or_nonempty_folders(self):
        for dest in [self.vault, self.root, self.vault / "Media", self.root / "missing"]:
            with self.assertRaises((ValueError, OSError)):
                mirror.sync(self.vault, dest, apply=True)
        (self.out / "mine").write_bytes(b"keep")
        with self.assertRaisesRegex(ValueError, "empty"):
            self.sync()
        self.assertEqual((self.out / "mine").read_bytes(), b"keep")

    def test_missing_base_keeps_last_mirror(self):
        self.sync()
        (self.vault / mirror.BASE).unlink()
        with self.assertRaises(ValueError):
            self.sync()
        self.assertEqual(self.files(), {"Open.md", "Media/photo.png"})

    def test_stale_metadata_does_not_authorize_new_bytes(self):
        self.note.write_bytes(b"private")
        with self.assertRaisesRegex(ValueError, "indexing"):
            self.sync()
        self.assertFalse(self.files())

    def test_false_or_quoted_checkbox_overrides_stale_selection(self):
        self.sync()
        for flag in ["false", '"true"', "yes", ""]:
            self.note.write_text(f"---\nagent-visible: {flag}\n---\nprivate")
            self.rows = [self.row()]
            self.sync()
            self.assertFalse(self.files())

    def test_changed_approval_between_plan_and_copy(self):
        notes = {Path("Open.md"): self.note.read_bytes()}
        self.note.write_bytes(b"private")
        for name in ["Open.md", "Media/photo.png"]:
            with self.assertRaisesRegex(ValueError, "Approval changed"):
                mirror.publish(self.vault, self.out, Path(name), notes,
                               {Path("Media/photo.png"): {Path("Open.md")}}, False)
        self.assertFalse(self.files())

    def test_malicious_cli_paths_cannot_escape(self):
        for name in ["../other.md", "/other.md", "Media/photo.png", "C:\\bad.md", ".obsidian/private.md"]:
            self.rows = [dict(self.row(), path=name)]
            with self.assertRaises(ValueError):
                self.sync()
        self.rows = [self.row(attachments="[[other.png]]\t../other.png\n[[Private.md]]\tPrivate.md")]
        self.sync()
        self.assertEqual(self.files(), {"Open.md"})

    def test_ambiguous_link_skipped_until_explicit(self):
        (self.vault / "photo.png").write_bytes(PNG)
        self.sync()
        self.assertEqual(self.files(), {"Open.md"})
        self.rows = [self.row(attachments="[[Media/photo.png|120]]\tMedia/photo.png")]
        self.sync()
        self.assertEqual(self.files(), {"Open.md", "Media/photo.png"})

    def test_resolve_relative_root_fragments_and_case(self):
        photo = Path("Media/photo.png")
        for link in ["../Media/photo.png", "/Media/photo.png", "Media/PHOTO.png#page=1", "photo.png|500"]:
            self.assertTrue(mirror.unambiguous("[[" + link + "]]", photo, Path("Notes/Test.md"), [photo]))
        for link in ["../../Media/photo.png", "wrong/photo.png", "https://host/Media/photo.png"]:
            self.assertFalse(mirror.unambiguous("[[" + link + "]]", photo, Path("Notes/Test.md"), [photo]))

    def test_shared_media_until_final_embed_removed(self):
        (self.vault / "Second.md").write_bytes(self.note.read_bytes())
        self.rows.append(self.row("Second.md"))
        self.sync()
        self.rows.pop(0)
        self.sync()
        self.assertEqual(self.files(), {"Second.md", "Media/photo.png"})
        self.rows = [self.row("Second.md", None)]
        self.sync()
        self.assertEqual(self.files(), {"Second.md"})
        self.assertEqual(self.photo.read_bytes(), PNG)

    def test_outbound_edits_never_flow_back(self):
        self.sync()
        original = self.note.read_bytes()
        (self.out / "Open.md").write_bytes(b"external edit")
        (self.out / "Media/photo.png").unlink()
        self.sync()
        self.assertEqual(self.note.read_bytes(), original)
        self.assertEqual((self.out / "Open.md").read_bytes(), original)
        self.assertEqual((self.out / "Media/photo.png").read_bytes(), PNG)

    def test_inbox_preview_import_updates_and_no_source_deletions(self):
        inbox = self.out / "AgentInbox"
        (inbox / "Nested/Empty").mkdir(parents=True)
        data = {"Nested/New.md": b"Unmarked\r\n", "loose.png": PNG,
                "Nested/raw.bin": b"\x00\xff", ".hidden": b"inside"}
        for name, blob in data.items():
            (inbox / name).write_bytes(blob)
        source = self.vault / "AgentInbox"
        with contextlib.redirect_stdout(io.StringIO()) as preview:
            self.sync(apply=False)
        self.assertIn("Import AgentInbox/Nested/New.md", preview.getvalue())
        self.assertFalse(source.exists())
        self.assertFalse((self.root / ".agent-mirror-cli").exists())
        self.sync()
        for name, blob in data.items():
            self.assertEqual((source / name).read_bytes(), blob)
        self.assertTrue((source / "Nested/Empty").is_dir())
        self.assertFalse((self.vault / "zzAttachments").exists())
        (source / "Local.md").write_bytes(b"local")
        (inbox / "Nested/New.md").write_bytes(b"revised")
        self.sync()
        self.assertEqual((source / "Nested/New.md").read_bytes(), b"revised")
        self.assertFalse((inbox / "Local.md").exists())
        with contextlib.redirect_stdout(io.StringIO()) as repeat:
            self.sync()
        self.assertEqual(len(repeat.getvalue().splitlines()), 1)
        shutil.rmtree(inbox)
        self.sync()
        self.assertEqual((source / "Nested/New.md").read_bytes(), b"revised")
        self.assertFalse(inbox.exists())
        state = next((self.root / ".agent-mirror-cli").glob("*.json"))
        self.assertNotIn("AgentInbox", state.read_text())
        self.assertIn("Import AgentInbox", state.with_suffix(".log").read_text())

    def test_move_out_of_inbox_removes_only_the_destination_note(self):
        note = Path("AgentInbox/Batch/Review.md")
        image = Path("Media/AgentMedia/Figure.png")
        for path, data in [(note, b"[[Figure.png]]"), (image, PNG),
                           (note.with_name("other.md"), b"stay")]:
            (self.out / path).parent.mkdir(parents=True, exist_ok=True)
            (self.out / path).write_bytes(data)
        self.sync(attachments_folder="Media")
        filed = self.vault / "Filed and renamed.md"
        (self.vault / note).rename(filed)
        original = filed.stat()
        (self.out / image).write_bytes(PNG + b"later")
        state = next((self.root / ".agent-mirror-cli").glob("*.json"))
        before = state.read_bytes()
        with contextlib.redirect_stdout(io.StringIO()) as preview:
            self.sync(apply=False, attachments_folder="Media")
        self.assertIn(f"Remove {note}", preview.getvalue())
        self.assertNotIn("Import", preview.getvalue())
        self.assertEqual(state.read_bytes(), before)
        self.assertTrue((self.out / note).is_file())
        self.assertFalse((self.vault / note).exists())
        self.sync(attachments_folder="Media")
        self.sync(attachments_folder="Media")
        self.assertFalse((self.out / note).exists())
        self.assertFalse((self.vault / note).exists())
        self.assertFalse((self.out / filed.name).exists())
        self.assertEqual(filed.read_bytes(), b"[[Figure.png]]")
        self.assertEqual(filed.stat().st_ino, original.st_ino)
        self.assertEqual(filed.stat().st_mtime_ns, original.st_mtime_ns)
        self.assertEqual((self.vault / image).read_bytes(), PNG)
        self.assertEqual((self.out / image).read_bytes(), PNG + b"later")
        self.assertTrue((self.out / note.with_name("other.md")).is_file())
        self.assertIn(f"Remove {note}", state.with_suffix(".log").read_text())
        # The same inbox name can be used again.
        (self.out / note).write_bytes(b"another submission")
        self.sync(attachments_folder="Media")
        self.assertEqual((self.vault / note).read_bytes(), b"another submission")

    def test_move_requires_history_and_positive_evidence(self):
        note = Path("AgentInbox/Report.md")
        (self.out / note).parent.mkdir()
        (self.out / note).write_bytes(b"same text")
        (self.vault / "Report.md").write_bytes(b"same text")
        self.sync()
        (self.vault / note).unlink()
        self.sync()
        self.assertTrue((self.out / note).exists())
        self.assertEqual((self.vault / note).read_bytes(), b"same text")
        # A sync after upgrading should learn already-matching notes on a no-op run.
        state = next((self.root / ".agent-mirror-cli").glob("*.json"))
        saved = json.loads(state.read_text())
        saved.pop("inbox")
        state.write_text(json.dumps(saved))
        self.sync()
        (self.vault / note).rename(self.vault / "Media/Report.md")
        self.sync()
        self.assertFalse((self.out / note).exists())
        self.assertFalse((self.vault / note).exists())
        self.assertEqual((self.vault / "Report.md").read_bytes(), b"same text")

    def test_move_keeps_new_destination_edits_and_non_notes(self):
        (self.out / "AgentInbox").mkdir()
        note = Path("AgentInbox/Report.md")
        other = Path("AgentInbox/Other.txt")
        for path in [note, other]:
            (self.out / path).write_bytes(b"first")
        self.sync()
        for path in [note, other]:
            (self.vault / path).rename(self.vault / path.name)
        (self.out / note).write_bytes(b"later")
        self.sync()
        self.assertEqual((self.vault / note.name).read_bytes(), b"first")
        for root in [self.vault, self.out]:
            self.assertEqual((root / note).read_bytes(), b"later")
            self.assertEqual((root / other).read_bytes(), b"first")

    def test_move_rechecks_destination_and_retries_after_interruption(self):
        note = Path("AgentInbox/Report.md")
        (self.out / note).parent.mkdir()
        (self.out / note).write_bytes(b"original")
        self.sync()
        (self.vault / note).rename(self.vault / "Filed.md")
        with patch.object(mirror, "remove_from_mirror", side_effect=OSError("interruption")):
            with self.assertRaisesRegex(OSError, "interruption"):
                self.sync()
        remove = mirror.remove_filed_note

        def change_before_removal(*args):
            (self.out / note).write_bytes(b"replacement")
            remove(*args)

        with patch.object(mirror, "remove_filed_note", change_before_removal):
            with self.assertRaisesRegex(ValueError, "move changed"):
                self.sync()
        self.assertEqual((self.out / note).read_bytes(), b"replacement")
        self.assertFalse((self.vault / note).exists())
        self.assertEqual((self.vault / "Filed.md").read_bytes(), b"original")

    def test_move_does_not_unlink_a_replacement_after_checksum(self):
        note = Path("AgentInbox/Report.md")
        (self.out / note).parent.mkdir()
        (self.out / note).write_bytes(b"original")
        self.sync()
        (self.vault / note).rename(self.vault / "Filed.md")
        remove = mirror.remove_from_mirror

        def replace_then_remove(out, path, **kwargs):
            replacement = out / "replacement.md"
            replacement.write_bytes(b"new note")
            replacement.replace(out / path)
            remove(out, path, **kwargs)

        with patch.object(mirror, "remove_from_mirror", replace_then_remove):
            with self.assertRaisesRegex(ValueError, "Destination changed"):
                self.sync()
        self.assertEqual((self.out / note).read_bytes(), b"new note")
        self.assertFalse((self.vault / note).exists())

    def test_inbox_only_direct_links_to_recognized_agent_media(self):
        (self.vault / "zzAttachments").mkdir()
        self.sync()
        inbox = self.out / "AgentInbox/Batch"
        inbox.mkdir(parents=True)
        media = Path("zzAttachments/AgentMedia")
        (self.out / media / "Sub").mkdir(parents=True)
        allowed = {"Sub/Figure.png": PNG, "photo 2.png": PNG, "one.png": PNG,
                   "Field guide.pdf": (FIXTURE / "Media/Field guide.pdf").read_bytes()}
        for name, blob in allowed.items():
            (self.out / media / name).write_bytes(blob)
        for name in ["unused.png", "code.png", "fenced.png", "comment.png", "remote.png",
                     "ambiguous.png", "escaped.png", "wrong.md", "other.png", "indirect.png"]:
            (self.out / media / name).write_bytes(PNG)
        (self.out / media / "fake.jpg").write_bytes(b"not an image")
        for name in ["Media/ambiguous.png", "zzAttachments/sibling.png",
                     "zzAttachments/AgentMediaExtra/prefix.png", "other/AgentMedia/lookalike.png"]:
            path = self.out / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(PNG)
        (self.out / "Other.md").write_text("![[other.png]]")
        (inbox / "Not a note.txt").write_text("![[indirect.png]]")
        (inbox / "Test.md").write_text(
            "![[zzAttachments/AgentMedia/Sub/Figure.png|300]] [[one.png]]\n"
            "[ordinary](../../zzAttachments/AgentMedia/photo%202.png)\n"
            "![page](</zzAttachments/AgentMedia/Field guide.pdf#page=2>)\n"
            "[[fake.jpg]] [[ambiguous.png]] [[wrong.md]] [[sibling.png]] [[prefix.png]]\n"
            "[[other/AgentMedia/lookalike.png]] ![](https://host/remote.png)\n"
            "[[../../../zzAttachments/AgentMedia/escaped.png]]\n"
            "`[[code.png]]` <!-- [[comment.png]] -->\n```md\n![[fenced.png]]\n```\n"
        )
        self.sync()
        copied = {p.relative_to(self.vault / media).as_posix(): p.read_bytes()
                  for p in (self.vault / media).rglob("*") if p.is_file()}
        self.assertEqual(copied, allowed)
        for name in ["Media/ambiguous.png", "zzAttachments/sibling.png",
                     "zzAttachments/AgentMediaExtra", "other", "Other.md"]:
            self.assertFalse((self.vault / name).exists())
        (self.out / media / "one.png").write_bytes(PNG + b"updated")
        self.sync()
        self.assertEqual((self.vault / media / "one.png").read_bytes(), PNG + b"updated")
        (inbox / "Test.md").write_text("No remaining references")
        (self.out / media / "one.png").write_bytes(PNG)
        self.sync()
        self.assertEqual((self.vault / media / "one.png").read_bytes(), PNG + b"updated")

    def test_no_inbox_no_import_and_checkbox_cannot_export_private_attachment(self):
        self.rows = []
        self.sync()
        media = self.out / "zzAttachments/AgentMedia"
        media.mkdir(parents=True)
        (media / "image.png").write_bytes(PNG)
        (self.out / "AgentInboxExtra").mkdir()
        (self.out / "AgentInboxExtra/Other.md").write_text("![[image.png]]")
        self.sync()
        self.assertFalse((self.vault / "zzAttachments").exists())
        self.assertFalse((self.vault / "AgentInboxExtra").exists())
        (self.out / "AgentInbox").mkdir()
        name = "AgentInbox/Request.md"
        (self.out / name).write_bytes(YES + b"![[Media/photo.png]]")
        self.sync()
        self.rows = [self.row(name, "[[Media/photo.png]]\tMedia/photo.png")]
        self.sync()
        self.assertFalse((self.out / "Media/photo.png").exists())
        (self.out / name).unlink()
        self.sync()
        self.assertFalse((self.out / name).exists())
        self.assertTrue((self.vault / name).is_file())

    def test_configurable_attachments_folder_and_first_sync_guard(self):
        (self.out / "AgentInbox").mkdir()
        (self.out / "AgentInbox/Record.md").write_text("![[AgentMedia/a.png]]")
        (self.out / "Media/AgentMedia").mkdir(parents=True)
        (self.out / "Media/AgentMedia/a.png").write_bytes(PNG)
        (self.out / "Media/Other.png").write_bytes(PNG)
        with self.assertRaisesRegex(ValueError, "empty"):
            self.sync(attachments_folder="Media")
        (self.out / "Media/Other.png").unlink()
        for bad in ["", ".", "..", "/tmp", "../Media", "A\\B", ".obsidian", "agentinbox"]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.sync(attachments_folder=bad)
        self.sync(attachments_folder="Media")
        self.assertEqual((self.vault / "Media/AgentMedia/a.png").read_bytes(), PNG)
        self.assertEqual((self.out / "Media/photo.png").read_bytes(), PNG)

    def test_interrupted_inbox_update_preserves_existing_file(self):
        self.sync()
        (self.out / "AgentInbox").mkdir()
        target = Path("AgentInbox/raw.bin")
        (self.out / target).write_bytes(b"old")
        self.sync()
        (self.out / target).write_bytes(b"replacement")
        with patch("shutil.copyfileobj", side_effect=OSError("interruption")):
            with self.assertRaisesRegex(OSError, "interruption"):
                self.sync()
        self.assertEqual((self.vault / target).read_bytes(), b"old")
        self.assertEqual(list((self.vault / "AgentInbox").iterdir()), [self.vault / target])
        self.sync()
        self.assertEqual((self.vault / target).read_bytes(), b"replacement")

    def test_inbox_link_rechecked_before_importing_media(self):
        (self.vault / "zzAttachments").mkdir()
        self.sync()
        note = self.out / "AgentInbox/Report.md"
        note.parent.mkdir()
        note.write_text("[[plot.png]]")
        media = Path("zzAttachments/AgentMedia/plot.png")
        (self.out / media).parent.mkdir(parents=True)
        (self.out / media).write_bytes(PNG)
        publish = mirror.publish

        def change_link(src, dst, path, *args, **kwargs):
            if path == media:
                note.write_text("Link removed")
            publish(src, dst, path, *args, **kwargs)

        with patch.object(mirror, "publish", change_link):
            with self.assertRaisesRegex(ValueError, "Approval changed"):
                self.sync()
        self.assertFalse((self.vault / media).exists())
        self.sync()
        self.assertFalse((self.vault / media).exists())
        self.assertEqual((self.vault / "AgentInbox/Report.md").read_text(), "Link removed")

    def test_inbox_conflicts_fail_before_vault_writes(self):
        (self.out / "AgentInbox").mkdir()
        (self.vault / "AgentInbox").mkdir()
        (self.out / "AgentInbox/First.md").write_bytes(b"new")
        (self.vault / "AgentInbox/Keep.md").write_bytes(b"keep")
        (self.out / "AgentInbox/keep.md").write_bytes(b"case collision")
        with self.assertRaisesRegex(ValueError, "case or Unicode"):
            self.sync()
        (self.out / "AgentInbox/keep.md").unlink()
        (self.out / "AgentInbox/Keep.md").mkdir()
        with self.assertRaisesRegex(ValueError, "different type"):
            self.sync()
        self.assertFalse((self.vault / "AgentInbox/First.md").exists())
        self.assertEqual((self.vault / "AgentInbox/Keep.md").read_bytes(), b"keep")

    def test_import_never_changes_other_vault_files(self):
        media = Path("zzAttachments/AgentMedia")
        for name in ("zzAttachments/original.png", "zzAttachments/AgentMediaExtra/other.png",
                     "AgentInboxExtra/Private.md", ".obsidian/app.json"):
            path = self.vault / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"protected")

        def protected_files():
            result = {}
            for path in self.vault.rglob("*"):
                rel = path.relative_to(self.vault)
                if rel.is_relative_to(mirror.INBOX) or rel.is_relative_to(media):
                    continue
                info = path.stat()
                result[rel] = (info.st_ino, info.st_mode)
                if path.is_file():
                    result[rel] += (info.st_mtime_ns, path.read_bytes())
            return result

        before = protected_files()
        self.sync()
        inbox = self.out / "AgentInbox"
        inbox.mkdir()
        (self.out / media).mkdir()
        incoming = self.out / media / "ok.png"
        incoming.write_bytes(PNG)
        (inbox / "New.md").write_bytes(YES + b"[[ok.png]] [[original.png]] [[other.png]]")
        (self.out / "zzAttachments/original.png").write_bytes(PNG)
        (self.out / "zzAttachments/AgentMediaExtra/other.png").write_bytes(PNG)
        (self.out / "AgentInboxExtra/Private.md").write_bytes(b"unmanaged")
        (self.out / "Open.md").write_bytes(b"edited mirror")
        self.sync()
        self.assertEqual((self.vault / media / "ok.png").read_bytes(), PNG)
        self.assertEqual(protected_files(), before)
        self.rows = []
        incoming.write_bytes(PNG + b"updated")
        self.sync()
        self.assertEqual((self.vault / media / "ok.png").read_bytes(), PNG + b"updated")
        self.assertFalse((self.out / "Open.md").exists())
        self.assertEqual(protected_files(), before)
        shutil.rmtree(inbox)
        incoming.unlink()
        self.sync()
        self.assertEqual(protected_files(), before)
        self.assertTrue((self.vault / "AgentInbox/New.md").is_file())
        self.assertTrue((self.vault / media / "ok.png").is_file())

    def test_missing_attachments_parent_is_never_created(self):
        (self.out / "AgentInbox").mkdir()
        (self.out / "AgentInbox/New.md").write_text("[[ok.png]]")
        media = self.out / "zzAttachments/AgentMedia"
        media.mkdir(parents=True)
        (media / "ok.png").write_bytes(PNG)
        for apply in (False, True):
            with self.assertRaisesRegex(ValueError, "Missing vault attachments folder"):
                self.sync(apply=apply)
        self.assertFalse((self.vault / "zzAttachments").exists())
        self.assertFalse((self.vault / "AgentInbox").exists())

    def test_invalid_import_plan_cannot_write_outside_allowed_folders(self):
        for path in (Path("Private.md"), Path("AgentInbox/../Private.md"),
                     Path("zzAttachments"), Path("zzAttachments/AgentMediaExtra"),
                     Path("Other/AgentMedia"), Path("AgentInboxExtra"),
                     self.vault / "Private.md"):
            for plan in [({path}, set(), {}, {}), (set(), {path}, {}, {})]:
                with self.subTest(path=path, plan=plan), patch.object(
                    mirror, "select_inbox", return_value=plan
                ), self.assertRaisesRegex(ValueError, "Refusing vault write"):
                    self.sync()
        # Even a valid snapshot of an out-of-scope file cannot authorize the writer.
        path = Path("Private.md")
        (self.out / path).write_bytes(b"edited")
        with self.assertRaisesRegex(ValueError, "Refusing vault write"):
            mirror.publish(self.out, self.vault, path, {path: b"edited"}, {},
                           import_media=Path("zzAttachments/AgentMedia"))
        self.assertEqual((self.vault / path).read_bytes(), b"private")
        self.assertFalse((self.vault / "zzAttachments").exists())

    @unittest.skipIf(os.name == "nt", "symlinks need extra permissions on Windows")
    def test_state_and_log_links_cannot_redirect_writes(self):
        self.sync()
        private = self.vault / "Private.md"
        state = next((self.root / ".agent-mirror-cli").glob("*.json"))
        # Earlier versions used this predictable path when updating the journal.
        state.with_suffix(".tmp").symlink_to(private)
        self.rows = []
        self.sync()
        self.assertEqual(private.read_bytes(), b"private")
        self.rows = [self.row()]
        log = state.with_suffix(".log")
        log.unlink()
        log.symlink_to(private)
        with self.assertRaisesRegex(ValueError, "unsafe"):
            self.sync()
        log.unlink()
        os.link(private, log)
        with self.assertRaisesRegex(ValueError, "linked"):
            self.sync()
        self.assertEqual(private.read_bytes(), b"private")

    @unittest.skipUnless(os.name == "posix", "requires directory-relative operations")
    def test_parent_redirect_during_copy_cannot_replace_or_unlink_private_files(self):
        self.sync()
        inbox = self.vault / "AgentInbox"
        inbox.mkdir()
        (self.out / "AgentInbox").mkdir()
        (self.out / "AgentInbox/Private.md").write_bytes(b"new")
        moved = self.vault / "AgentInboxMoved"
        copy = shutil.copyfileobj

        def redirect(src, dst, size):
            copy(src, dst, size)
            staged = next(inbox.glob(".agent-*"))
            inbox.rename(moved)
            inbox.symlink_to(self.vault, target_is_directory=True)
            (self.vault / staged.name).write_bytes(b"unrelated")

        with patch("shutil.copyfileobj", redirect), self.assertRaisesRegex(ValueError, "unsafe"):
            self.sync()
        self.assertEqual((self.vault / "Private.md").read_bytes(), b"private")
        self.assertEqual(next(self.vault.glob(".agent-*")).read_bytes(), b"unrelated")
        self.assertEqual(list(moved.iterdir()), [])

    @unittest.skipIf(os.name == "nt", "symlinks need extra permissions on Windows")
    def test_incoming_links_cannot_redirect_writes(self):
        self.sync()
        inbox = self.out / "AgentInbox"
        inbox.mkdir()
        (inbox / "Note.md").write_text("[[outside.png]]")
        (inbox / "Linked").symlink_to(self.vault / "Media", target_is_directory=True)
        (inbox / "Linked.md").symlink_to(self.note)
        media = self.out / "zzAttachments/AgentMedia"
        media.mkdir(parents=True)
        (media / "outside.png").symlink_to(self.photo)
        self.sync()
        self.assertFalse((self.vault / "AgentInbox/Linked").exists())
        self.assertFalse((self.vault / "AgentInbox/Linked.md").exists())
        self.assertFalse((self.vault / "zzAttachments").exists())
        (media / "outside.png").unlink()
        (media / "outside.png").write_bytes(PNG)
        (self.vault / "zzAttachments").symlink_to(self.root, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "unsafe"):
            self.sync()
        self.assertFalse((self.root / "AgentMedia").exists())
        (self.vault / "zzAttachments").unlink()
        (self.vault / "zzAttachments").mkdir()
        (inbox / "Private.md").write_bytes(b"new")
        private = self.vault / "Private.md"
        os.link(private, self.vault / "AgentInbox/Private.md")
        with self.assertRaisesRegex(ValueError, "linked"):
            self.sync()
        self.assertEqual(private.read_bytes(), b"private")

    def test_hidden_config_files_and_private_note_bodies_are_not_read(self):
        config = self.vault / ".obsidian/plugins/test"
        config.mkdir(parents=True)
        (config / "secret.md").write_bytes(YES)
        original = Path.read_bytes
        def read(path):
            self.assertEqual(path, self.note)
            return original(path)
        with patch.object(Path, "read_bytes", read):
            self.sync()
        self.assertTrue((self.out / ".obsidian/plugins/test").is_dir())
        self.assertEqual(self.files(), {"Open.md", "Media/photo.png"})

    def test_remove_only_owned_files_and_empty_folders(self):
        (self.vault / "Empty/Nested").mkdir(parents=True)
        self.sync()
        (self.out / "Media/keep.txt").write_bytes(b"keep")
        shutil.rmtree(self.vault / "Empty")
        self.photo.unlink()
        self.photo.parent.rmdir()
        self.rows = []
        self.sync()
        self.assertEqual(self.files(), {"Media/keep.txt"})
        self.assertFalse((self.out / "Empty").exists())
        self.assertTrue(self.note.is_file())

    def test_unmanaged_collision_preserved(self):
        self.rows = []
        self.sync()
        (self.out / "Open.md").write_bytes(b"keep")
        self.rows = [self.row()]
        with self.assertRaisesRegex(ValueError, "unmanaged"):
            self.sync()
        self.assertEqual((self.out / "Open.md").read_bytes(), b"keep")

    @unittest.skipIf(os.name == "nt", "symlinks need extra permissions on Windows")
    def test_links_cannot_redirect_source_or_destination(self):
        external = self.root / "outside"
        external.mkdir()
        self.photo.unlink()
        (external / "photo.png").write_bytes(PNG)
        self.photo.symlink_to(external / "photo.png")
        (self.vault / "Outside").symlink_to(external, target_is_directory=True)
        self.sync()
        self.assertEqual(self.files(), {"Open.md"})
        self.assertFalse((self.out / "Outside").exists())
        self.photo.unlink()
        self.photo.write_bytes(PNG)
        (self.out / "Media").rmdir()
        (self.out / "Media").symlink_to(external, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.sync()
        self.assertEqual((external / "photo.png").read_bytes(), PNG)

    def test_hard_link_rejected(self):
        os.link(self.note, self.root / "external.md")
        with self.assertRaises(ValueError):
            self.sync()
        self.assertFalse(self.files())

    def test_media_signatures_and_replacement(self):
        for name in ["diagram.png", "Field guide.pdf", "demo.mp4", "badge.svg", "tone.wav"]:
            self.assertTrue(valid_media(FIXTURE / "Media" / name))
        for name in ["disguised.jpg", "memo.txt"]:
            self.assertFalse(valid_media(FIXTURE / "Media" / name))
        self.sync()
        self.photo.write_bytes(b"private text")
        self.sync()
        self.assertEqual(self.files(), {"Open.md"})

    def test_no_symlinked_directory_deletion(self):
        if os.name == "nt":
            self.skipTest("symlinks need extra permissions on Windows")
        self.sync()
        (self.out / "Media").rename(self.root / "other")
        (self.out / "Media").symlink_to(self.root / "other", target_is_directory=True)
        self.rows = []
        # The source folder is gone. The old path now points outside the mirror.
        self.photo.unlink()
        self.photo.parent.rmdir()
        self.sync()
        self.assertEqual((self.root / "other/photo.png").read_bytes(), PNG)

    def test_corrupt_state_cannot_escape_destination(self):
        self.sync()
        state = next((self.root / ".agent-mirror-cli").glob("*.json"))
        obj = json.loads(state.read_text())
        obj["files"].append("../Notes/Private.md")
        state.write_text(json.dumps(obj))
        self.rows = []
        self.sync()
        self.assertEqual((self.vault / "Private.md").read_bytes(), b"private")

    def test_interrupted_copy_is_removed_and_can_resume(self):
        def interrupted(src, dst, block_size):
            dst.write(src.read(10))
            raise OSError("test interruption")
        with patch("shutil.copyfileobj", interrupted):
            with self.assertRaisesRegex(OSError, "interruption"):
                self.sync()
        self.assertNotIn("Media/photo.png", self.files())
        self.sync()
        self.assertEqual((self.out / "Media/photo.png").read_bytes(), PNG)

    def test_larger_than_one_copy_buffer(self):
        blob = PNG + b"x" * 2_100_000
        self.photo.write_bytes(blob)
        self.sync()
        self.assertEqual((self.out / "Media/photo.png").read_bytes(), blob)

    def test_bad_svg_and_false_prefix(self):
        for filename, data in [
            ("x.svg", b'<p>This is not a picture</p>'),
            ("x.bmp", b"BM is a misleading prefix for this text."),
            ("x.svg", b'<!DOCTYPE svg><svg xmlns="http://www.w3.org/2000/svg"/>'),
            ("x.md", PNG), ("x.pdf", PNG), ("x.wav", PNG)
        ]:
            path = self.root / filename
            path.write_bytes(data)
            self.assertFalse(valid_media(path))

    def test_revocation_survives_restart_with_empty_selection(self):
        self.sync()
        self.rows = []
        self.sync()
        self.assertFalse(self.files())
        self.assertTrue((self.out / "Media").is_dir())
        log = next((self.root / ".agent-mirror-cli").glob("*.log")).read_text()
        self.assertIn("Remove", log)
        self.assertNotIn("Private.md", log)

    def test_updated_note_replaces_copy_and_preserves_original(self):
        self.sync()
        data = YES + "Changed 🌿".encode()
        self.note.write_bytes(data)
        self.rows = [self.row(attachments=None)]
        self.sync()
        self.assertEqual((self.out / "Open.md").read_bytes(), data)
        self.assertEqual(self.note.read_bytes(), data)
        self.assertEqual(self.files(), {"Open.md"})

    def test_cli_error_cannot_be_used_as_paths(self):
        with patch("subprocess.run", side_effect=subprocess.TimeoutExpired("obsidian", 90)):
            with self.assertRaises(subprocess.TimeoutExpired):
                mirror.sync(self.vault, self.out, apply=True)
        self.assertFalse(list(self.out.iterdir()))

    def test_lost_state_does_not_adopt_previous_mirror(self):
        self.sync()
        next((self.root / ".agent-mirror-cli").glob("*.json")).unlink()
        self.rows = []
        with self.assertRaisesRegex(ValueError, "empty"):
            self.sync()
        self.assertEqual(self.files(), {"Open.md", "Media/photo.png"})


class SystemLog(unittest.TestCase):
    def test_macos_logger_uses_tag_and_notice(self):
        with patch.object(mirror.sys, "platform", "darwin"), patch("subprocess.check_call") as run:
            mirror.system_log("Sync started")
        run.assert_called_once_with(
            ["/usr/bin/logger", "-t", mirror.LOG_TAG, "-p", "user.notice",
             f"{mirror.LOG_TAG}: Sync started"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5,
        )

    def test_other_platforms_skip_logger(self):
        with patch.object(mirror.sys, "platform", "linux"), patch("subprocess.check_call") as run:
            mirror.system_log("Sync started")
        run.assert_not_called()

    def test_logging_failure_is_nonfatal(self):
        with patch.object(mirror.sys, "platform", "darwin"), patch(
            "subprocess.check_call", side_effect=OSError("logger unavailable")
        ), contextlib.redirect_stderr(io.StringIO()) as stderr:
            mirror.system_log("Sync started")
        self.assertIn("Could not write mirror status", stderr.getvalue())
