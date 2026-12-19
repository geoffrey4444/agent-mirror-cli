"""Preview or apply a one-way mirror selected by Obsidian Bases."""

import argparse
import filecmp
import hashlib
import json
import os
import posixpath
import re
import shutil
import subprocess
import sys
import time
import unicodedata
from collections import defaultdict
from pathlib import Path

from media import EXTENSIONS, matches_signature, valid_media

BASE = "Agent-Mirror.base"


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


def key(path):
    return unicodedata.normalize("NFC", str(path).replace(os.sep, "/")).casefold()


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
        if any(part.startswith(".") for part in rel.parts):
            continue
        for name in names:
            path = folder / name
            if not name.startswith(".") and not path.is_symlink() and path.is_file():
                files.add(rel / name)
    return folders, files


def checked(root, path):
    """Only paths from the filesystem inventory reach this point."""
    full = root / path
    if not full.is_relative_to(root) or full.resolve() != full:
        raise ValueError(f"Refusing unsafe path: {full}")
    if full.is_file() and full.stat().st_nlink > 1:
        raise ValueError(f"Refusing linked path: {full}")
    return full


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


def unambiguous(reference, target, note, candidates):
    # Bases emits [[original link|display text]] alongside the resolved path.
    if not reference.startswith("[[") or not reference.endswith("]]"):
        return False
    link = reference[2:-2].split("|", 1)[0].split("#", 1)[0]
    if link.startswith(("./", "../")):
        return key(posixpath.normpath(posixpath.join(note.parent.as_posix(), link))) == key(target)
    if link.startswith("/"):
        return key(link[1:]) == key(target)
    matches = [p for p in candidates if ("/" + key(p)).endswith("/" + key(link))]
    return matches == [target]


def select(vault, rows, files):
    # Look up CLI paths in the inventory. Never interpret a link as a disk path.
    available = {key(p): p for p in files}
    by_name = defaultdict(list)
    for path in files:
        by_name[key(path.name)].append(path)

    notes, owners = {}, defaultdict(set)
    for row in rows:
        note = available.get(key(row["path"]))
        if not note or note.suffix.lower() != ".md":
            raise ValueError("Base returned a missing or unsafe note path")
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
            if not path or path.suffix[1:].lower() not in EXTENSIONS:
                print(f"Skip missing or unsupported attachment: {name}", file=sys.stderr)
            elif not unambiguous(reference, path, note, by_name[key(path.name)]):
                print(f"Skip ambiguous embed in {note}: {reference}", file=sys.stderr)
            elif not valid_media(checked(vault, path)):
                print(f"Skip unrecognized media: {name}", file=sys.stderr)
            else:
                owners[path].add(note)
    return notes, owners


def publish(vault, out, path, notes, owners, replace):
    # A changed note must be selected again before it can authorize any copy.
    sources = owners[path] if path in owners else [path]
    if not any(checked(vault, n).read_bytes() == notes[n] for n in sources):
        raise ValueError(f"Approval changed during sync. Retry: {path}")
    src, dst = checked(vault, path), checked(out, path)
    with src.open("rb") as source:
        before = os.fstat(source.fileno())
        if path in owners:
            if not matches_signature(source, path.suffix[1:].lower()):
                raise ValueError(f"Attachment changed during sync: {path}")
            source.seek(0)
        if replace:
            dst.unlink()
        output = dst.open("xb")
        try:
            with output:
                if path in notes:
                    output.write(notes[path])
                else:
                    shutil.copyfileobj(source, output, 1024 * 1024)
                    if os.fstat(source.fileno()).st_mtime_ns != before.st_mtime_ns:
                        raise ValueError(f"Attachment changed during copy: {path}")
        except BaseException:
            checked(out, path).unlink(missing_ok=True)
            raise


def sync(vault, out, *, cli="obsidian", apply=False):
    vault, out = Path(vault).expanduser(), Path(out).expanduser()
    state_dir = Path.home().resolve() / ".agent-mirror-cli"
    if any(p.is_symlink() for p in (vault, out, state_dir)):
        raise ValueError("Use real directories, not symlinks.")
    vault, out = vault.resolve(strict=True), out.resolve(strict=True)
    if not vault.is_dir() or not out.is_dir():
        raise ValueError("Both paths must be directories.")
    for a, b in [(vault, out), (vault, state_dir), (out, state_dir)]:
        if a.is_relative_to(b) or b.is_relative_to(a):
            raise ValueError("Vault, destination and local state must be separate.")
    if not checked(vault, BASE).is_file():
        raise ValueError(f"Put {BASE} at the root of the vault first.")

    # Keep ownership records outside both folders. Never adopt a populated mirror.
    identity = hashlib.sha256(f"{vault}\0{out}".encode()).hexdigest()
    state = state_dir / (identity + ".json")
    if state.exists():
        saved = json.loads(state.read_text(encoding="utf-8"))
        if not isinstance(saved, dict) or not all(
            isinstance(saved.get(k), list) and all(isinstance(p, str) for p in saved[k])
            for k in ("files", "folders")
        ):
            raise ValueError("Invalid local ownership record")
    else:
        if any(p.name not in {".DS_Store", "Thumbs.db", "desktop.ini"} for p in out.iterdir()):
            raise ValueError("Choose a dedicated empty folder for the first sync.")
        saved = {"files": [], "folders": []}
    old_files, old_dirs = set(map(Path, saved["files"])), set(map(Path, saved["folders"]))

    rows = query(cli, vault)
    folders, files = inventory(vault)
    if len({key(p) for p in folders | files}) != len(folders | files):
        raise ValueError("Conflicting case or Unicode filenames. Resolve before syncing.")
    notes, owners = select(vault, rows, files)
    wanted = notes.keys() | owners.keys()
    current_dirs, current_files = inventory(out)
    unknown = (current_files - old_files) | (current_dirs - old_dirs)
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
    actions = [("Remove", remove), ("Prune", prune), ("Make", create), ("Copy", copy)]
    lines = [f"  {action:6} {path}" for action, paths in actions for path in paths]
    mode = "Sync" if apply else "Preview"
    print(f"{mode}: {len(notes)} notes, {len(owners)} attachments, {len(folders)} folders")
    for line in lines:
        print(line)
    if not apply:
        return

    def remember(paths, dirs):
        record = {"files": sorted(map(str, paths)), "folders": sorted(map(str, dirs))}
        temp = state.with_suffix(".tmp")
        temp.write_text(json.dumps(record), encoding="utf-8")
        temp.replace(state)

    # Journal planned paths first so the next run can recover after interruption.
    state_dir.mkdir(mode=0o700, exist_ok=True)
    if not lines and old_files == wanted and old_dirs == folders and state.exists():
        return
    remember(old_files | wanted, old_dirs | folders)
    for path in remove:
        checked(out, path).unlink()
    for path in prune:
        folder = checked(out, path)
        if not any(folder.iterdir()):
            folder.rmdir()
    for path in create:
        checked(out, path).mkdir()
    for path in copy:
        publish(vault, out, path, notes, owners, path in current_files)
    remember(wanted, folders)
    if lines:
        with state.with_suffix(".log").open("a", encoding="utf-8") as log:
            print(time.strftime("%Y-%m-%d %H:%M:%S"), *lines, sep="\n", file=log)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("vault", type=Path, help="absolute or relative path to the vault")
    parser.add_argument("destination", type=Path, help="dedicated, initially empty folder")
    parser.add_argument("--cli", default="obsidian", help="path to the Obsidian CLI")
    parser.add_argument("--apply", action="store_true", help="write changes (default: preview)")
    parser.add_argument("--watch", type=int, metavar="SECONDS", help="repeat while running")
    args = parser.parse_args()
    if args.watch is not None and (args.watch < 1 or not args.apply):
        parser.error("--watch needs --apply and a positive interval")
    try:
        while True:
            try:
                sync(args.vault, args.destination, cli=args.cli, apply=args.apply)
            except (OSError, ValueError, subprocess.SubprocessError) as error:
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
