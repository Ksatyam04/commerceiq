"""Read selected worksheets from a bounded, non-extracted OOXML package."""

import io
import re
import stat
import struct
import zlib
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Context, Decimal, InvalidOperation, localcontext
from pathlib import PurePosixPath
from xml.etree.ElementTree import Element, TreeBuilder
from xml.parsers import expat
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile

from .csv_source import MAX_BYTES, MAX_CELL, MAX_COLUMNS, MAX_ROWS, SourceError, SourceRow, source_header

SHEET = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
PACKAGE_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
CONTENT = "{http://schemas.openxmlformats.org/package/2006/content-types}"
OFFICE_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
WORKBOOK_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"
CELL_REF = re.compile(r"([A-Z]{1,3})([1-9][0-9]{0,6})")
DATE_FORMAT_LITERALS = re.compile(r'"[^"]*"|\\.|_.|\*.|\[[^\]]*\]')
CELL_TEXT_TAGS = frozenset(SHEET + tag for tag in ("t", "v", "f"))
EXCEL_ROWS = 1_048_576


@dataclass(frozen=True)
class SourceLimits:
    max_bytes: int = MAX_BYTES
    max_rows: int = MAX_ROWS
    max_entry_bytes: int = 128 * 1024 * 1024
    max_expanded_bytes: int = 512 * 1024 * 1024
    max_entries: int = 2_048


def _safe_xml(archive: ZipFile, name: str, root: str, items: dict[str, str]) -> Iterator[Element]:
    """Collect only requested elements and forbid DTDs in every parsed part."""
    parser = expat.ParserCreate(namespace_separator="}")
    stack: list[str] = []
    pending: list[Element] = []
    text_lengths: list[int] = []
    builder: TreeBuilder | None = None
    capture_depth = 0

    def expanded(tag: str) -> str:
        return "{" + tag if "}" in tag else tag

    def start(raw_tag: str, attributes: dict[str, str]) -> None:
        nonlocal builder, capture_depth
        tag = expanded(raw_tag)
        if len(stack) >= 64 or (not stack and tag != root):
            raise SourceError("malformed_xlsx_xml")
        parent = items.get(tag)
        expected_depth = 1 if parent == root else 2
        if builder is None and len(stack) == expected_depth and parent == stack[-1]:
            builder = TreeBuilder()
            capture_depth = len(stack)
        if builder is not None:
            builder.start(tag, {expanded(key): value for key, value in attributes.items()})
            text_lengths.append(0)
        stack.append(tag)

    def end(raw_tag: str) -> None:
        nonlocal builder
        stack.pop()
        if builder is not None:
            builder.end(expanded(raw_tag))
            text_lengths.pop()
            if len(stack) == capture_depth:
                pending.append(builder.close())
                builder = None

    def characters(value: str) -> None:
        if builder is not None and stack[-1] in CELL_TEXT_TAGS:
            text_lengths[-1] += len(value)
            if text_lengths[-1] > MAX_CELL:
                raise SourceError("cell_too_large")
            builder.data(value)

    def reject_doctype(*_args: object) -> None:
        raise SourceError("unsafe_xlsx_xml")

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = characters
    parser.StartDoctypeDeclHandler = reject_doctype
    try:
        with archive.open(name) as stream:
            while chunk := stream.read(32 * 1024):
                parser.Parse(chunk, False)
                yield from pending
                pending.clear()
            parser.Parse(b"", True)
            yield from pending
    except SourceError:
        raise
    except (expat.ExpatError, LookupError, ValueError) as exc:
        raise SourceError("malformed_xlsx_xml") from exc


def _unsafe_path_text(value: str) -> bool:
    return any(char in value for char in "\\:%?#") or any(ord(char) < 32 for char in value)


def _validate_members(archive: ZipFile, limits: SourceLimits) -> set[str]:
    entries = archive.infolist()
    if len(entries) > limits.max_entries:
        raise SourceError("too_many_archive_entries")
    seen: set[str] = set()
    files: set[str] = set()
    expanded_bytes = 0
    for entry in entries:
        name = entry.orig_filename.removesuffix("/")
        if (_unsafe_path_text(name) or any(not part or part.endswith((" ", ".")) for part in name.split("/"))
                or stat.S_ISLNK(entry.external_attr >> 16)):
            raise SourceError("unsafe_archive_path")
        key = name.casefold()
        if key in seen:
            raise SourceError("duplicate_archive_entry")
        seen.add(key)
        if entry.flag_bits & 1:
            raise SourceError("encrypted_workbook")
        if entry.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
            raise SourceError("unsupported_archive_compression")
        if entry.file_size > limits.max_entry_bytes:
            raise SourceError("archive_entry_too_large")
        expanded_bytes += entry.file_size
        if expanded_bytes > limits.max_expanded_bytes:
            raise SourceError("archive_expanded_too_large")
        if "vbaproject" in key or key.startswith(("xl/macrosheets/", "xl/activex/")):
            raise SourceError("macro_workbook")
        if key.startswith("xl/externallinks/"):
            raise SourceError("external_workbook_link")
        if not entry.is_dir():
            files.add(entry.filename)
    return files


def _relationship_target(name: str, target: str) -> str:
    if not target or _unsafe_path_text(target) or target.startswith("//"):
        raise SourceError("unsafe_archive_path")
    parts = [] if target.startswith("/") or name == "_rels/.rels" else name.split("/")[:-2]
    for part in target.removeprefix("/").split("/"):
        if part == ".." and parts:
            parts.pop()
        elif part in ("", ".", ".."):
            raise SourceError("unsafe_archive_path")
        else:
            parts.append(part)
    if not parts:
        raise SourceError("unsafe_archive_path")
    return "/".join(parts)


def _relationships(archive: ZipFile, files: set[str]) -> dict[str, dict[str, tuple[str, str]]]:
    relationships = {}
    for name in sorted(files):
        if not name.casefold().endswith(".rels"):
            continue
        root = PACKAGE_REL + "Relationships"
        links: dict[str, tuple[str, str]] = {}
        for rel in _safe_xml(archive, name, root, {PACKAGE_REL + "Relationship": root}):
            kind = rel.get("Type", "")
            mode = rel.get("TargetMode", "Internal")
            if mode == "External" or kind.endswith(("/externalLink", "/externalLinkPath")):
                raise SourceError("external_workbook_link")
            if "vba" in kind.casefold() or "macrosheet" in kind.casefold():
                raise SourceError("macro_workbook")
            key = rel.get("Id", "")
            if not key or not kind or key in links or mode != "Internal":
                raise SourceError("malformed_xlsx")
            target = _relationship_target(name, rel.get("Target", ""))
            if target not in files:
                raise SourceError("malformed_xlsx")
            links[key] = kind, target
        relationships[name] = links
    return relationships


def _workbook_type(archive: ZipFile, workbook: str) -> None:
    root = CONTENT + "Types"
    items = {CONTENT + tag: root for tag in ("Default", "Override")}
    is_xlsx = False
    for item in _safe_xml(archive, "[Content_Types].xml", root, items):
        kind = item.get("ContentType", "")
        if any(marker in kind.casefold() for marker in ("macroenabled", "vba", "macrosheet", "activex")):
            raise SourceError("macro_workbook")
        if item.get("PartName") == "/" + workbook:
            is_xlsx = kind == WORKBOOK_TYPE
    if not is_xlsx:
        raise SourceError("unsupported_workbook_type")


def _only_part(links: Mapping[str, tuple[str, str]], kind: str, *, required: bool = False) -> str | None:
    parts = [target for relation, target in links.values() if relation == OFFICE_REL + "/" + kind]
    if len(parts) > 1 or (required and not parts):
        raise SourceError("malformed_xlsx")
    return parts[0] if parts else None


def _text(element: Element) -> str:
    chunks = [node.text or "" for node in element.findall(SHEET + "t")]
    chunks.extend(node.text or "" for node in element.findall(f"{SHEET}r/{SHEET}t"))
    value = "".join(chunks)
    if len(value) > MAX_CELL:
        raise SourceError("cell_too_large")
    return value


def _index(value: str, maximum: int) -> int:
    if not re.fullmatch(r"[0-9]{1,9}", value) or not 0 <= int(value) < maximum:
        raise SourceError("malformed_xlsx_cell")
    return int(value)


def _date_styles(archive: ZipFile, name: str | None) -> tuple[bool, ...]:
    if name is None:
        return ()
    root = SHEET + "styleSheet"
    items = {SHEET + "numFmt": SHEET + "numFmts", SHEET + "xf": SHEET + "cellXfs"}
    date_formats = {14, 15, 16, 17, 22}
    cell_formats = []
    for item in _safe_xml(archive, name, root, items):
        number_format = _index(item.get("numFmtId", "0"), 1_000_000_000)
        if item.tag == SHEET + "xf":
            cell_formats.append(number_format)
        elif re.search("[yd]", DATE_FORMAT_LITERALS.sub("", item.get("formatCode", "")), re.IGNORECASE):
            date_formats.add(number_format)
    return tuple(number_format in date_formats for number_format in cell_formats)


def _serial_date(value: str, date_1904: bool) -> str:
    """Translate a native date serial to local ISO text, retaining invalid input for mapping."""
    if len(value) > 36 or not re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]*)?(?:[eE][+-]?[0-9]{1,3})?", value):
        return value
    try:
        with localcontext(Context(prec=40)):
            serial = Decimal(value)
            if not -693_595 <= serial <= 2_958_465:
                return value
            if date_1904:
                origin = datetime(1904, 1, 1)
            else:
                if 60 <= serial < 61:
                    return value  # Excel's fictitious 1900-02-29.
                origin = datetime(1899, 12, 30 if serial >= 61 else 31)
            micros = int(round(serial * 86_400_000_000))
            return (origin + timedelta(microseconds=micros)).isoformat()
    except (InvalidOperation, OverflowError):
        return value


def _cell_value(
    cell: Element, strings: tuple[str, ...], date_styles: tuple[bool, ...], date_1904: bool,
) -> tuple[str, str]:
    if cell.find(SHEET + "f") is not None:
        return "", "formula"
    kind = cell.get("t", "n")
    value = cell.findtext(SHEET + "v", "")
    if len(value) > MAX_CELL:
        raise SourceError("cell_too_large")
    if kind == "s":
        return strings[_index(value, len(strings))], "text"
    if kind == "inlineStr":
        inline = cell.find(SHEET + "is")
        return (_text(inline) if inline is not None else ""), "text"
    if kind == "n":
        style = cell.get("s")
        if style is not None and date_styles and date_styles[_index(style, len(date_styles))]:
            return _serial_date(value, date_1904), "date"
        return value, "numeric"
    if kind in ("str", "b", "d", "e"):
        return value, "date" if kind == "d" else kind
    raise SourceError("malformed_xlsx_cell")


def _worksheet(
    archive: ZipFile, path: str, name: str, header_row: int, max_rows: int,
    strings: tuple[str, ...], date_styles: tuple[bool, ...], date_1904: bool,
    sample_rows: int | None = None,
) -> tuple[tuple[str, ...], tuple[SourceRow, ...]]:
    header = None
    rows = []
    previous_row = 0
    items = {SHEET + "row": SHEET + "sheetData"}
    for row in _safe_xml(archive, path, SHEET + "worksheet", items):
        number = _index(row.get("r", str(previous_row + 1)), EXCEL_ROWS + 1)
        if number <= previous_row:
            raise SourceError("malformed_xlsx_row")
        previous_row = number
        if number < header_row:
            continue
        if number > header_row and header is None:
            raise SourceError("invalid_header")
        cells = {}
        previous_column = -1
        for cell in row.findall(SHEET + "c"):
            ref = cell.get("r")
            column = previous_column + 1
            if ref is not None:
                match = CELL_REF.fullmatch(ref)
                if match is None or int(match[2]) != number:
                    raise SourceError("malformed_xlsx_cell")
                ordinal = 0
                for char in match[1]:
                    ordinal = ordinal * 26 + ord(char) - ord("A") + 1
                column = ordinal - 1
            if not previous_column < column < MAX_COLUMNS:
                raise SourceError("malformed_xlsx_cell")
            previous_column = column
            value, kind = _cell_value(cell, strings, date_styles, date_1904)
            if value or kind == "formula":
                cells[column] = (value, kind)
        if number == header_row:
            if any(kind == "formula" for _, kind in cells.values()):
                raise SourceError("formula_in_header")
            header = source_header(tuple(cells.get(i, ("", ""))[0] for i in range(max(cells, default=-1) + 1)))
        elif cells:
            if len(rows) >= max_rows:
                raise SourceError("too_many_rows")
            if max(cells) >= len(header):
                raise SourceError("column_count_mismatch")
            rows.append(SourceRow(
                name, number, tuple(cells.get(i, ("", ""))[0] for i in range(len(header))),
                numeric_columns=frozenset(i for i, (_, kind) in cells.items() if kind == "numeric"),
                date_columns=frozenset(i for i, (_, kind) in cells.items() if kind == "date"),
                formula_columns=frozenset(i for i, (_, kind) in cells.items() if kind == "formula"),
                non_value_columns=frozenset(i for i, (_, kind) in cells.items() if kind in ("b", "e")),
            ))
            if sample_rows is not None and len(rows) >= sample_rows:
                break
    if header is None:
        raise SourceError("invalid_header")
    return header, tuple(rows)


def read_xlsx(
    data: bytes, sheet_headers: Mapping[str, int] | None, *, limits: SourceLimits = SourceLimits(),
    sample_rows: int | None = None, profile_warnings: list[str] | None = None,
) -> dict[str, tuple[tuple[str, ...], tuple[SourceRow, ...]]]:
    if len(data) > limits.max_bytes:
        raise SourceError("upload_too_large")
    if sheet_headers is not None and (not sheet_headers or any(
        not name or type(row) is not int or not 1 <= row <= 100 for name, row in sheet_headers.items()
    )):
        raise SourceError("invalid_sheet_selection")
    if data.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        raise SourceError("encrypted_or_legacy_workbook")
    if not data.startswith(b"PK\x03\x04"):
        raise SourceError("malformed_xlsx")
    try:
        with ZipFile(io.BytesIO(data)) as archive:
            files = _validate_members(archive, limits)
            if archive.testzip() is not None:
                raise SourceError("malformed_xlsx")
            rels = _relationships(archive, files)
            workbook = _only_part(rels.get("_rels/.rels", {}), "officeDocument", required=True)
            _workbook_type(archive, workbook)
            path = PurePosixPath(workbook)
            workbook_rels = rels.get(str(path.parent / "_rels" / (path.name + ".rels")), {})
            sheets = {}
            date_1904 = False
            root = SHEET + "workbook"
            items = {SHEET + "sheet": SHEET + "sheets", SHEET + "workbookPr": root}
            sheet_targets = set()
            for item in _safe_xml(archive, workbook, root, items):
                if item.tag == SHEET + "workbookPr":
                    date_1904 = item.get("date1904") in ("1", "true")
                    continue
                name = item.get("name", "")
                kind, target = workbook_rels.get(item.get(f"{{{OFFICE_REL}}}id"), ("", ""))
                if not name or name in sheets or not target or target in sheet_targets:
                    raise SourceError("malformed_xlsx")
                sheets[name] = target if kind == OFFICE_REL + "/worksheet" else None
                sheet_targets.add(target)
            if sheet_headers is None:
                names = [name for name, target in sheets.items() if target is not None]
                if len(names) > 20 and profile_warnings is not None:
                    profile_warnings.append("profile_sheet_limit")
                sheet_headers = dict.fromkeys(names[:20], 1)
            if not sheet_headers or any(name not in sheets or sheets[name] is None for name in sheet_headers):
                raise SourceError("unknown_worksheet")
            strings_path = _only_part(workbook_rels, "sharedStrings")
            strings = ()
            if strings_path is not None:
                root = SHEET + "sst"
                strings = tuple(_text(item) for item in
                                _safe_xml(archive, strings_path, root, {SHEET + "si": root}))
            styles = _date_styles(archive, _only_part(workbook_rels, "styles"))
            result = {}
            remaining = limits.max_rows
            for name, header_row in sheet_headers.items():
                try:
                    result[name] = _worksheet(archive, sheets[name], name, header_row, remaining,
                                              strings, styles, date_1904, sample_rows)
                except SourceError as exc:
                    if profile_warnings is None:
                        raise
                    profile_warnings.append(f"worksheet_profile_{exc}")
                    result[name] = ((), ())
                remaining -= len(result[name][1])
            return result
    except (BadZipFile, EOFError, KeyError, OSError, RuntimeError, UnicodeError, struct.error, zlib.error) as exc:
        raise SourceError("malformed_xlsx") from exc
