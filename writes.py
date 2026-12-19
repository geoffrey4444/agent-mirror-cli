"""Filesystem operations for checked paths under a single, separate root."""

import os
import secrets
import stat
from contextlib import contextmanager
from pathlib import Path


def checked(root, path):
    path = Path(path)
    full = root / path
    if (path.anchor or not path.parts or ".." in path.parts or not full.is_relative_to(root)
            or full.resolve() != full or full.is_symlink()):
        raise ValueError(f"Refusing unsafe path: {full}")
    if full.is_file() and full.stat().st_nlink > 1:
        raise ValueError(f"Refusing linked path: {full}")
    return full


def contains(root, other):
    # Lexical comparisons alone can miss aliases on case-insensitive volumes.
    return other.is_relative_to(root) or (root.exists() and any(
        p.exists() and root.samefile(p) for p in (other, *other.parents)
    ))


@contextmanager
def entry(root, path):
    """On POSIX pin the parent for the whole operation, including failure cleanup."""
    full = checked(root, path)
    if os.name != "posix":
        # Windows does not support directory-relative file descriptors.
        yield None, full
        return
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(root, flags)
    try:
        for part in path.parent.parts:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd, Path(path.name)
    finally:
        os.close(fd)


def make_directory(root, path):
    with entry(root, path) as (fd, name):
        os.mkdir(name, dir_fd=fd)


def remove_from_mirror(out, path, *, directory=False, expected=None):
    with entry(out, path) as (fd, name):
        if directory:
            if not any((out / path).iterdir()):
                os.rmdir(name, dir_fd=fd)
        else:
            if expected is not None:
                # The destination may have been replaced while its contents were checked.
                current = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if (not os.path.samestat(expected, current) or current.st_nlink != 1
                        or current.st_mtime_ns != expected.st_mtime_ns
                        or current.st_ctime_ns != expected.st_ctime_ns or current.st_size != expected.st_size):
                    raise ValueError(f"Destination changed before removal. Retry: {path}")
            os.unlink(name, dir_fd=fd)


@contextmanager
def write_file(root, path, *, replace, mode=0o600):
    """Never truncate an existing file. Stage replacements beside their target."""
    with entry(root, path) as (fd, name):
        staged = name.with_name(".agent-" + secrets.token_hex(16)) if replace else name
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        output = os.open(staged, flags, mode, dir_fd=fd)
        try:
            with os.fdopen(output, "wb") as stream:
                yield stream
            if replace:
                target = checked(root, path)
                if fd is not None and not os.path.samestat(os.fstat(fd), target.parent.stat()):
                    raise ValueError(f"Parent directory changed during copy: {target}")
                os.replace(staged, name, src_dir_fd=fd, dst_dir_fd=fd)
        except BaseException:
            if fd is None:
                checked(root, path.with_name(staged.name))
            try:
                os.unlink(staged, dir_fd=fd)
            except FileNotFoundError:
                pass
            raise


def append_log(root, path, text):
    with entry(root, path) as (fd, name):
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(name, flags, 0o600, dir_fd=fd), "a", encoding="utf-8") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError(f"Refusing unsafe log: {path}")
            stream.write(text)
