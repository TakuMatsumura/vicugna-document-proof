"""Verify the installed Windows package and the default WSL2 reader environment."""

import subprocess
import sys

from vicugna_proof._wsl import preflight


if __name__ == "__main__":
    try:
        preflight()
    except (OSError, ValueError, ImportError, subprocess.SubprocessError):
        sys.exit(
            "Proof reader unavailable. Check Windows x64 Python 3.12, the installed "
            "Proof wheels, and the default WSL2 distro with /usr/bin/python3.12 "
            "and libseccomp.so.2. See docs/windows.md."
        )
    print("Proof WSL2 reader ready. Isolation checks passed.")
