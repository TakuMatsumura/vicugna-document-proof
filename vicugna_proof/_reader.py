"""Linux worker. Import dependencies before locking down, then read only stdin."""

import codecs
import ctypes
import errno
import io
import json
import sys
import zipfile

from defusedxml import ElementTree
from pypdf import PdfReader

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
MAX_EXPANDED = 16 * 1024 * 1024


class Unsupported(Exception):
    pass


def restrict():
    import resource

    resource.setrlimit(resource.RLIMIT_AS, (384 << 20, 384 << 20))
    resource.setrlimit(resource.RLIMIT_CPU, (3, 3))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    for name in ("cp437", "cp1252", "utf-16-be", "utf-16-le", "utf-8", "charmap"):
        codecs.lookup(name)
    lib = ctypes.CDLL("libseccomp.so.2")
    lib.seccomp_init.restype = ctypes.c_void_p
    lib.seccomp_rule_add.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_uint]
    lib.seccomp_load.argtypes = [ctypes.c_void_p]
    lib.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    # SCMP_ACT_ERRNO(EPERM) by default. No filesystem opens, socket or exec calls.
    context = lib.seccomp_init(0x00050000 | errno.EPERM)
    if not context:
        raise OSError
    for name in (
        b"read",
        b"write",
        b"close",
        b"fstat",
        b"lseek",
        b"brk",
        b"mmap",
        b"munmap",
        b"mremap",
        b"mprotect",
        b"madvise",
        b"futex",
        b"getpid",
        b"clock_gettime",
        b"getrandom",
        b"rt_sigreturn",
        b"rt_sigaction",
        b"rt_sigprocmask",
        b"exit",
        b"exit_group",
    ):
        number = lib.seccomp_syscall_resolve_name(name)
        if number < 0 or lib.seccomp_rule_add(context, 0x7FFF0000, number, 0):
            raise OSError
    if lib.seccomp_load(context):
        raise OSError


def _paragraph(p):
    return "".join(t.text or "" for t in p.iter(W + "t"))


def word(raw):
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        files = archive.infolist()
        if len(files) > 512 or sum(i.file_size for i in files) > MAX_EXPANDED:
            raise Unsupported("archive-limit")
        if len({i.filename for i in files}) != len(files):
            raise Unsupported("duplicate-archive-member")
        if any(i.filename.endswith("vbaProject.bin") for i in files):
            raise Unsupported("active-content")
        xml = archive.read("word/document.xml")
    root = ElementTree.fromstring(xml, forbid_dtd=True)
    body = root.find(W + "body")
    if body is None or root.tag != W + "document":
        raise Unsupported("invalid-docx")
    unsupported = {
        W + tag
        for tag in (
            "drawing",
            "pict",
            "object",
            "ins",
            "del",
            "moveFrom",
            "moveTo",
            "fldSimple",
            "fldChar",
            "instrText",
            "vanish",
            "webHidden",
            "sdt",
            "altChunk",
            "tab",
            "br",
            "cr",
            "sym",
            "txbxContent",
            "gridBefore",
            "gridAfter",
        )
    }
    for node in body.iter():
        if node.tag in unsupported:
            raise Unsupported("complex-docx")
        if node.tag in {W + "vMerge", W + "hMerge"} or (
            node.tag == W + "gridSpan" and node.get(W + "val") != "1"
        ):
            raise Unsupported("merged-cell")
    lines, tables = [], []
    for block in body:
        if block.tag == W + "p":
            lines.append([_paragraph(block), {"kind": "paragraph", "number": len(lines) + 1}])
        elif block.tag == W + "tbl":
            rows = []
            for row in block.findall(W + "tr"):
                cells = []
                for cell in row.findall(W + "tc"):
                    parts = cell.findall(W + "p")
                    if len(parts) != 1 or cell.find(W + "tbl") is not None:
                        raise Unsupported("complex-table")
                    cells.append(_paragraph(parts[0]))
                rows.append(cells)
            tables.append(rows)
        elif block.tag != W + "sectPr":
            raise Unsupported("complex-docx")
    return {"lines": lines, "tables": tables}


def pdf(raw):
    pdf = PdfReader(io.BytesIO(raw), strict=True)
    if pdf.is_encrypted or "/OCProperties" in pdf.root_object:
        raise Unsupported("restricted-pdf")
    if not 0 < len(pdf.pages) <= 64:
        raise Unsupported("page-limit")
    lines = []
    for number, page in enumerate(pdf.pages, 1):
        content = page.get_contents()
        if content is None:
            raise Unsupported("empty-page")
        if page.get("/Annots") or ("/Resources" in page and "/XObject" in page["/Resources"]):
            raise Unsupported("visual-content")
        for args, op in content.operations:
            if op in {
                b"Do",
                b"INLINE IMAGE",
                b"gs",
                b"sh",
                b"sc",
                b"scn",
                b"f",
                b"f*",
                b"F",
                b"B",
                b"B*",
                b"b",
                b"b*",
            }:
                raise Unsupported("visual-content")
            if (
                (op == b"Tr" and args[0] != 0)
                or (op == b"Tf" and args[-1] <= 0)
                or (op == b"rg" and min(args) > 0.9)
                or (op == b"g" and args[0] > 0.9)
                or (op == b"k" and max(args) < 0.1)
                or (
                    op == b"BDC"
                    and (
                        not isinstance(args[-1], dict) or "/ActualText" in args[-1] or args[0] == "/OC"
                    )
                )
            ):
                raise Unsupported("unreliable-text")
        text = page.extract_text()
        if not text.strip() or "\ufffd" in text:
            raise Unsupported("unreadable-page")
        for line, value in enumerate(text.splitlines(), 1):
            lines.append([value, {"kind": "page", "number": number, "line": line}])
    return {"lines": lines, "tables": []}


def main():
    try:
        restrict()
    except (OSError, ImportError, ValueError):
        print('{"error":"isolation-unavailable"}')
        return
    try:
        data = sys.stdin.buffer.read()
        extract = {"docx": word, "pdf": pdf}[sys.argv[1]]
        result = json.dumps(extract(data), ensure_ascii=False).encode()
        if len(result) > 2 << 20:
            raise Unsupported("extraction-limit")
        sys.stdout.buffer.write(result)
    except Unsupported as exc:
        print(json.dumps({"error": str(exc)}))
    except Exception:  # noqa: BLE001 - the worker boundary must redact parser diagnostics
        # Do not expose parser errors containing document bytes or local paths.
        print('{"error":"invalid-document"}')


if __name__ == "__main__":
    main()
