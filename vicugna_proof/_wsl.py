"""Run the Linux reader in WSL2 without sharing file paths or installing guest code."""

import io
import subprocess
import sys
import threading
import zipfile
from hashlib import sha256
from importlib.metadata import distribution
from pathlib import Path

from ._windows import system_directory

# Hash the pure Python sources from each pinned wheel in POSIX path order.
# The Windows host's installed Proof package supplies its own worker source.
_PACKAGES = {
    "defusedxml": ("0.7.1", "b1e6ba6342afc7866fdf0c1deb1acc8de4142f6b09c9cd6bd9546b2f2d8c4aad"),
    "pypdf": ("6.21.4", "409df9adea47e407f5a06052eb804c18030727b907f7e68e90e9ace64a0ea0c4"),
}


def _bundle():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("__main__.py", Path(__file__).with_name("_reader.py").read_bytes())
        for name, (version, expected) in _PACKAGES.items():
            package = distribution(name)
            if package.version != version:
                raise ValueError("wrong reader version")
            digest = sha256()
            for path in sorted(package.files or []):
                if path.suffix != ".py":
                    continue
                if path.parts[0] != name or ".." in path.parts:
                    raise ValueError("unexpected package path")
                data = path.read_binary()
                digest.update(path.as_posix().encode() + b"\0" + data + b"\0")
                archive.writestr(path.as_posix(), data)
            if digest.hexdigest() != expected:
                raise ValueError("wrong reader sources")
    return buf.getvalue()


# No guest filesystem writes. The archive is loaded from an anonymous memory
# file and closed before restrict(). Only the trusted host chooses its digest.
# The document follows the archive on stdin and is parsed after lockdown.
_GUEST = """
import hashlib, os, runpy, signal, socket, sys
if 'wsl2' not in os.uname().release.lower() or sys.version_info[:2] != (3, 12):
    sys.exit(2)
signal.alarm(5)
size, digest = sys.argv[1:3]
bundle = sys.stdin.buffer.read(int(size))
if hashlib.sha256(bundle).hexdigest() != digest:
    sys.exit(2)
with os.fdopen(os.memfd_create('vicugna'), 'wb') as archive:
    archive.write(bundle)
    archive.flush()
    worker = runpy.run_path('/proc/self/fd/' + str(archive.fileno()))
sys.argv = ['reader'] + sys.argv[3:]
if sys.argv[1] == 'probe':
    worker['restrict']()
    for op in (lambda: open('/dev/null', 'rb'), lambda: open('/dev/null', 'wb'), socket.socket):
        try:
            op()
        except PermissionError:
            continue
        sys.exit(2)
    print('ready')
else:
    worker['main']()
"""


def _invoke(args, payload, timeout):
    system = system_directory()
    cmd = [str(system / "wsl.exe"), "--cd", "/", "--exec", *args]
    with subprocess.Popen(
        cmd,
        cwd=str(system),
        env={"SystemRoot": str(system.parent)},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
    ) as child:
        # On Windows communicate(timeout=...) can block in a synchronous
        # stdin write while WSL is starting. Bound that phase as well.
        expired = threading.Event()

        def stop():
            expired.set()
            child.kill()

        timer = threading.Timer(timeout, stop)
        timer.start()
        try:
            output, _ = child.communicate(payload)
        finally:
            timer.cancel()
            timer.join()
        if expired.is_set():
            raise subprocess.TimeoutExpired("WSL reader", timeout)
        if child.returncode:
            raise OSError("WSL reader unavailable")
        return output


def run(fmt, data=b"", layout=None):
    if fmt not in ("probe", "pdf", "docx", "html") or layout not in (None, "list", "table"):
        raise ValueError("invalid reader options")
    bundle = _bundle()
    args = [
        "/usr/bin/python3.12", "-I", "-S", "-B", "-c", _GUEST,
        str(len(bundle)), sha256(bundle).hexdigest(), fmt,
    ]
    if layout:
        args.append(layout)
    return _invoke(args, bundle + data, 30 if fmt == "probe" else 8)


def preflight():
    if sys.platform != "win32" or sys.version_info[:2] != (3, 12):
        raise OSError("use Windows Python 3.12")
    if run("probe").strip() != b"ready":
        raise OSError("sandbox probe failed")
