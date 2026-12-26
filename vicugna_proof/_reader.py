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
from pypdf.generic._font import Font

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


def word(raw, layout=None):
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
            "lastRenderedPageBreak",
            "delText",
            "noBreakHyphen",
            "softHyphen",
            "specVanish",
            "gridBefore",
            "gridAfter",
        )
    }
    for node in body.iter():
        if node.tag == W + "color" and node.get(W + "val", "").upper() == "FFFFFF":
            raise Unsupported("unreliable-text")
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
    if layout:
        return _word_pairs(lines, tables, layout)
    return {"lines": lines, "tables": tables}


def _word_pairs(lines, tables, layout):
    """One document heading, then either label/value paragraphs or a two-column table."""
    pairs = []
    if not lines or not lines[0][0].strip():
        raise Unsupported("layout-mismatch")
    if layout == "table":
        if len(lines) != 1 or len(tables) != 1 or not tables[0]:
            raise Unsupported("layout-mismatch")
        for index, row in enumerate(tables[0], 1):
            if len(row) != 2 or not row[0].strip():
                raise Unsupported("irregular-table")
            location = {"kind": "cell", "table": 1, "row": index, "column": 2}
            pairs.append([row[0], row[1], location])
    else:
        if tables or len(lines) < 3 or len(lines) % 2 == 0:
            raise Unsupported("layout-mismatch")
        for index in range(1, len(lines), 2):
            label = lines[index][0]
            if not label.strip():
                raise Unsupported("layout-mismatch")
            value, location = lines[index + 1]
            pairs.append([label, value, location])
    return {"pairs": pairs}


def _horizontal_font(resource):
    """Support only embedded fonts with an explicit code to Unicode mapping."""
    if "/ToUnicode" not in resource:
        raise Unsupported("unreliable-text")
    if resource.get("/Subtype") == "/Type0" and resource.get("/Encoding") == "/Identity-H":
        descendant = resource["/DescendantFonts"][0].get_object()
        if (
            descendant.get("/CIDToGIDMap") == "/Identity"
            and "/FontFile2" in descendant["/FontDescriptor"]
        ):
            return Font.from_font_resource(resource), "utf-16-be"
    if (
        resource.get("/Subtype") == "/Type1" and "/Encoding" not in resource
        and "/FontFile" in resource["/FontDescriptor"]
    ):
        return Font.from_font_resource(resource), "latin-1"
    raise Unsupported("unreliable-text")


def _text_runs(page, operations):
    """Read individual drawn lines, without spaces inferred between PDF text objects.

    A publication uses horizontal, embedded fonts in separate graphics
    states. Reject transforms, clipping, overlays and arbitrary drawing commands.
    """
    if page.rotation:
        raise Unsupported("unreliable-text")
    left, bottom, right, top = map(float, page.mediabox)
    fonts = {}
    runs = []
    strokes = []
    index = 0
    while index < len(operations):
        block = operations[index:index + 10]
        ops = [op for _, op in block]
        if ops[:9] == [b"q", b"RG", b"w", b"d", b"m", b"m", b"l", b"S", b"Q"]:
            # A thin horizontal separator outside the text area.
            width = block[2][0][0]
            y = block[4][0][1]
            if not 0 < width <= 2 or block[5][0][1] != y or block[6][0][1] != y:
                raise Unsupported("visual-content")
            strokes.append(y)
            index += 9
            continue
        if ops != [b"q", b"BT", b"rg", b"Tf", b"TL", b"Tm", b"Tj", b"T*", b"ET", b"Q"]:
            raise Unsupported("layout-mismatch")
        name, size = block[3][0]
        matrix = block[5][0]
        if matrix[:4] != [1, 0, 0, 1] or not 6 <= size <= 32 or max(block[2][0]) > 0.6:
            raise Unsupported("unreliable-text")
        x, y = matrix[4:]
        resource = page["/Resources"]["/Font"][name]
        key = id(resource)
        if key not in fonts:
            fonts[key] = _horizontal_font(resource)
        font, encoding = fonts[key]
        codes = block[6][0][0].original_bytes.decode(encoding)
        text = "".join(font.character_map[c] for c in codes)
        width = sum(font.character_widths[c] for c in codes) * size / 1000
        if (
            not text or "\ufffd" in text or len(text) != len(codes)
            or not (left <= x < x + width <= right and bottom <= y < y + size <= top)
        ):
            raise Unsupported("unreliable-text")
        runs.append((text, x, y, width, size))
        index += 10
    for _, _, y, _, size in runs:
        if any(y - 0.4 * size <= s <= y + size for s in strokes):
            raise Unsupported("visual-content")
    return runs


def _page_pairs(page, operations, number, layout):
    runs = _text_runs(page, operations)
    if len(runs) < 3:
        raise Unsupported("layout-mismatch")
    _, left, last_y, _, heading_size = runs[0]
    value_x = runs[2][1]
    index = 1
    pairs = []
    while index < len(runs):
        label, x, y, width, size = runs[index]
        index += 1
        if (
            x != left or not label.strip() or heading_size <= size or value_x <= x
            or last_y - y <= size or index == len(runs)
        ):
            raise Unsupported("layout-mismatch")
        if layout == "table":
            if x + width >= value_x or runs[index][2] != y:
                raise Unsupported("layout-mismatch")
        elif y - runs[index][2] <= runs[index][4]:
            raise Unsupported("layout-mismatch")
        # One or more independently drawn wrapped lines, in reading order.
        start = index
        chunks = []
        while index < len(runs) and runs[index][1] == value_x:
            text, _, value_y, _, value_size = runs[index]
            if last_y - value_y <= value_size:
                raise Unsupported("layout-mismatch")
            chunks.append(text)
            last_y = value_y
            index += 1
        if not chunks:
            raise Unsupported("layout-mismatch")
        location = {"kind": "page", "number": number, "line": start + 1}
        pairs.append([label, "".join(chunks), location])
    return pairs


def pdf(raw, layout=None):
    pdf = PdfReader(io.BytesIO(raw), strict=True)
    if pdf.is_encrypted or "/OCProperties" in pdf.root_object:
        raise Unsupported("restricted-pdf")
    if not 0 < len(pdf.pages) <= 64:
        raise Unsupported("page-limit")
    lines = []
    pairs = []
    for number, page in enumerate(pdf.pages, 1):
        content = page.get_contents()
        if content is None:
            raise Unsupported("empty-page")
        if page.get("/Annots") or ("/Resources" in page and page["/Resources"].get("/XObject")):
            raise Unsupported("visual-content")
        if page.cropbox != page.mediabox:
            raise Unsupported("unreliable-text")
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
                or (op == b"Tz" and args[0] <= 0)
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
        if layout:
            pairs.extend(_page_pairs(page, content.operations, number, layout))
            continue
        text = page.extract_text()
        if not text.strip() or "\ufffd" in text:
            raise Unsupported("unreadable-page")
        for line, value in enumerate(text.splitlines(), 1):
            lines.append([value, {"kind": "page", "number": number, "line": line}])
    if layout:
        return {"pairs": pairs}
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
        layout = sys.argv[2] if len(sys.argv) > 2 else None
        result = json.dumps(extract(data, layout), ensure_ascii=False).encode()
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
