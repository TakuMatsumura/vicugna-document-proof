"""Windows host boundary. Only a validated local grant is opened on Windows."""

import ctypes
from contextlib import ExitStack
from ctypes import wintypes
from pathlib import PureWindowsPath


def _local_path(path):
    path = PureWindowsPath(path)
    if (
        not path.is_absolute()
        or len(path.drive) != 2
        or len(path.parts) < 2
        or any(
            part.endswith((".", " "))
            or ":" in part
            or "\0" in part
            or PureWindowsPath(part).is_reserved()
            for part in path.parts[1:]
        )
    ):
        raise OSError("invalid local grant")
    return path


def _kernel():
    if ctypes.sizeof(ctypes.c_void_p) != 8:
        raise OSError("64-bit Windows required")
    return ctypes.WinDLL("kernel32", use_last_error=True)


def system_directory():
    buf = ctypes.create_unicode_buffer(32768)
    size = _kernel().GetSystemDirectoryW(buf, len(buf))
    if not 0 < size < len(buf):
        raise OSError("system directory unavailable")
    return PureWindowsPath(buf.value)


def read_granted(path, limit):
    """Keep each ancestor open without share-delete while opening its child."""
    path = _local_path(path)
    kernel = _kernel()
    if kernel.GetDriveTypeW(path.anchor) != 3:  # DRIVE_FIXED
        raise OSError("fixed local disk required")
    create = kernel.CreateFileW
    create.argtypes = (
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    )
    create.restype = wintypes.HANDLE
    invalid = wintypes.HANDLE(-1).value
    with ExitStack() as stack:
        current = PureWindowsPath(path.anchor)
        for part in path.parts[1:]:
            current /= part
            final = current == path
            # OPEN_EXISTING, OPEN_REPARSE_POINT | BACKUP_SEMANTICS. Never
            # traverse a junction or symlink, including a directory component.
            raw = create(str(current), 0x80000000 if final else 0x80, 1, None, 3, 0x02200000, None)
            if raw == invalid:
                raise OSError("grant unavailable")
            handle = wintypes.HANDLE(raw)
            stack.callback(kernel.CloseHandle, handle)
            tag = (wintypes.DWORD * 2)()  # FileAttributeTagInfo
            if (
                not kernel.GetFileInformationByHandleEx(handle, 9, tag, ctypes.sizeof(tag))
                or tag[0] & 0x400  # FILE_ATTRIBUTE_REPARSE_POINT
                or bool(tag[0] & 0x10) == final  # FILE_ATTRIBUTE_DIRECTORY
            ):
                raise OSError("invalid path component")
        resolved = ctypes.create_unicode_buffer(32768)
        length = kernel.GetFinalPathNameByHandleW(handle, resolved, len(resolved), 0)
        if (
            kernel.GetFileType(handle) != 1
            or not 0 < length < len(resolved)
            or resolved.value.casefold() != ("\\\\?\\" + str(path)).casefold()
        ):
            raise OSError("unexpected target")
        size = ctypes.c_longlong()
        if not kernel.GetFileSizeEx(handle, ctypes.byref(size)):
            raise OSError("invalid file")
        if size.value > limit:
            return None
        data = ctypes.create_string_buffer(size.value + 1)
        count = wintypes.DWORD()
        if (
            not kernel.ReadFile(handle, data, len(data), ctypes.byref(count), None)
            or count.value != size.value
        ):
            raise OSError("incomplete read")
        return data.raw[:count.value]
