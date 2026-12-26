"""Linux worker. Import dependencies before locking down, then read only stdin."""

import codecs
import ctypes
import errno
import io
import json
import re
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


# Word can insert these non-printing boundaries between runs, rows and blocks.
_MARKERS = {W + tag for tag in ("bookmarkStart", "bookmarkEnd", "proofErr", "permStart", "permEnd")}
_RELS = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_MAIN_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"


def _word_parts(archive):
    """Check the package's selected main document. Never dereference a target."""
    files = archive.infolist()
    if len(files) > 512 or sum(i.file_size for i in files) > MAX_EXPANDED:
        raise Unsupported("archive-limit")
    names = {i.filename for i in files}
    folded = {name.casefold() for name in names}
    if len(folded) != len(files):
        raise Unsupported("duplicate-archive-member")
    if any(
        name.endswith("vbaproject.bin") or name.startswith(("word/activex/", "word/embeddings/"))
        for name in folded
    ):
        raise Unsupported("active-content")

    def xml(name):
        return ElementTree.fromstring(archive.read(name), forbid_dtd=True)

    types = xml("[Content_Types].xml")
    if any("macroenabled" in item.get("ContentType", "").lower() for item in types):
        raise Unsupported("active-content")
    declared = [item.get("ContentType") for item in types if item.get("PartName") == "/word/document.xml"]
    if types.tag != "{http://schemas.openxmlformats.org/package/2006/content-types}Types" or declared != [_MAIN_TYPE]:
        raise Unsupported("invalid-docx")
    main, linked = [], set()
    for name in sorted(names):
        if not name.lower().endswith(".rels"):
            continue
        rels = xml(name)
        if rels.tag != _RELS + "Relationships":
            raise Unsupported("invalid-docx")
        for rel in rels:
            target = rel.get("Target", "")
            kind = rel.get("Type", "").rsplit("/", 1)[-1]
            if (rel.tag != _RELS + "Relationship" or rel.get("TargetMode", "Internal") != "Internal"
                    or ":" in target or target.startswith("//") or "\\" in target
                    or kind in ("oleObject", "attachedTemplate", "vbaProject")):
                raise Unsupported("active-content")
            if name == "_rels/.rels" and kind == "officeDocument":
                main.append(target.lstrip("/"))
            if kind in ("styles", "stylesWithEffects"):
                part = "word/" + kind + ".xml"
                if (name != "word/_rels/document.xml.rels" or part in linked
                        or target not in (kind + ".xml", "/" + part)):
                    raise Unsupported("unsupported-style")
                linked.add(part)
    if main != ["word/document.xml"]:
        raise Unsupported("invalid-docx")
    style_parts = ("word/styles.xml", "word/stylesWithEffects.xml")
    if linked != names.intersection(style_parts) or (linked and style_parts[0] not in linked):
        raise Unsupported("unsupported-style")
    styles = [xml(name) for name in style_parts if name in linked]
    return xml("word/document.xml"), styles


def _word_format(tree):
    """Reject changes or formatting that can hide or supply a different value."""
    for node in tree.iter():
        name = node.tag.rsplit("}", 1)[-1]
        value = node.get(W + "val", "")
        if name in ("vMerge", "hMerge") or (name == "gridSpan" and value != "1"):
            raise Unsupported("merged-cell")
        if (
            name in ("vanish", "webHidden", "specVanish") and value not in ("0", "off", "false")
            or name == "color" and (value.upper() == "FFFFFF" or node.get(W + "themeColor") == "background1")
            or name in ("textFill", "AlternateContent")
        ):
            raise Unsupported("unreliable-text")
        if (
            name.endswith("Change")
            or name in ("ins", "del", "moveFrom", "moveTo", "cellIns", "cellDel", "cellMerge",
                        "gridBefore", "gridAfter", "drawing", "pict", "object", "sdt", "altChunk",
                        "fldSimple", "fldChar", "instrText", "delText", "txbxContent", "tblGridChange")
            or name == "numId" and value != "0"
        ):
            raise Unsupported("complex-docx")


def _outline(props):
    levels = props.findall(W + "pPr/" + W + "outlineLvl")
    if not levels:
        return None
    raw = levels[0].get(W + "val", "")
    if len(levels) != 1 or len(raw) != 1 or raw not in "0123456789":
        raise Unsupported("unsupported-style")
    return 0 if raw == "9" else 1 + int(raw)


def _word_styles(body, sources):
    """Check used and default styles only. A style name alone cannot establish a heading."""
    kinds = {W + "pStyle": "paragraph", W + "rStyle": "character", W + "tblStyle": "table"}
    refs = {(kinds[e.tag], e.get(W + "val", "")) for e in body.iter() if e.tag in kinds}
    levels = {}
    if refs and not sources:
        raise Unsupported("unsupported-style")
    previous = {}
    for source in sources:
        if source.tag != W + "styles":
            raise Unsupported("unsupported-style")
        for properties in source.findall(W + "docDefaults"):
            _word_format(properties)
        styles, defaults = {}, {}
        for style in source.findall(W + "style"):
            kind = style.get(W + "type", "paragraph")
            key = kind, style.get(W + "styleId", "")
            if key in styles:
                raise Unsupported("unsupported-style")
            styles[key] = style
            if style.get(W + "default") in ("1", "true", "on"):
                if kind in defaults:
                    raise Unsupported("unsupported-style")
                defaults[kind] = key[1]
        # The compatibility copy (stylesWithEffects.xml) can omit styles
        # added later. Resolve omitted entries through the main style part.
        styles = previous | styles
        previous = styles
        for kind, ref in sorted(refs | set(defaults.items())):
            current, seen, level = ref, set(), None
            while current is not None:
                style = styles.get((kind, current))
                if style is None or current in seen or len(seen) >= 32:
                    raise Unsupported("unsupported-style")
                seen.add(current)
                _word_format(style)
                if level is None:
                    level = _outline(style)
                bases = style.findall(W + "basedOn")
                if len(bases) > 1:
                    raise Unsupported("unsupported-style")
                current = bases[0].get(W + "val", "") if bases else None
            if not ref:
                raise Unsupported("unsupported-style")
            if kind == "paragraph":
                if levels.setdefault(ref, level) != level:
                    raise Unsupported("unsupported-style")
                if defaults.get(kind) == ref and levels.setdefault(None, level) != level:
                    raise Unsupported("unsupported-style")
    return levels


def _children(parent, allowed):
    for child in parent:
        if child.tag in _MARKERS and not len(child):
            continue
        if child.tag not in allowed:
            raise Unsupported("complex-docx")
        yield child


def _paragraph(p):
    # Read only direct run text, never descendants of revisions, drawings or fields.
    chunks = []
    for run in _children(p, (W + "pPr", W + "r")):
        if run.tag == W + "r":
            for item in _children(run, (W + "rPr", W + "lastRenderedPageBreak", W + "t")):
                if item.tag == W + "t":
                    chunks.append(item.text or "")
    return "".join(chunks)


def _word_table(table):
    rows = []
    for row in _children(table, (W + "tblPr", W + "tblGrid", W + "tr")):
        if row.tag != W + "tr":
            continue
        cells = []
        for cell in _children(row, (W + "trPr", W + "tblPrEx", W + "tc")):
            if cell.tag != W + "tc":
                continue
            parts = [_paragraph(p) for p in _children(cell, (W + "tcPr", W + "p")) if p.tag == W + "p"]
            # A trailing empty paragraph is common after editing a cell. Never
            # concatenate different values, or skip an empty first paragraph.
            if not parts or any(parts[1:]):
                raise Unsupported("complex-table")
            cells.append(parts[0])
        if not cells or rows and len(cells) != len(rows[0]):
            raise Unsupported("irregular-table")
        rows.append(cells)
    if not rows:
        raise Unsupported("irregular-table")
    return rows


def word(raw, layout=None):
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        root, styles = _word_parts(archive)
    bodies = root.findall(W + "body")
    if len(bodies) != 1 or root.tag != W + "document":
        raise Unsupported("invalid-docx")
    body = bodies[0]
    _word_format(body)
    inherited = _word_styles(body, styles)
    lines, tables, levels, breaks = [], [], [], set()
    for block in _children(body, (W + "p", W + "tbl", W + "sectPr")):
        if block.tag == W + "p":
            ref = block.find(W + "pPr/" + W + "pStyle")
            level = _outline(block)
            if level is None:
                level = inherited.get(ref.get(W + "val") if ref is not None else None)
            levels.append(level or 0)
            lines.append([_paragraph(block), {"kind": "paragraph", "number": len(lines) + 1}])
        elif block.tag == W + "tbl":
            breaks.add(len(lines))
            tables.append(_word_table(block))
    if layout:
        # Word persists a paragraph after the table and can leave empty
        # separators between complete pairs. Retain physical paragraph numbers.
        compact = []
        for line in lines:
            if line[0] == "" and len(compact) % 2 == 1:
                continue
            compact.append(line)
        if tables and 0 in breaks:
            raise Unsupported("layout-mismatch")
        return _publication_pairs(compact, tables, layout)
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
    title, left, last_y, _, heading_size = runs[0]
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
    # Only a visibly numbered, single-field page may participate in a continuation.
    if title.startswith("提出資料") and title != "提出資料":
        marker = re.fullmatch(r"提出資料 \(([1-9][0-9]?)/([1-9][0-9]?)\)", title)
        if not marker or len(pairs) != 1:
            raise Unsupported("broken-continuation")
        pairs[0].append(tuple(map(int, marker.groups())))
    return pairs


def _join_pdf_parts(pairs):
    """Keep the first line and the full page interval. Never join unnumbered duplicates."""
    result = []
    index = 0
    while index < len(pairs):
        first = pairs[index]
        if len(first) == 3:
            result.append(first)
            index += 1
            continue
        label, _, start, (part, count) = first
        if part != 1 or not 2 <= count <= 64 or index + count > len(pairs):
            raise Unsupported("broken-continuation")
        parts = pairs[index:index + count]
        for offset, entry in enumerate(parts):
            if (
                len(entry) != 4 or entry[0] != label or entry[3] != (offset + 1, count)
                or entry[2]["number"] != start["number"] + offset or entry[2]["line"] != 3
            ):
                raise Unsupported("broken-continuation")
        location = dict(start, endPage=start["number"] + count - 1)
        result.append([label, "".join(entry[1] for entry in parts), location])
        index += count
    return result


def _print_rows(page, operations, previous):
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
    # Skia uses a single vertical coordinate system across the print job.
    # The next page must advance by the clip depth, up to CSS pixel rounding.
    # Otherwise even identical field labels can join two unrelated records.
    frame = (scale, height, x, y, width, depth, zoom, dx)
    if previous is None:
        expected_y = y
    else:
        prior_frame, prior_y = previous
        if prior_frame != frame:
            raise Unsupported("layout-mismatch")
        expected_y = prior_y - depth
    if abs(dy - expected_y) >= zoom:
        raise Unsupported("layout-mismatch")
    fonts, rows, ends = {}, {}, {}
    marked, groups = [], {}
    vertical, horizontal = {}, {}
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
            if op == b"EMC":
                if span is not None or not marked:
                    raise Unsupported("unreliable-text")
                marked.pop()
            continue
        if op == b"gs":
            if page["/Resources"]["/ExtGState"][args[0]] != {"/ca": 1, "/BM": "/Normal"}:
                raise Unsupported("visual-content")
        elif op == b"re" and not started:
            # Dark rules are narrow. Large fills must be pale table backgrounds.
            if data[index + 1][1] != b"f" or (min(ink) < 0.65 and min(map(abs, args[2:])) > 4):
                raise Unsupported("visual-content")
            # Chromium paints the grid before text with one-pixel filled strips.
            # Use both axes to distinguish a soft wrap from a missing cell.
            a, b, w, h = args
            if w == 1 and h >= 20:
                vertical.setdefault((b, b + h), []).append(a)
            if h == 1 and w >= 20:
                horizontal.setdefault(b, set()).add((a, a + w))
        elif op == b"f" and not started and data[index - 1][1] == b"re":
            continue
        elif op == b"rg":
            ink = args
        elif op == b"BDC":
            tag, attrs = args
            if tag == "/Span" and set(attrs) == {"/ActualText"} and span is None:
                span = attrs["/ActualText"]
                marked.append(marked[-1] if marked else None)
            elif tag == "/OC" or set(attrs) != {"/MCID"}:
                raise Unsupported("unreliable-text")
            else:
                marked.append(index)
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
                # Map known Skia variants only, never arbitrary replacement text.
                equivalent = (span, glyphs) in (("・", "‧"), ("民", "⺠"))
                if not equivalent and normalize("NFKC", span) != normalize("NFKC", glyphs):
                    raise Unsupported("unreliable-text")
                if equivalent or span == "　" or (len(glyphs) == 1 and "⼀" <= glyphs <= "⿕"):
                    glyphs = span
                span = None
            # Skia may draw all lines in one cell before returning to the first
            # baseline to paint its neighbour. Check overlap per baseline.
            cells, prior_size = rows.get(baseline, ({}, 0))
            groups.setdefault(baseline, set()).add(marked[-1] if marked else None)
            if cells:
                gap = cursor - ends[baseline, next(reversed(cells))]
                if gap < -0.22 * size or (left in cells and gap > 0.5 * size):
                    raise Unsupported("layout-mismatch")
                if left < next(reversed(cells)):
                    raise Unsupported("layout-mismatch")
            if left not in cells and abs(cursor - left) > 0.5:
                raise Unsupported("layout-mismatch")
            cells[left] = cells.get(left, "") + glyphs
            rows[baseline] = cells, max(size, prior_size)
            ends[baseline, left] = cursor + advance
        else:
            raise Unsupported("visual-content")
    if not rows or in_text or marked or end != 2:
        raise Unsupported("unreadable-page")
    right = (x + width - dx) / zoom
    return _print_grid(rows, ends, vertical, horizontal, groups, right), (frame, dy)


def _print_grid(rows, ends, vertical, horizontal, groups, right):
    """Group drawn baselines only within closed, aligned rectangular cells."""
    physical = []
    for line, (baseline, (cells, size)) in enumerate(sorted(rows.items()), 1):
        if physical and baseline - physical[-1][1] < size:
            raise Unsupported("layout-mismatch")
        physical.append((line, baseline, cells, size))
    output = []

    def paragraph(row):
        line, baseline, cells, size = row
        if len(cells) != 1:
            raise Unsupported("irregular-table")
        # Two baselines belong to one stacked field only when the preceding
        # line reached the right margin and both share one marked text block.
        x, text = next(iter(cells.items()))
        if output and line > 1 and 14 <= size < 15 and "　" not in text:
            _, prior_y, prior_cells, prior_size = physical[line - 2]
            group = groups[baseline]
            target = output[-1][2]
            if (
                len(group) == 1 and None not in group and group == groups[prior_y]
                and len(target) == 1 and x in target and "　" in target[x]
                and x in prior_cells and right - ends[prior_y, x] < 2 * size
                and size == prior_size and 1.7 * size < baseline - prior_y < 2 * size
            ):
                target[x] += text
                return
        output.append(row)

    cursor = 0
    last_bottom = None
    for (top, bottom), edges in sorted(vertical.items()):
        if last_bottom is not None and top < last_bottom:
            raise Unsupported("irregular-table")
        last_bottom = bottom
        if not 3 <= len(edges) <= 7 or any(b - a < 20 for a, b in zip(edges, edges[1:])):
            raise Unsupported("irregular-table")
        # Collapsed borders belong to the preceding row, except at page edges.
        segments = {(a + (i > 0), b + 1) for i, (a, b) in enumerate(zip(edges, edges[1:]))}
        for edge in (top, bottom):
            if all(horizontal.get(y) != segments for y in (edge - 1, edge)):
                raise Unsupported("irregular-table")
        while cursor < len(physical) and physical[cursor][1] < top:
            paragraph(physical[cursor])
            cursor += 1
        start = cursor
        values = {}
        previous = {}
        while cursor < len(physical) and physical[cursor][1] < bottom:
            line, baseline, cells, size = physical[cursor]
            if baseline - size <= top or baseline + size / 4 >= bottom:
                raise Unsupported("irregular-table")
            if cursor == start:
                if len(cells) != len(edges) - 1:
                    raise Unsupported("irregular-table")
                bounds = dict(zip(cells, edges[1:]))
                if any(not 6 <= x - a <= 10 for x, a in zip(cells, edges)):
                    raise Unsupported("irregular-table")
            elif not cells.keys() <= previous.keys() or baseline - prior_y > size * 2.1:
                raise Unsupported("irregular-table")
            for x, text in cells.items():
                if ends[baseline, x] >= bounds[x]:
                    raise Unsupported("irregular-table")
                values[x] = values.get(x, "") + text
            prior_y, previous = baseline, cells
            cursor += 1
        if start == cursor:
            raise Unsupported("irregular-table")
        line, baseline, _, size = physical[start]
        output.append((line, baseline, values, size))
    for row in physical[cursor:]:
        paragraph(row)
    return output


def _print_parts(pages):
    lines, levels, records, breaks = [], [], [], set()
    previous = None
    for number, rows in enumerate(pages, 1):
        header = None
        for line, _, cells, size in rows:
            location = {"kind": "page", "number": number, "line": line}
            if len(cells) == 1:
                if header and any(abs(next(iter(cells)) - x) < 1 for x in header):
                    raise Unsupported("irregular-table")
                text = next(iter(cells.values()))
                lines.append([text, location])
                levels.append(3 if 16 <= size < 17 else 0)
                header = previous = None
            elif header is None:
                labels = list(cells.values())
                if len(set(labels)) != len(labels) or "ID" not in labels:
                    raise Unsupported("ambiguous-column")
                if previous and labels != list(previous.values()):
                    raise Unsupported("irregular-table")
                breaks.add(len(lines))
                header = cells
            else:
                if len(cells) != len(header) or any(abs(a - b) >= 1 for a, b in zip(cells, header)):
                    raise Unsupported("irregular-table")
                records.append({
                    label: [text, location] for label, text in zip(header.values(), cells.values())
                })
        previous = header
    result = _studio_parts(lines, [], levels, breaks)
    # In stacked lists a deadline can start the next page. Require an
    # independently observed complete record with the same ordered labels.
    complete = set()
    continued = set()
    for record in result["records"]:
        numbers = {position["number"] for _, position in record.values()}
        if len(numbers) == 1:
            complete.add(tuple(record))
        elif len(numbers) == 2 and max(numbers) - min(numbers) == 1:
            continued.add(tuple(record))
        else:
            raise Unsupported("layout-mismatch")
    if not continued <= complete:
        raise Unsupported("layout-mismatch")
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
    printed = []
    previous = None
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
            rows, previous = _print_rows(page, content.operations, previous)
            printed.append(rows)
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
        return {"pairs": _join_pdf_parts(pairs)}
    if chromium:
        return _print_parts(printed)
    return {"lines": lines, "tables": []}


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
