"""Mirror notes selected by Obsidian Bases and import the destination's AgentInbox."""

import argparse
import filecmp
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections import defaultdict
from pathlib import Path

from links import inbox_targets, key, unambiguous
from media import EXTENSIONS, matches_signature, valid_media
from writes import append_log, checked, contains, make_directory, remove_from_mirror, write_file

BASE = "Agent-Mirror.base"
INBOX = Path("AgentInbox")
DEFAULT_ATTACHMENTS = "zzAttachments"
LOG_TAG = "com.geoffrey4444.obsidian-mirror"


def system_log(message):
    """Report aggregate sync status to the macOS system log, not a new file."""
    if sys.platform != "darwin":
        return
    try:
        subprocess.check_call(
            ["/usr/bin/logger", "-t", LOG_TAG, "-p", "user.notice", f"{LOG_TAG}: {message}"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        # Logging must not prevent a sync or turn a successful sync into a failure.
        print("Could not write mirror status to the system log", file=sys.stderr)


def query(cli, vault):
    cli = shutil.which(cli) or cli  # Also find the Windows .com launcher.

    def run(*args):
        # Obsidian can dispatch queued requests before registering the vault command.
        retries = 2 if args == ("vault", "info=path") else 0
        for attempt in range(retries + 1):
            result = subprocess.run(
                [cli, f"vault={vault.name}", *args], capture_output=True,
                encoding="utf-8", timeout=90, check=True,
            )
            text = result.stdout.strip()
            if attempt == retries or not text.startswith('Error: Command "vault" not found.'):
                break
            time.sleep(0.25)
        if not text or text.startswith("Error:"):  # CLI errors sometimes exit with 0
            raise ValueError(text or result.stderr or "No response from Obsidian")
        return text

    if Path(run("vault", "info=path")).resolve() != vault:
        raise ValueError("Obsidian selected a different vault. Check its name and path.")
    rows = json.loads(run("base:query", f"path={BASE}", "view=Mirror", "format=json"))
    fields = {"path", "approved", "modified", "bytes", "attachments"}
    if not isinstance(rows, list) or any(
        not isinstance(row, dict) or not fields <= row.keys() or row["approved"] != "true"
        or not isinstance(row["path"], str) or not isinstance(row["attachments"], (str, type(None)))
        or not str(row["bytes"]).isdigit() or not str(row["modified"]).isdigit()
        for row in rows
    ):
        raise ValueError("Unexpected Base output. Check the supplied Mirror view.")
    return rows


def inventory(root):
    """Collect real folder names, including empty and hidden folders. Never follow links."""
    def fail(error):
        raise error

    folders, files = set(), set()
    for directory, dirs, names in os.walk(root, onerror=fail):
        folder = Path(directory)
        dirs[:] = [d for d in dirs if (folder / d).resolve() == folder / d]
        rel = folder.relative_to(root)
        folders.update(rel / d for d in dirs)
        in_inbox = rel.is_relative_to(INBOX)
        if not in_inbox and any(part.startswith(".") for part in rel.parts):
            continue
        for name in names:
            path = folder / name
            if (in_inbox or not name.startswith(".")) and not path.is_symlink() and path.is_file():
                files.add(rel / name)
    return folders, files


def require_import_path(path, agent_media, *, directory=False):
    """Enforce the vault write boundary independently of selection and saved state."""
    if not path.anchor and ".." not in path.parts:
        for allowed in (INBOX, agent_media):
            if path.parts[:len(allowed.parts)] == allowed.parts and (directory or path != allowed):
                return
    raise ValueError(f"Refusing vault write outside AgentInbox or {agent_media}: {path}")


def direct_checkbox(data):
    # Bases supplies the typed value. Require a literal checkbox in these saved
    # bytes as well, in case the index is stale or the value was a YAML alias.
    header = re.match(rb"(?:\xef\xbb\xbf)?---[ \t]*\r?\n(.*?)^---[ \t]*\r?$", data, re.M | re.S)
    if not header:
        return False
    flags = re.findall(rb"""^["']?agent-visible["']?[ \t]*:([^\n]*)""", header[1], re.M)
    return len(flags) == 1 and bool(re.fullmatch(
        rb"[ \t]*(?:true|True|TRUE)(?:[ \t]+#.*)?[ \t]*\r?", flags[0]
    ))


def by_filename(files):
    by_name = defaultdict(list)
    for path in files:
        by_name[key(path.name)].append(path)
    return by_name


def inbox_note(path):
    return INBOX in path.parents and path.suffix.lower() == ".md"


def note_id(info):
    # A rename preserves the file ID. Guard against reused IDs with creation time,
    # or conservatively require an unchanged mtime on filesystems without it.
    stamp = getattr(info, "st_birthtime", info.st_mtime_ns)
    return f"{info.st_dev}:{info.st_ino}:{stamp}"


def checksum(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def inbox_history(vault, paths):
    """Record successful imports separately from files owned by the outbound mirror."""
    history = {}
    for path in paths:
        if inbox_note(path):
            source = checked(vault, path)
            history[str(path)] = {"source": note_id(source.stat()), "sha256": checksum(source)}
    return history


def moved_notes(vault, out, files, current_files, history):
    # Use only inventoried paths for disk operations. A missing file alone is not a move.
    missing = {}
    for path in current_files - files:
        if not inbox_note(path) or str(path) not in history:
            continue
        previous = history[str(path)]
        if not checked(vault, path).exists() and checksum(checked(out, path)) == previous["sha256"]:
            missing[previous["source"]] = path
    if not missing:
        return {}

    # Only inspect metadata outside the inbox. Never open private notes to look for matches.
    moved = {}
    for path in files:
        if path.suffix.lower() != ".md" or INBOX in path.parents:
            continue
        info = (vault / path).lstat()
        original = missing.get(note_id(info))
        if original and info.st_ino and info.st_nlink == 1:
            checked(vault, path)
            moved[original] = path
    return moved


def remove_filed_note(vault, out, original, filed, previous):
    # Recheck both sides after other copies. Never delete a newer destination edit.
    if not inbox_note(original) or INBOX in filed.parents or filed.suffix.lower() != ".md":
        raise ValueError(f"Invalid inbox move: {original}")
    destination = checked(out, original)
    expected = destination.stat()
    if (checked(vault, original).exists()
            or note_id(checked(vault, filed).stat()) != previous["source"]
            or checksum(destination) != previous["sha256"]):
        raise ValueError(f"Inbox move changed during sync. Retry: {original}")
    remove_from_mirror(out, original, expected=expected)


def select(vault, rows, files, incoming):
    # Look up CLI paths in the inventory. Never interpret a link as a disk path.
    available = {key(p): p for p in files}
    by_name = by_filename(files)

    notes, owners = {}, defaultdict(set)
    for row in rows:
        note = available.get(key(row["path"]))
        if not note or note.suffix.lower() != ".md":
            raise ValueError("Base returned a missing or unsafe note path")
        # A destination-supplied checkbox must never authorize a vault export.
        if incoming(note):
            continue
        src = checked(vault, note)
        info = src.stat()
        if info.st_size != int(row["bytes"]) or abs(info.st_mtime * 1000 - int(row["modified"])) > 1:
            raise ValueError(f"Obsidian has not finished indexing {note}. Retry shortly.")
        data = src.read_bytes()
        if not direct_checkbox(data):
            print(f"Skip {note}: no direct checkbox in saved frontmatter", file=sys.stderr)
            continue
        notes[note] = data
        for entry in (row["attachments"] or "").splitlines():
            reference, name = entry.split("\t")
            path = available.get(key(name))
            if not path or incoming(path) or path.suffix[1:].lower() not in EXTENSIONS:
                print(f"Skip missing or unsupported attachment: {name}", file=sys.stderr)
            elif not unambiguous(reference, path, note, by_name[key(path.name)]):
                print(f"Skip ambiguous embed in {note}: {reference}", file=sys.stderr)
            elif not valid_media(checked(vault, path)):
                print(f"Skip unrecognized media: {name}", file=sys.stderr)
            else:
                owners[path].add(note)
    return notes, owners


def select_inbox(out, dirs, files, agent_media):
    """Only inbox Markdown can authorize a file outside the inbox."""
    notes, owners = {}, defaultdict(set)
    if INBOX not in dirs:
        return set(), set(), notes, owners
    folders = {p for p in dirs if p.is_relative_to(INBOX)}
    contents = {p for p in files if INBOX in p.parents}
    if agent_media not in dirs:
        return folders, contents, notes, owners

    by_name = by_filename(files)
    for note in contents:
        if note.suffix.lower() != ".md":
            continue
        data = checked(out, note).read_bytes()
        notes[note] = data
        for path in inbox_targets(note, data, by_name):
            if agent_media not in path.parents or path.suffix[1:].lower() not in EXTENSIONS:
                continue
            if path not in owners and not valid_media(checked(out, path)):
                print(f"Skip unrecognized inbox media: {path}", file=sys.stderr)
                continue
            owners[path].add(note)
            folders.update(parent for parent in path.parents if parent.is_relative_to(agent_media))
    return folders, contents | owners.keys(), notes, owners


def publish(source_root, target_root, path, notes, owners, replace=False, *, import_media=None):
    importing = import_media is not None
    if importing:
        require_import_path(path, import_media)
        if import_media in path.parents and (
            not owners.get(path) or path.suffix[1:].lower() not in EXTENSIONS
            or any(INBOX not in note.parents for note in owners[path])
        ):
            raise ValueError(f"No inbox note authorizes this media: {path}")
    # A changed note must be selected again before it can authorize any copy.
    sources = owners.get(path, [path] if path in notes else [])
    if sources:
        if not any(checked(source_root, n).read_bytes() == notes[n] for n in sources):
            raise ValueError(f"Approval changed during sync. Retry: {path}")
    elif not (importing and INBOX in path.parents):
        raise ValueError(f"No note authorizes copying {path}")
    src = checked(source_root, path)
    with src.open("rb") as source:
        before = os.fstat(source.fileno())
        if path in owners:
            if not matches_signature(source, path.suffix[1:].lower()):
                raise ValueError(f"Attachment changed during sync: {path}")
            source.seek(0)
        with write_file(target_root, path, replace=importing or replace,
                        mode=0o600 if importing else 0o666) as output:
            if path in notes:
                output.write(notes[path])
            else:
                shutil.copyfileobj(source, output, 1024 * 1024)
                if os.fstat(source.fileno()).st_mtime_ns != before.st_mtime_ns:
                    raise ValueError(f"File changed during copy: {path}")


def check_initial_destination(out, agent_media):
    """Allow pre-filled inboxes, but never adopt an existing outbound mirror."""
    metadata = {".DS_Store", "Thumbs.db", "desktop.ini"}
    for entry in out.iterdir():
        if entry.name in metadata:
            continue
        if entry.name == INBOX.name and checked(out, INBOX).is_dir():
            continue
        if entry.name == agent_media.parent.name and checked(out, agent_media).is_dir():
            if all(p.name in metadata or p.name == agent_media.name for p in entry.iterdir()):
                continue
        raise ValueError("Choose an empty folder or one containing only incoming trees for the first sync.")


def sync(vault, out, *, cli="obsidian", apply=False, attachments_folder=DEFAULT_ATTACHMENTS):
    if apply:
        system_log("Sync started")
    if (not attachments_folder or attachments_folder.startswith(".")
            or any(c in attachments_folder for c in "/\\:")
            or key(attachments_folder) == key(INBOX)):
        raise ValueError("Use a single visible top-level attachments folder outside AgentInbox.")
    agent_media = Path(attachments_folder) / "AgentMedia"

    def incoming(path):
        return path.is_relative_to(INBOX) or path.is_relative_to(agent_media)

    vault, out = Path(vault).expanduser(), Path(out).expanduser()
    state_dir = Path.home().resolve() / ".agent-mirror-cli"
    if any(p.is_symlink() for p in (vault, out, state_dir)):
        raise ValueError("Use real directories, not symlinks.")
    vault, out = vault.resolve(strict=True), out.resolve(strict=True)
    if not vault.is_dir() or not out.is_dir():
        raise ValueError("Both paths must be directories.")
    for a, b in [(vault, out), (vault, state_dir), (out, state_dir)]:
        if contains(a, b) or contains(b, a):
            raise ValueError("Vault, destination and local state must be separate.")
    if not checked(vault, BASE).is_file():
        raise ValueError(f"Put {BASE} at the root of the vault first.")

    # Keep ownership records outside both folders. Only incoming trees can predate them.
    identity = hashlib.sha256(f"{vault}\0{out}".encode()).hexdigest()
    state = checked(state_dir, identity + ".json")
    log_path = Path(identity + ".log")
    checked(state_dir, log_path)
    if state.exists():
        saved = json.loads(state.read_text(encoding="utf-8"))
        if not isinstance(saved, dict) or not all(
            isinstance(saved.get(k), list) and all(isinstance(p, str) for p in saved[k])
            for k in ("files", "folders")
        ):
            raise ValueError("Invalid local ownership record")
    else:
        check_initial_destination(out, agent_media)
        saved = {"files": [], "folders": []}
    old_files, old_dirs = set(map(Path, saved["files"])), set(map(Path, saved["folders"]))
    history = saved.get("inbox", {})
    if not isinstance(history, dict) or not all(
        isinstance(item, dict) and isinstance(item.get("source"), str)
        and isinstance(item.get("sha256"), str) for item in history.values()
    ):
        raise ValueError("Invalid local inbox record")

    rows = query(cli, vault)
    folders, files = inventory(vault)
    current_dirs, current_files = inventory(out)
    moved = moved_notes(vault, out, files, current_files, history)
    inbox_dirs, inbox_files, inbox_notes, inbox_owners = select_inbox(
        out, current_dirs, current_files - moved.keys(), agent_media
    )
    for path in inbox_dirs:
        require_import_path(path, agent_media, directory=True)
    for path in inbox_files:
        require_import_path(path, agent_media)
    if inbox_owners and not checked(vault, agent_media.parent).is_dir():
        raise ValueError(f"Missing vault attachments folder: {agent_media.parent}. "
                         "Create it or specify an existing --attachments-folder.")
    # Preserve original spelling across inventories even on case-insensitive WindowsPath.
    combined = {str(p) for paths in (folders, files, inbox_dirs, inbox_files) for p in paths}
    if len({key(p) for p in combined}) != len(combined):
        raise ValueError("Conflicting case or Unicode filenames. Resolve before syncing.")
    if (inbox_dirs & files) or (inbox_files & folders):
        raise ValueError("An incoming file or folder conflicts with a different type in the vault.")
    make_in_vault = sorted(inbox_dirs - folders)
    for path in make_in_vault:
        checked(vault, path)
    import_files = []
    for path in sorted(inbox_files):
        src, dst = checked(out, path), checked(vault, path)
        if dst.exists() and not dst.is_file():
            raise ValueError(f"Refusing to replace a non-file: {path}")
        if path not in files or not filecmp.cmp(src, dst, shallow=False):
            import_files.append(path)

    notes, owners = select(vault, rows, files, incoming)
    wanted = notes.keys() | owners.keys()
    # Neither the outbound journal nor its cleanup owns destination-supplied paths.
    folders = {p for p in folders if not incoming(p)}
    has_media_dir = agent_media in current_dirs
    current_dirs = {p for p in current_dirs if not incoming(p)}
    current_files = {p for p in current_files if not incoming(p)}
    unknown = (current_files - old_files) | (current_dirs - old_dirs)
    if has_media_dir:
        unknown.discard(agent_media.parent)
    if unknown & (wanted | folders):
        raise ValueError("A mirror path conflicts with an unmanaged file or folder.")
    for path in sorted(unknown):
        print(f"Unmanaged path left alone: {path}", file=sys.stderr)

    remove = sorted((old_files & current_files) - wanted)
    prune = sorted((old_dirs & current_dirs) - folders, reverse=True)
    create = sorted(folders - current_dirs)
    copy = sorted(
        p for p in wanted
        if p not in current_files or not filecmp.cmp(checked(vault, p), checked(out, p), shallow=False)
    )
    actions = [("Remove", remove), ("Prune", prune), ("Make", create), ("Copy", copy),
               ("Vault+", make_in_vault), ("Import", import_files), ("Remove", sorted(moved))]
    lines = [f"  {action:6} {path}" for action, paths in actions for path in paths]
    mode = "Sync" if apply else "Preview"
    print(f"{mode}: {len(notes)} notes, {len(owners)} attachments, {len(folders)} folders")
    for line in lines:
        print(line)
    if not apply:
        return

    def remember(paths, dirs, inbox):
        record = {"files": sorted(map(str, paths)), "folders": sorted(map(str, dirs)), "inbox": inbox}
        with write_file(state_dir, Path(state.name), replace=True) as output:
            output.write(json.dumps(record).encode("utf-8"))

    # Journal planned paths first so the next run can recover after interruption.
    state_dir.mkdir(mode=0o700, exist_ok=True)
    if lines:
        remember(old_files | wanted, old_dirs | folders, history)
    for path in remove:
        remove_from_mirror(out, path)
    for path in prune:
        remove_from_mirror(out, path, directory=True)
    for path in create:
        make_directory(out, path)
    for path in copy:
        publish(vault, out, path, notes, owners, path in current_files)
    for path in make_in_vault:
        require_import_path(path, agent_media, directory=True)
        make_directory(vault, path)
    for path in import_files:
        publish(out, vault, path, inbox_notes, inbox_owners, import_media=agent_media)
    for path, filed in sorted(moved.items()):
        remove_filed_note(vault, out, path, filed, history[str(path)])
    synced = inbox_history(vault, inbox_files)
    if lines or old_files != wanted or old_dirs != folders or history != synced or not state.exists():
        remember(wanted, folders, synced)
    if lines:
        append_log(state_dir, log_path, "\n".join([time.strftime("%Y-%m-%d %H:%M:%S"), *lines]) + "\n")
    system_log(f"Sync completed: {len(copy) + len(import_files)} of "
               f"{len(wanted) + len(inbox_files)} files new or updated "
               f"({len(copy)}/{len(wanted)} mirrored, {len(import_files)}/{len(inbox_files)} imported)")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("vault", type=Path, help="absolute or relative path to the vault")
    parser.add_argument("destination", type=Path, help="dedicated mirror folder")
    parser.add_argument("--cli", default="obsidian", help="path to the Obsidian CLI")
    parser.add_argument("--attachments-folder", default=DEFAULT_ATTACHMENTS,
                        help="vault root folder containing AgentMedia (default: %(default)s)")
    parser.add_argument("--apply", action="store_true", help="write changes (default: preview)")
    parser.add_argument("--watch", type=int, metavar="SECONDS", help="repeat while running")
    args = parser.parse_args()
    if args.watch is not None and (args.watch < 1 or not args.apply):
        parser.error("--watch needs --apply and a positive interval")
    try:
        while True:
            try:
                sync(args.vault, args.destination, cli=args.cli, apply=args.apply,
                     attachments_folder=args.attachments_folder)
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                if args.apply:
                    system_log("Sync incomplete")
                print(f"Mirror incomplete: {error}", file=sys.stderr)
                if not args.watch:
                    return 1
            if not args.watch:
                return 0
            sys.stdout.flush()
            time.sleep(args.watch)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
