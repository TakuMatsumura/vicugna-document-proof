"""The guest runs on Linux in CI. The Windows smoke exercises the real transport."""

import ctypes
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path, PureWindowsPath
from unittest.mock import Mock, patch

from tests.test_publication import make_pdf, make_word
from tests.windows_smoke import pdf_fixture, word_fixture
from vicugna_proof import _windows, _wsl, sources


class WindowsGrantTests(unittest.TestCase):
    def test_disallow_remote_device_stream_and_relative_paths(self):
        for path in (
            r"\\host\private\test.pdf", r"\\?\C:\docs\test.pdf", r"\\.\CON",
            r"\\.\pipe\reader", r"C:\docs\prn.txt", r"C:\docs\NUL",
            r"C:\docs\foo:secret", r"C:\docs\..\test.pdf", r"C:relative.pdf",
            "relative.pdf", r"C:\name.\test.docx", "C:\\", "C:\\path\0suffix",
        ):
            with self.subTest(path=path), self.assertRaises(OSError):
                _windows._local_path(path)

    @patch.object(_windows, "_kernel")
    def test_reparse_point_rejected_before_read_and_handles_released(self, kernel):
        api = kernel.return_value
        api.GetDriveTypeW.return_value = 3
        api.CreateFileW.return_value = 42

        def info(_handle, _kind, tag, _size):
            tag[0] = 0x410  # directory + reparse point
            return True

        api.GetFileInformationByHandleEx.side_effect = info
        with self.assertRaises(OSError):
            _windows.read_granted(r"C:\link\file.pdf", 32)
        api.CreateFileW.assert_called_once()
        api.CloseHandle.assert_called_once()
        api.ReadFile.assert_not_called()

    @patch.object(_windows, "_kernel")
    def test_fixed_disk_and_bounded_read(self, kernel):
        api = kernel.return_value
        path = r"C:\資料 1\file.pdf"
        api.GetDriveTypeW.return_value = 4
        with self.assertRaises(OSError):
            _windows.read_granted(path, 8)
        api.CreateFileW.assert_not_called()
        api.GetDriveTypeW.return_value = 3
        api.CreateFileW.side_effect = [41, 42, 43, 44]

        def info(handle, _kind, tag, _size):
            tag[0] = 0x10 if handle.value % 2 else 0
            return True

        def resolved(_handle, buf, _capacity, _flags):
            buf.value = "\\\\?\\" + path
            return len(buf.value)

        def size(_handle, count):
            ctypes.cast(count, ctypes.POINTER(ctypes.c_longlong))[0] = 4
            return True

        def read(_handle, buf, _capacity, count, _overlap):
            buf.raw = b"a\0bc"
            ctypes.cast(count, ctypes.POINTER(ctypes.wintypes.DWORD))[0] = 4
            return True

        api.GetFileInformationByHandleEx.side_effect = info
        api.GetFileType.return_value = 1
        api.GetFinalPathNameByHandleW.side_effect = resolved
        api.GetFileSizeEx.side_effect = size
        api.ReadFile.side_effect = read
        self.assertIsNone(_windows.read_granted(path, 3))
        api.ReadFile.assert_not_called()
        self.assertEqual(_windows.read_granted(path, 4), b"a\0bc")
        self.assertEqual(api.CloseHandle.call_count, 4)


class WindowsBridgeTests(unittest.TestCase):
    @patch.object(_wsl, "system_directory", return_value=PureWindowsPath(r"C:\Windows\System32"))
    @patch.object(subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True)
    @patch.object(subprocess, "Popen")
    def test_fixed_executable_no_shell_no_user_environment(self, popen, system):
        child = popen.return_value.__enter__.return_value
        child.communicate.return_value = (b"ok", None)
        child.returncode = 0
        self.assertEqual(_wsl.run("docx", b"DOCUMENT", "list"), b"ok")
        cmd = popen.call_args.args[0]
        self.assertEqual(cmd[:9], [
            r"C:\Windows\System32\wsl.exe", "--cd", "/", "--exec",
            "/usr/bin/python3.12", "-I", "-S", "-B", "-c",
        ])
        self.assertEqual(cmd[-2:], ["docx", "list"])
        self.assertNotIn("DOCUMENT", " ".join(cmd))
        self.assertTrue(child.communicate.call_args.args[0].endswith(b"DOCUMENT"))
        self.assertFalse(popen.call_args.kwargs.get("shell"))
        self.assertEqual(popen.call_args.kwargs["env"], {"SystemRoot": r"C:\Windows"})
        self.assertEqual(popen.call_args.kwargs["cwd"], str(system.return_value))

    @patch.object(_wsl, "system_directory", return_value=PureWindowsPath(r"C:\Windows\System32"))
    @patch.object(subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True)
    @patch.object(subprocess, "Popen")
    def test_synchronous_stdin_write_is_also_timed_out(self, popen, _system):
        child = popen.return_value.__enter__.return_value
        stopped = threading.Event()
        child.kill.side_effect = stopped.set
        child.communicate.side_effect = lambda data: (stopped.wait(2), None)
        with self.assertRaises(subprocess.TimeoutExpired):
            _wsl._invoke(["stub"], b"payload", 0.01)
        child.kill.assert_called_once()

    def test_mismatched_package_and_invalid_options_never_launch(self):
        with (
            patch.object(_wsl, "_invoke") as invoke,
            patch.object(_wsl, "distribution", return_value=Mock(version="0.7.1", files=[])),
        ):
            with self.assertRaises(ValueError):
                _wsl.run("probe")
            with self.assertRaises(ValueError):
                _wsl.run("--help")
            with self.assertRaises(ValueError):
                _wsl.run("docx", b"", "--exec")
            invoke.assert_not_called()

    @patch.object(sys, "platform", "win32")
    def test_unavailable_and_timeout_do_not_fall_back_to_local_reader(self):
        for cause, reason in (
            (OSError(), "isolation-unavailable"),
            (ImportError(), "isolation-unavailable"),
            (subprocess.TimeoutExpired("guest", 8), "reader-timeout"),
        ):
            with patch.object(_wsl, "run", side_effect=cause):
                self.assertEqual(sources.extract_binary("pdf", b"").error, reason)
        with patch.object(_wsl, "run", return_value=b"invalid"):
            self.assertEqual(sources.extract_binary("docx", b"").error, "reader-failed")


@unittest.skipUnless(sys.platform == "linux" and sys.version_info[:2] == (3, 12), "Linux guest CI")
class GuestTests(unittest.TestCase):
    @staticmethod
    def _linux(args, payload, timeout):
        # Replace only the WSL kernel identity. Run the actual archive, CPython
        # isolation flags, memfd bootstrap and seccomp filter in a subprocess.
        args = [sys.executable, *args[1:]]
        args[5] = args[5].replace("os.uname().release.lower()", "'wsl2'")
        return subprocess.run(
            args, input=payload, capture_output=True, timeout=timeout,
            cwd="/", env={}, check=True,
        ).stdout

    def test_sandbox_and_synthetic_documents(self):
        with patch.object(_wsl, "_invoke", self._linux):
            self.assertEqual(_wsl.run("probe").strip(), b"ready")
            for fmt, data in (("docx", word_fixture()), ("pdf", pdf_fixture())):
                with self.subTest(fmt=fmt):
                    result = json.loads(_wsl.run(fmt, data))
                    self.assertIn("EV-007", result["lines"][0][0])
                    self.assertEqual(json.loads(_wsl.run(fmt, b"broken")), {"error": "invalid-document"})
            self.assertIn("error", json.loads(_wsl.run("html", b"<script/>", "table")))

    def test_editor_layouts_in_guest(self):
        with patch.object(_wsl, "_invoke", self._linux), tempfile.TemporaryDirectory() as tmp:
            for layout in ("list", "table"):
                for fmt in ("pdf", "docx"):
                    with self.subTest(layout=layout, fmt=fmt):
                        path = Path(tmp) / ("sample." + fmt)
                        if fmt == "docx":
                            make_word(path, layout, [("案件ID", "R-042")])
                        else:
                            make_pdf(path, layout)
                        result = json.loads(_wsl.run(fmt, path.read_bytes(), layout))
                        self.assertEqual(result["pairs"][0][:2], ["案件ID", "R-042"])

    def test_wsl1_rejected_before_loading_bundle(self):
        guest = _wsl._GUEST.replace("os.uname().release.lower()", "'4.4.0-microsoft'")
        result = subprocess.run(
            [sys.executable, "-I", "-S", "-B", "-c", guest],
            input=b"", capture_output=True, cwd="/", env={}, timeout=5,
        )
        self.assertEqual((result.returncode, result.stdout, result.stderr), (2, b"", b""))

    def test_tampered_payload_never_executes(self):
        def tamper(args, payload, timeout):
            return self._linux(args, b"!" + payload[1:], timeout)

        with patch.object(_wsl, "_invoke", tamper), self.assertRaises(subprocess.CalledProcessError):
            _wsl.run("probe")
