"""Linux worker. Import dependencies before locking down, then read only stdin."""

import codecs
import ctypes
import errno
import io
import json
import sys
import zipfile
from hashlib import sha256
from unicodedata import normalize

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
    lines, tables, levels, breaks = [], [], [], set()
    for block in body:
        if block.tag == W + "p":
            outline = block.find(W + "pPr/" + W + "outlineLvl")
            levels.append(int(outline.get(W + "val")) + 1 if outline is not None else 0)
            lines.append([_paragraph(block), {"kind": "paragraph", "number": len(lines) + 1}])
        elif block.tag == W + "tbl":
            breaks.add(len(lines))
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
        return _publication_pairs(lines, tables, layout)
    return _studio_parts(lines, tables, levels, breaks)


def _publication_pairs(lines, tables, layout):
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


def _studio_parts(lines, tables, levels, breaks):
    """Studio starts each stacked row with a level-three heading.

    Keep real positions and explicit boundaries. A missing field must never
    borrow a value from a neighbouring record or another table.
    """
    records = []
    current = None
    orphan = False
    for index, ((text, location), level) in enumerate(zip(lines, levels, strict=True)):
        if index in breaks:
            current = None
        label, separator, value = text.partition("　")
        if level == 3 and separator:
            current = {}
            records.append(current)
        elif level or not separator:
            current = None
        if current is not None:
            if not label or label != label.strip() or label in current:
                raise Unsupported("ambiguous-column")
            current[label] = [value, location]
        elif separator and label in ("ID", "登録期限"):
            orphan = True
    if orphan and (records or tables):
        raise Unsupported("layout-mismatch")
    return {"lines": lines, "tables": tables, "records": records}


# Only the published, offline profiles are supported. Pin the complete head
# including CSS, charset and doctype to reject arbitrary styling and scripts.
_STUDIO_HEAD = "c11cf604e8b4f80b6e9b00de01305ee9d01373b608548b56055690d013a7477a"
_EDITOR_HEAD = "42360e9d9d624bacf248224dca83de6231deeeadefa90b4b3ab171baeeafa555"


def _tags(node):
    if (node.text or "").strip():
        raise Unsupported("layout-mismatch")
    return [child.tag for child in node]


def _html_rows(parent, header=None):
    rows = []
    for row in parent:
        tags = _tags(row)
        expected = header or ["td"] * len(tags)
        if row.tag != "tr" or not tags or tags != expected:
            raise Unsupported("irregular-table")
        rows.append([cell.text or "" for cell in row])
    return rows


def html(raw, layout=None):
    raw = raw.decode("utf-8").removeprefix("\ufeff").replace("\r\n", "\n").strip()
    prefix, separator, suffix = raw.partition("<body>")
    if (
        not separator or sha256(prefix.encode()).hexdigest() != (_EDITOR_HEAD if layout else _STUDIO_HEAD)
        or not suffix.endswith("</body></html>")
        or any(token in suffix for token in ("<!", "<?", "&#", "/>", "xmlns"))
    ):
        raise Unsupported("unsupported-html")
    body = ElementTree.fromstring("<body>" + suffix.removesuffix("</html>"), forbid_dtd=True)
    for node in body.iter():
        expected = {}
        if not layout and node.tag == "article":
            expected = {"class": "published"}
        elif layout and node.tag == "th":
            expected = {"scope": "row"}
        if node.attrib != expected or (node.tail or "").strip():
            raise Unsupported("unsupported-html")
        if node.tag in ("p", "h1", "h2", "h3", "h4", "h5", "h6", "th", "td", "dt", "dd"):
            if len(node):
                raise Unsupported("unsupported-html")
        elif (node.text or "").strip():
            raise Unsupported("unsupported-html")
    lines, tables, levels, breaks = [], [], [], set()

    def paragraph(node):
        lines.append([node.text or "", {"kind": "paragraph", "number": len(lines) + 1}])

    if layout:
        if _tags(body) != ["h1", "table" if layout == "table" else "dl"] or body[0].text != "提出資料":
            raise Unsupported("layout-mismatch")
        paragraph(body[0])
        if layout == "table":
            if _tags(body[1]) != ["tbody"]:
                raise Unsupported("irregular-table")
            tables.append(_html_rows(body[1][0], ["th", "td"]))
        else:
            if _tags(body[1]) != ["dt", "dd"] * (len(body[1]) // 2):
                raise Unsupported("layout-mismatch")
            for child in body[1]:
                paragraph(child)
        return _publication_pairs(lines, tables, layout)
    if _tags(body) != ["article"]:
        raise Unsupported("layout-mismatch")
    for block in body[0]:
        if block.tag == "table" and _tags(block) == ["thead", "tbody"]:
            if len(block[0]) != 1:
                raise Unsupported("irregular-table")
            breaks.add(len(lines))
            header = _html_rows(block[0], ["th"] * len(block[0][0]))
            tables.append(header + _html_rows(block[1]))
        elif block.tag in ("h1", "h2", "h3", "h4", "h5", "h6", "p"):
            paragraph(block)
            levels.append(0 if block.tag == "p" else int(block.tag[1]))
        else:
            raise Unsupported("unsupported-html")
    return _studio_parts(lines, tables, levels, breaks)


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


def _print_rows(page, operations):
    """Read horizontal glyphs drawn by Chromium's A4 print path.

    The two scale matrices and clip are checked once. Only background rectangles
    may precede text. Never read labels from PDF metadata or accessibility tags.
    """
    if page.rotation or [op for _, op in operations[:7]] != [
        b"cm", b"q", b"re", b"W*", b"n", b"q", b"cm"
    ]:
        raise Unsupported("layout-mismatch")
    scale, _, _, _, _, height = operations[0][0]
    x, y, width, depth = operations[2][0]
    zoom, _, _, _, dx, dy = operations[6][0]
    if (
        operations[0][0] != [scale, 0, 0, -scale, 0, height]
        or operations[6][0] != [zoom, 0, 0, zoom, dx, dy]
        or not 0.74 < scale * zoom < 0.76
        or not (0 <= x <= dx and 0 <= y and 0 < scale * (x + width) <= page.mediabox.right)
        or not (0 <= height - scale * (y + depth) < height <= page.mediabox.top + 0.1)
        or page.mediabox.left or page.mediabox.bottom
    ):
        raise Unsupported("unreliable-text")
    fonts, rows = {}, []
    ink = None
    cursor = None
    span = None
    in_text = False
    started = False
    data = operations[7:]
    end = 0
    for index, (args, op) in enumerate(data):
        if op == b"Q":
            end += 1
            continue
        if end and op != b"EMC":
            raise Unsupported("layout-mismatch")
        if op in (b"BT", b"ET"):
            if in_text != (op == b"ET"):
                raise Unsupported("layout-mismatch")
            in_text = op == b"BT"
            cursor = None
            continue
        if op in (b"EMC", b"RG"):
            if op == b"EMC" and span is not None:
                raise Unsupported("unreliable-text")
            continue
        if op == b"gs":
            if page["/Resources"]["/ExtGState"][args[0]] != {"/ca": 1, "/BM": "/Normal"}:
                raise Unsupported("visual-content")
        elif op == b"re" and not started:
            # Dark rules are narrow. Large fills must be pale table backgrounds.
            if data[index + 1][1] != b"f" or (min(ink) < 0.65 and min(map(abs, args[2:])) > 4):
                raise Unsupported("visual-content")
        elif op == b"f" and not started and data[index - 1][1] == b"re":
            continue
        elif op == b"rg":
            ink = args
        elif op == b"BDC":
            tag, attrs = args
            if tag == "/Span" and set(attrs) == {"/ActualText"} and span is None:
                span = attrs["/ActualText"]
            elif tag == "/OC" or set(attrs) != {"/MCID"}:
                raise Unsupported("unreliable-text")
        elif op == b"Tf":
            name, size = args
            if not 8 <= size <= 36:
                raise Unsupported("unreliable-text")
            if name not in fonts:
                resource = page["/Resources"]["/Font"][name]
                if resource.get("/Subtype") == "/Type3" and "/ToUnicode" in resource:
                    fonts[name] = Font.from_font_resource(resource), "latin-1"
                else:
                    fonts[name] = _horizontal_font(resource)
            font, encoding = fonts[name]
        elif op == b"Tm":
            if not in_text or args[:4] != [1, 0, 0, -1]:
                raise Unsupported("unreliable-text")
            left, baseline = args[4:]
            cursor = left
        elif op == b"Td":
            if cursor is None or args[1] or args[0] < 0:
                raise Unsupported("unreliable-text")
            cursor += args[0]
        elif op == b"Tj":
            if cursor is None:
                raise Unsupported("layout-mismatch")
            started = True
            codes = args[0].original_bytes.decode(encoding)
            glyphs = "".join(font.character_map[c] for c in codes)
            widths = font.character_widths
            advance = sum(widths.get(c, widths.get("default", 0)) for c in codes) * size / 1000
            if (
                not glyphs or "\ufffd" in glyphs or len(glyphs) != len(codes)
                or max(ink) > 0.6
                or not (y <= dy + (baseline - size) * zoom < dy + baseline * zoom < y + depth)
                or not (x <= dx + cursor * zoom < dx + (cursor + advance) * zoom <= x + width)
            ):
                raise Unsupported("unreliable-text")
            if span is not None:
                # Skia commonly uses Kangxi radicals for 月/日 and an em space for U+3000.
                if (span, glyphs) != ("・", "‧") and normalize("NFKC", span) != normalize("NFKC", glyphs):
                    raise Unsupported("unreliable-text")
                if span in ("　", "月", "日"):
                    glyphs = span
                span = None
            if not rows or rows[-1][0] != baseline:
                if rows and baseline - rows[-1][0] < size:
                    raise Unsupported("layout-mismatch")
                rows.append((baseline, {}, size))
            cells = rows[-1][1]
            if cells:
                gap = cursor - previous_end
                if gap < -0.22 * size or (left in cells and gap > 0.5 * size):
                    raise Unsupported("layout-mismatch")
            if left not in cells and abs(cursor - left) > 0.5:
                raise Unsupported("layout-mismatch")
            cells[left] = cells.get(left, "") + glyphs
            previous_end = cursor + advance
        else:
            raise Unsupported("visual-content")
    if not rows or in_text or span is not None or end != 2:
        raise Unsupported("unreadable-page")
    return rows


def _print_parts(page, operations, number):
    lines, levels, records, breaks = [], [], [], set()
    header = None
    for line, (_, cells, size) in enumerate(_print_rows(page, operations), 1):
        location = {"kind": "page", "number": number, "line": line}
        if len(cells) == 1:
            if header and any(abs(next(iter(cells)) - x) < 1 for x in header):
                raise Unsupported("irregular-table")
            text = next(iter(cells.values()))
            lines.append([text, location])
            # At 11pt, the row heading is 1.12em. Preserve its role even
            # if ID is not the first column in the original draft.
            levels.append(3 if 16 <= size < 17 else 0)
            header = None
        elif header is None:
            if len(set(cells.values())) != len(cells) or "ID" not in cells.values():
                raise Unsupported("ambiguous-column")
            breaks.add(len(lines))
            header = cells
        else:
            # Studio's header and body padding differ by less than one CSS pixel.
            if len(cells) != len(header) or any(abs(a - b) >= 1 for a, b in zip(cells, header)):
                raise Unsupported("irregular-table")
            records.append({
                label: [text, location] for label, text in zip(header.values(), cells.values())
            })
    result = _studio_parts(lines, [], levels, breaks)
    result["records"].extend(records)
    return result


def pdf(raw, layout=None):
    pdf = PdfReader(io.BytesIO(raw), strict=True)
    if pdf.is_encrypted or "/OCProperties" in pdf.root_object:
        raise Unsupported("restricted-pdf")
    if not 0 < len(pdf.pages) <= 64:
        raise Unsupported("page-limit")
    lines = []
    pairs = []
    records = []
    chromium = not layout and str((pdf.metadata or {}).get("/Producer")).startswith("Skia/PDF ")
    for number, page in enumerate(pdf.pages, 1):
        content = page.get_contents()
        if content is None:
            raise Unsupported("empty-page")
        if page.get("/Annots") or ("/Resources" in page and page["/Resources"].get("/XObject")):
            raise Unsupported("visual-content")
        if page.cropbox != page.mediabox:
            raise Unsupported("unreliable-text")
        if chromium:
            printed = _print_parts(page, content.operations, number)
            lines.extend(printed["lines"])
            records.extend(printed["records"])
            continue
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
    return {"lines": lines, "tables": [], "records": records}


def main():
    try:
        restrict()
    except (OSError, ImportError, ValueError):
        print('{"error":"isolation-unavailable"}')
        return
    try:
        data = sys.stdin.buffer.read()
        extract = {"docx": word, "pdf": pdf, "html": html}[sys.argv[1]]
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
