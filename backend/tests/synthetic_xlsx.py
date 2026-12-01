"""Generate small original XLSX bytes without a data download or workbook library."""

from io import BytesIO
from xml.sax.saxutils import escape, quoteattr
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
DOC_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
REL = "http://schemas.openxmlformats.org/package/2006/relationships"
TYPES = "http://schemas.openxmlformats.org/package/2006/content-types"
MEDIA = "application/vnd.openxmlformats-officedocument.spreadsheetml."


def row(number, *values):
    cells = []
    for column, value in zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ", values):
        if value is None:
            continue
        if isinstance(value, str):
            data = f't="inlineStr"><is><t xml:space="preserve">{escape(value)}</t></is>'
        else:
            data = value[0]
        cells.append(f'<c r="{column}{number}" {data}</c>')
    return f'<row r="{number}">{"".join(cells)}</row>'


def book_parts(sheets, *, shared_strings=None, styles=None, date_1904=False):
    declarations = []
    links = []
    overrides = []
    parts = {}
    for index, (name, rows) in enumerate(sheets.items(), 1):
        target = f"worksheets/sheet{index}.xml"
        declarations.append(f'<sheet name={quoteattr(name)} sheetId="{index}" r:id="rId{index}"/>')
        links.append(f'<Relationship Id="rId{index}" Type="{DOC_REL}/worksheet" Target="{target}"/>')
        overrides.append(f'<Override PartName="/xl/{target}" ContentType="{MEDIA}worksheet+xml"/>')
        parts["xl/" + target] = f'<worksheet xmlns="{MAIN}"><sheetData>{"".join(rows)}</sheetData></worksheet>'
    for kind, xml in (("sharedStrings", shared_strings), ("styles", styles)):
        if xml is not None:
            links.append(f'<Relationship Id="{kind}" Type="{DOC_REL}/{kind}" Target="{kind}.xml"/>')
            overrides.append(f'<Override PartName="/xl/{kind}.xml" ContentType="{MEDIA}{kind}+xml"/>')
            parts[f"xl/{kind}.xml"] = xml
    date_system = '<workbookPr date1904="1"/>' if date_1904 else ""
    parts.update({
        "[Content_Types].xml": (
            f'<Types xmlns="{TYPES}"><Default Extension="rels" ContentType="{REL}+xml"/>'
            f'<Override PartName="/xl/workbook.xml" ContentType="{MEDIA}sheet.main+xml"/>'
            f'{"".join(overrides)}</Types>'
        ),
        "_rels/.rels": (
            f'<Relationships xmlns="{REL}"><Relationship Id="rId1" '
            f'Type="{DOC_REL}/officeDocument" Target="xl/workbook.xml"/></Relationships>'
        ),
        "xl/workbook.xml": (
            f'<workbook xmlns="{MAIN}" xmlns:r="{DOC_REL}">{date_system}'
            f'<sheets>{"".join(declarations)}</sheets></workbook>'
        ),
        "xl/_rels/workbook.xml.rels": f'<Relationships xmlns="{REL}">{"".join(links)}</Relationships>',
    })
    return parts


def zip_parts(parts):
    stream = BytesIO()
    with ZipFile(stream, "w", compression=ZIP_DEFLATED) as archive:
        for name, data in parts.items():
            member = ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            archive.writestr(member, data, compress_type=ZIP_DEFLATED)
    return stream.getvalue()
