"""Resolve explicit host grants only, and inspect the same bytes we hashed."""

import json
import os
import stat
import subprocess
import sys
from hashlib import sha256
from pathlib import Path

from .fields import Document

MAX_FILE = 8 << 20
READER_TIMEOUT = 5


def _read_file(path):
    if sys.platform == "win32":
        from ._windows import read_granted

        return read_granted(path, MAX_FILE)
    # Use a directory FD for each component to avoid following symlinks.
    parts = Path(path).parts
    if not parts or ".." in parts or not hasattr(os, "O_NOFOLLOW"):
        raise OSError
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    folder = os.open(".", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for name in parts[:-1]:
            child = os.open(name, flags | os.O_DIRECTORY, dir_fd=folder)
            os.close(folder)
            folder = child
        fd = os.open(parts[-1], flags, dir_fd=folder)
    finally:
        os.close(folder)
    with os.fdopen(fd, "rb") as f:
        metadata = os.fstat(fd)
        if not stat.S_ISREG(metadata.st_mode):
            raise OSError
        if metadata.st_size > MAX_FILE:
            return None
        data = f.read(MAX_FILE + 1)
        return data if len(data) <= MAX_FILE else None


def extract_binary(fmt, data, layout=None):
    try:
        if sys.platform == "win32":
            try:
                from . import _wsl

                raw = _wsl.run(fmt, data, layout)
            except (ImportError, OSError, ValueError):
                return Document(error="isolation-unavailable")
        elif sys.platform == "linux":
            proc = subprocess.run(
                [sys.executable, "-I", "-B", Path(__file__).with_name("_reader.py"), fmt, layout or ""],
                input=data,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=READER_TIMEOUT,
                check=False,
                env={},
                cwd="/",
            )
            if proc.returncode:
                return Document(error="reader-failed")
            raw = proc.stdout
        else:
            return Document(error="isolation-unavailable")
        if len(raw) > 2 << 20:
            return Document(error="reader-failed")
        result = json.loads(raw)
        if not isinstance(result, dict):
            return Document(error="reader-failed")
        if "error" in result:
            return Document(error=result["error"])
        return Document.extracted(result)
    except subprocess.TimeoutExpired:
        return Document(error="reader-timeout")
    except (ValueError, TypeError, KeyError, OSError):
        return Document(error="reader-failed")


def load_document(doc, grants, layout=None):
    if "text" in doc:
        data = doc["text"].encode()
    else:
        if doc["inputRef"] not in grants:
            return Document(error="reader-unavailable")
        try:
            data = _read_file(grants[doc["inputRef"]])
        except OSError:
            return Document(error="input-unavailable")
        if data is None:
            return Document(error="file-limit")
        if sha256(data).hexdigest() != doc["sourceSha256"]:
            return Document(error="source-changed")
    if doc["format"] in ("text", "markdown"):
        try:
            return Document.markdown(data)
        except UnicodeDecodeError:
            return Document(error="invalid-encoding")
    return extract_binary(doc["format"], data, layout)
