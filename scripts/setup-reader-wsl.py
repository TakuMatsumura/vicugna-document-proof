"""Check the pinned Windows host and WSL 2 without opening a document."""

import ctypes
import json
import subprocess
import sys

from vicugna_proof import _wsl, __version__


def diagnose():
    if sys.platform != "win32" or sys.version_info[:2] != (3, 12) or ctypes.sizeof(ctypes.c_void_p) != 8:
        return "unsupported-host"
    try:
        _wsl.preflight()
    except FileNotFoundError:
        return "missing-wsl"
    except subprocess.TimeoutExpired:
        return "reader-timeout"
    except (OSError, ValueError, ImportError, subprocess.SubprocessError):
        return "reader-unavailable"
    return "ready"


if __name__ == "__main__":
    result = diagnose()
    if sys.argv[1:] == ["--json"]:
        print(json.dumps({"engineVersion": __version__, "reader": result}))
    elif sys.argv[1:]:
        sys.exit("Usage: setup-reader-wsl.py [--json]")
    elif result == "ready":
        print("Proof WSL2 reader ready. Isolation checks passed.")
    else:
        print(
            "Proof reader unavailable (" + result + "). Check Windows x64 Python 3.12, the installed "
            "Proof wheels, and the default WSL2 distro with /usr/bin/python3.12 "
            "and libseccomp.so.2. See docs/windows.md.", file=sys.stderr
        )
    sys.exit(0 if result == "ready" else 1)
