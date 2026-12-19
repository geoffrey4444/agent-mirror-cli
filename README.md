# Agent Mirror

Copy approved notes and their directly embedded media to a dedicated folder, such as a Google Drive for desktop folder. The vault stays the source of truth. Obsidian Bases selects notes and resolves embeds. Python handles the local files.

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

1. Keep the scripts together outside your vault. Copy **only `Agent-Mirror.base`** into the vault root. Use the copy from the top level of the extracted project. Keep the supplied view name, filters and columns intact.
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

Keep Obsidian, Drive and the terminal process running for continuous updates. Use one writer. The script does not configure sharing. Make sure the intended account can see the mirror and has no access to the original vault.

## What is shared

- The [Base](Agent-Mirror.base) requires Markdown, the exact property name and a true Boolean. Python also checks the saved checkbox line to guard against stale results. Use standard top-level checkbox lines. Quoted values, aliases, inline YAML maps, multiline values and missing or false properties are skipped.
- An approved note is copied byte for byte, including private note titles mentioned in links, frontmatter and comments. Embedded Markdown stays a reference. A second note qualifies only through its own checkbox.
- Only direct local embeds identified by `file.embeds` qualify. The Base supplies the original link and resolved path. Python drops ambiguous short names and checks file signatures against [the supported formats](media.py). Use a full vault path or explicit relative path to resolve an ambiguity. No external downloads. Attachments are shared whole, including all PDF pages and metadata. Signature checks do not sanitize content.
- The script enumerates real folders and filenames for empty folders and duplicate detection. This includes hidden folder names such as `.obsidian/plugins`. Files in hidden directories and dotfiles stay out. Keep settings and trash in their usual hidden locations. Linked directories are skipped. Linked files are skipped or rejected.
- Removing the last approved embed removes the mirrored attachment. Deleting, moving or unchecking a note updates its mirror on the next successful run. Unknown files are left alone. Managed destination edits can be overwritten. An empty valid selection removes all managed files.
- Local ownership records and successful change logs are in `~/.agent-mirror-cli/`, keyed by the two absolute paths. Keep those records. Moving folders or losing state may require a new empty destination. Old copies remain wherever you left them.

## Troubleshooting and limits

If the CLI can't find the vault, open it in Obsidian, verify its folder name is unique, and check `obsidian vault="My Vault" vault info=path`. To inspect selection alone, run `obsidian vault="My Vault" base:query path=Agent-Mirror.base view=Mirror format=json`. The preview also applies the file checks.

A failed query, disconnected volume or incomplete run may leave stale copies. Fix the reported problem and retry. Watch mode retries after the interval. Sync is one-way and file by file, without a whole-vault transaction. Use trusted local folders. Removing a copy cannot recall Drive trash, history, previous downloads or AI ingestion. Drive controls cloud upload timing and hidden folder support.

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
