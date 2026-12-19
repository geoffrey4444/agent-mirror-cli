"""Resolve direct links against inventoried filenames, never against the filesystem."""

import os
import posixpath
import re
import unicodedata
from urllib.parse import unquote


def key(path):
    return unicodedata.normalize("NFC", str(path).replace(os.sep, "/")).casefold()


def resolve(link, note, candidates):
    if link.startswith(("./", "../")):
        path = posixpath.normpath(posixpath.join(note.parent.as_posix(), link))
        matches = [p for p in candidates if key(p) == key(path)]
    elif link.startswith("/"):
        matches = [p for p in candidates if key(p) == key(link[1:])]
    else:
        matches = [p for p in candidates if ("/" + key(p)).endswith("/" + key(link))]
    return matches[0] if len(matches) == 1 else None


def unambiguous(reference, target, note, candidates):
    # Bases emits [[original link|display text]] alongside the resolved path.
    if not reference.startswith("[[") or not reference.endswith("]]"):
        return False
    link = reference[2:-2].split("|", 1)[0].split("#", 1)[0]
    return resolve(link, note, candidates) == target


# The destination is a plain folder, so there is no Obsidian index for incoming notes.
LINK = re.compile(
    r"(?<!\\)(?:\[\[(?P<wiki>[^\[\]\n]+)\]\]"
    r"|\[[^\[\]\n]*\]\([ \t]*(?:<(?P<angle>[^>\n]+)>"
    r"|(?P<url>(?:[^()\s]|\([^()\n]*\))+))"
    r"""(?:[ \t]+(?:"[^"\n]*"|'[^'\n]*'))?[ \t]*\))"""
)


def inbox_targets(note, data, by_name):
    """Resolve local wikilinks and inline Markdown links, with or without an embed marker."""
    text = data.decode("utf-8-sig", errors="replace")
    text = re.sub(r"(?ms)^ {0,3}(`{3,}|~{3,})[^\n]*\n.*?(?:^ {0,3}\1[^\n]*$|\Z)", "", text)
    text = re.sub(r"(?s)<!--.*?(?:-->|\Z)|%%.*?(?:%%|\Z)|(`+)[^`]*?\1", "", text)
    for match in LINK.finditer(text):
        link = match["wiki"] or match["angle"] or match["url"]
        if match["wiki"]:
            link = link.split("|", 1)[0]
        link = unquote(link.split("#", 1)[0].split("?", 1)[0].strip())
        if not link or link.startswith("//") or ":" in link or "\\" in link:
            continue
        path = resolve(link, note, by_name.get(key(posixpath.basename(link)), ()))
        if path is not None:
            yield path
