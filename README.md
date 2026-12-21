# Agent Mirror

Copy approved notes and their directly embedded media to a dedicated folder, such as a Google Drive for desktop folder. Obsidian Bases selects outgoing notes and resolves embeds. Python also copies the destination's optional `AgentInbox` and its eligible linked media back into the vault.

**Anyone who can write to the destination can add or replace vault files in the two incoming folders.** Review the [inbox rules](#receiving-files-in-agentinbox) and preview changes before using `--apply`.

**No community plugins or Python packages are required.** Keep Obsidian Restricted Mode on. The script only calls the Obsidian CLI's `vault` and `base:query` commands. It has no network code or Google credentials.

## Requirements

- Obsidian desktop with the built-in **Bases** core plugin and the [Obsidian CLI](https://help.obsidian.md/cli). Use a recent installer. This was tested on Linux with 1.15.1.
- Under **Settings → General → Command line interface**, enable and register the CLI. Open a fresh terminal and check `obsidian help`. If it isn't on PATH, supply `--cli "/full/path/to/obsidian"` with each Python command.
- Python 3.9 or newer. Use `python3` on macOS or Linux, or `py -3` on Windows. There is nothing to install with pip.

## Try it on the included synthetic vault

1. Unzip the project outside any vault or sync folder. In a terminal, change to the extracted directory containing `mirror.py`.
2. In Obsidian, choose **Open folder as vault** and open the included `synthetic-vault`. It already has the Base. Leave community plugins disabled. Allow indexing to finish.
3. Create an empty sibling folder and run a preview.

```sh
mkdir demo-mirror
python3 mirror.py synthetic-vault demo-mirror
```

Expect **2 notes, 5 attachments** and the folder layout, including empty directories. Two warnings are intentional. One image name is ambiguous and one JPEG is really text. The Base filters out unsupported types and ordinary links before Python sees them. A preview writes no mirror or state files.

4. Apply the changes and inspect `demo-mirror`.

```sh
python3 mirror.py synthetic-vault demo-mirror --apply
```

The complete set of files should be

```text
Welcome.md
Projects/Phase 1/Report.md
Media/diagram.png
Media/Field guide.pdf
Media/badge.svg
Media/tone.wav
Media/demo.mp4
```

5. Run the following command and uncheck `agent-visible` on **Welcome**. The note, WAV and MP4 should disappear after Obsidian saves. The shared diagram should remain because Report still embeds it. Uncheck Report to leave folders only. Stop with **Ctrl+C**.

```sh
python3 mirror.py synthetic-vault demo-mirror --apply --watch 5
```

## Use it with Google Drive

1. Keep `mirror.py`, `links.py`, `media.py` and `writes.py` together outside your vault. Copy **only `Agent-Mirror.base`** into the vault root. Use the copy from the top level of the extracted project. Keep the supplied view name, filters and columns intact.
2. In the intended account's Google Drive for desktop, create a new empty folder such as `Obsidian Mirror`. Use its **local path**. Keep the original vault outside any Drive backup or sync location. The two folders must be separate and neither can contain the other.
3. Open the vault in Obsidian and add `agent-visible` as a **Checkbox** on a harmless note. Check it. The saved note should start with ordinary Obsidian frontmatter like this.

```yaml
---
agent-visible: true
---
```

4. Open the **Agent-Mirror** Base to inspect candidates, then preview in the terminal. Replace both sample paths below. The CLI selects a vault by its folder name and the script checks that its actual path matches.

```sh
python3 mirror.py "/path/to/My Vault" "/path/to/My Drive/Obsidian Mirror"
```

5. Review the planned paths. Add `--apply` to sync once. Check the result on Drive and test unchecking the note. To repeat every minute while this process runs, use

```sh
python3 mirror.py "/path/to/My Vault" "/path/to/My Drive/Obsidian Mirror" --apply --watch 60
```

Keep Obsidian, Drive and the terminal process running for continuous updates. Use one writer. The script does not configure sharing. Grant destination write access only to people or agents you trust to supply inbox files.

## Receiving files in AgentInbox

Create `AgentInbox` at the **destination root** to send files back. No checkbox is required. If the folder is absent, nothing is imported. You can start with an empty destination or one containing only the two incoming trees.

The script checks every proposed vault write against `AgentInbox/` and `zzAttachments/AgentMedia/` before applying the plan and again when writing. It can create those two folders and their subfolders. **The parent attachments folder must already exist in the vault.** If a media import needs a missing parent, the run stops before making changes. Removal and pruning apply only to the destination.

- Every regular file under `AgentInbox/` is copied to the same path in the vault, including loose media, dotfiles and nested folders. Empty folders are preserved. Symlinks are skipped or rejected and hard-linked files are rejected.
- Outside the inbox, only supported media directly linked from inbox `.md` notes can be imported. Put it under `zzAttachments/AgentMedia/` in the destination. The same path and subfolders are used in the vault. Use `--attachments-folder Media` on every run if your top-level attachments folder is `Media` instead. Only the `AgentMedia` subfolder qualifies.
- Both ordinary links and embeds work. For example, `AgentInbox/Report.md` can use `[[zzAttachments/AgentMedia/Plot.png]]` and `![Guide](../zzAttachments/AgentMedia/Field%20guide.pdf#page=2)`. Python recognizes direct wikilinks and inline Markdown links in the destination. Use a full vault path or explicit relative path for duplicate names. Ambiguous names, external URLs, unlinked files and files that fail the [media checks](media.py) are skipped.
- These two trees are reserved for imports. The outbound mirror leaves them alone, even if an inbox note sets `agent-visible: true`. Incoming files never authorize exports of other vault contents.
- The destination wins for matching paths. A later run can replace your edits in the vault while a note is still in `AgentInbox`. Removing a destination file or link never deletes the vault copy.

### Filing an inbox note

After a successful `--apply`, move the Markdown note out of `AgentInbox` to another visible folder in the same vault. You can rename it during the move. The next preview shows `Remove AgentInbox/…` and the next applied sync removes the unchanged destination copy. The filed note and its media stay in place. The usual `agent-visible` rules apply at the new path.

**When upgrading, run the updated script once with `--apply` before moving existing notes.** This records file identities and checksums locally, even if the two copies already match. The script detects moves by file identity without reading private note contents. On systems without file creation times, the modification time must also match.

If the destination copy has changed, the new version comes into the inbox as a fresh submission. If the source note simply disappears or the move cannot be verified (for example, a copy followed by a deletion), the destination copy is imported again. The script never removes a destination note based on a missing source path alone.

The synthetic vault uses `Media` for attachments. To try this after the demo, run the following from the project directory.

```sh
mkdir -p demo-mirror/AgentInbox demo-mirror/Media/AgentMedia
cp synthetic-vault/Media/diagram.png demo-mirror/Media/AgentMedia/Plot.png
printf '%s\n' '[[Media/AgentMedia/Plot.png]]' > demo-mirror/AgentInbox/Report.md
python3 mirror.py synthetic-vault demo-mirror --attachments-folder Media
```

Inspect the preview. `Vault+` creates a vault folder and `Import` writes a vault file. Run again with `--apply` to import the note and image. Watch mode follows the same rules.

## What goes from the vault to the destination

- The [Base](Agent-Mirror.base) requires Markdown, the exact property name and a true Boolean. Python also checks the saved checkbox line to guard against stale results. Use standard top-level checkbox lines. Quoted values, aliases, inline YAML maps, multiline values and missing or false properties are skipped.
- An approved note is copied byte for byte, including private note titles mentioned in links, frontmatter and comments. Embedded Markdown stays a reference. A second note qualifies only through its own checkbox.
- Only direct local embeds identified by `file.embeds` qualify. The Base supplies the original link and resolved path. Python drops ambiguous short names and checks file signatures against [the supported formats](media.py). Use a full vault path or explicit relative path to resolve an ambiguity. No external downloads. Attachments are shared whole, including all PDF pages and metadata. Signature checks do not sanitize content.
- The script enumerates real folders and filenames for empty folders and duplicate detection. This includes hidden folder names such as `.obsidian/plugins`. Files in hidden directories and dotfiles stay out. Keep settings and trash in their usual hidden locations. Linked directories are skipped. Linked files are skipped or rejected.
- Removing the last approved embed removes the mirrored attachment. Deleting, moving or unchecking a note updates its mirror on the next successful run. Unknown files are left alone. Managed destination edits can be overwritten. An empty valid selection removes all managed files.
- Local ownership records and successful change logs are in `~/.agent-mirror-cli/`, keyed by the two absolute paths. Keep those records. Moving folders or losing state may require a new empty destination. Old copies remain wherever you left them.

## Troubleshooting and limits

If the CLI can't find the vault, open it in Obsidian, verify its folder name is unique, and check `obsidian vault="My Vault" vault info=path`. To inspect selection alone, run `obsidian vault="My Vault" base:query path=Agent-Mirror.base view=Mirror format=json`. The preview also applies the file checks.

On macOS each applied run logs its start and successful completion (with aggregate counts of new or updated and total outbound and incoming files), or an incomplete-run status, using the built-in system logger. No note names or contents are included in these status messages. View them with:

```sh
log show --last 1h --predicate 'eventMessage CONTAINS "com.geoffrey4444.obsidian-mirror"'
```

The existing local change log still grows only when changes occur, not on a no-op sync. Previews do not write status logs.

A failed query, disconnected volume or incomplete run may leave stale copies. Fix the reported problem and retry. Watch mode retries after the interval. Sync runs file by file, without a whole-vault transaction. Use separate, trusted local folders. Avoid overlapping mounts and moving directories during sync. On macOS and Linux the script holds the parent directory open during each write. Windows uses path checks without directory file descriptors. Removing a copy cannot recall Drive trash, history, previous downloads or AI ingestion. Drive controls cloud upload timing and hidden folder support.

## Tests

Run from the extracted project directory. The filesystem tests use temporary folders and mocked selection. The Linux desktop test is skipped unless an Obsidian executable is supplied.

```sh
python3 -B -S -m unittest discover -s tests -v
```

On Linux with Xvfb and an official Obsidian distribution containing the adjacent `obsidian-cli` binary, run the full suite using

```sh
OBSIDIAN_BIN=/absolute/path/to/obsidian xvfb-run -a python3 -B -S -m unittest discover -s tests -v
```

The desktop test creates a separate home, profile and temporary copy of the synthetic vault. It checks the selected vault path before issuing test edits. It exercises preview, exact bytes, watch mode, revocation, duplicate names, moves and empty selection. Only for an isolated test container lacking Chromium sandbox support, `OBSIDIAN_TEST_NO_SANDBOX=1` disables the Electron sandbox for the disposable test process. Keep that variable unset for normal use.
