"""Private upload storage and bounded source profiling and preview."""

import csv
import os
import re
from datetime import datetime
from decimal import Context, localcontext
from hashlib import sha256
from pathlib import Path
from uuid import UUID

from fastapi import Request
from python_multipart import MultipartParser
from python_multipart.exceptions import MultipartParseError
from python_multipart.multipart import parse_options_header
from starlette.concurrency import run_in_threadpool

from .csv_source import CSV_DELIMITERS, CSV_ENCODINGS, MAX_BYTES, SourceError, read_csv
from .db import ROOT
from .http_contract import Problem
from .ingestion import _flag_identity, _input_kind, _map_sheet
from .xlsx_source import read_xlsx

MIME = {"csv": "text/csv", "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
FILE_LIMIT = MAX_BYTES
ENCODING_LIMIT = max(map(len, CSV_ENCODINGS))
PREVIEW_ROWS = 20
PROFILE_ROWS = 40
PROFILE_COLUMNS = 256
PRIVATE_ROOT = ROOT / "data" / "uploads"


def private_path(root: Path, key: str) -> Path:
    path = (root / key).resolve()
    if not path.is_relative_to(root.resolve()) or path == root.resolve():
        raise SourceError("invalid_storage_key")
    return path


def raw_key(tenant_id: UUID, file_id: UUID) -> str:
    return f"commerce/{tenant_id}/uploads/{file_id}"


def verified_bytes(root, upload):
    if upload["storage_key"] != raw_key(upload["tenant_id"], upload["stored_file_id"]):
        raise SourceError("invalid_storage_key")
    path = private_path(root, upload["storage_key"])
    if path.stat().st_size != upload["size_bytes"] or path.stat().st_size > MAX_BYTES:
        raise SourceError("source_integrity_failed")
    with path.open("rb") as source:
        data = source.read(MAX_BYTES + 1)
    if len(data) != upload["size_bytes"] or sha256(data).hexdigest() != upload["sha256"]:
        raise SourceError("source_integrity_failed")
    return data


class MultipartUpload:
    """Write only the file part to a generated project-local staging path."""

    def __init__(self, output):
        self.output = output
        self.file_hash = sha256()
        self.size = 0
        self.name = None
        self.kind = None
        self.encoding = None
        self.done = False
        self.disposition = None
        self.part = None
        self.field = bytearray()
        self.value = bytearray()
        self.encoding_data = bytearray()
        self.header_bytes = 0
        self.parts = 0

    def part_begin(self):
        self.parts += 1
        if self.parts > 2:
            raise SourceError("invalid_upload_form")
        self.disposition = None
        self.part = None
        self.header_bytes = 0

    def append_header(self, target, data, start, end):
        self.header_bytes += end - start
        if self.header_bytes > 8192:
            raise SourceError("invalid_upload_form")
        target.extend(data[start:end])

    def header_end(self):
        if self.field.lower() == b"content-disposition":
            if self.disposition is not None:
                raise SourceError("invalid_upload_form")
            self.disposition = bytes(self.value)
        self.field.clear()
        self.value.clear()

    def headers_finished(self):
        kind, options = parse_options_header(self.disposition)
        self.part = options.get(b"name")
        if kind == b"form-data" and self.part == b"file" and self.name is None and b"filename" in options:
            self.name = options[b"filename"].decode("utf-8")
            self.kind = _input_kind(self.name)
        elif not (kind == b"form-data" and self.part == b"encoding" and self.encoding is None
                  and b"filename" not in options):
            raise SourceError("invalid_upload_form")

    def part_data(self, data, start, end):
        chunk = memoryview(data)[start:end]
        if self.part == b"file":
            self.size += len(chunk)
            if self.size > FILE_LIMIT:
                raise SourceError("upload_too_large")
            self.output.write(chunk)
            self.file_hash.update(chunk)
        else:
            if len(self.encoding_data) + len(chunk) > ENCODING_LIMIT:
                raise SourceError("invalid_upload_encoding")
            self.encoding_data.extend(chunk)

    def part_end(self):
        if self.part == b"encoding":
            self.encoding = self.encoding_data.decode("ascii")
            if self.encoding not in CSV_ENCODINGS:
                raise SourceError("invalid_upload_encoding")

    def end(self):
        self.done = True

    def parser(self, boundary):
        return MultipartParser(boundary, {
            "on_part_begin": self.part_begin,
            "on_header_field": lambda *args: self.append_header(self.field, *args),
            "on_header_value": lambda *args: self.append_header(self.value, *args),
            "on_header_end": self.header_end,
            "on_headers_finished": self.headers_finished,
            "on_part_data": self.part_data,
            "on_part_end": self.part_end,
            "on_end": self.end,
        })


def source_problem(exc):
    code = str(exc).upper()
    status = 413 if code == "UPLOAD_TOO_LARGE" else 422
    return Problem(status, code, "The source could not be processed with these file or mapping options.")


async def stream_upload(request: Request, staging: Path):
    media, options = parse_options_header(request.headers.get("content-type"))
    boundary = options.get(b"boundary", b"")
    if media != b"multipart/form-data" or not re.fullmatch(rb"[ -~]{1,70}", boundary):
        raise Problem(415, "UPLOAD_CONTENT_TYPE", "Send a multipart file and encoding.")
    body_limit = FILE_LIMIT + 32 * 1024
    staging.parent.mkdir(parents=True, exist_ok=True)
    try:
        with staging.open("xb") as output:
            upload = MultipartUpload(output)
            parser = upload.parser(boundary)
            consumed = 0
            async for chunk in request.stream():
                consumed += len(chunk)
                if consumed > body_limit:
                    raise SourceError("upload_too_large")
                await run_in_threadpool(parser.write, chunk)
            parser.finalize()
            if not upload.done or not upload.size or not upload.name or not upload.encoding:
                raise SourceError("invalid_upload_form")
            await run_in_threadpool(output.flush)
            await run_in_threadpool(os.fsync, output.fileno())
            return upload.name, upload.kind, upload.encoding, upload.size, upload.file_hash.hexdigest()
    except SourceError as exc:
        raise source_problem(exc) from exc
    except (MultipartParseError, UnicodeError) as exc:
        raise source_problem(SourceError("invalid_upload_form")) from exc


def read_sheet(data, kind, mapping, *, sample_rows):
    options = mapping.parse_options
    if kind == "xlsx":
        return read_xlsx(data, {mapping.sheet_name: options.header_row}, sample_rows=sample_rows)[mapping.sheet_name]
    if mapping.sheet_name:
        raise SourceError("invalid_sheet_selection")
    return read_csv(data, encoding=options.encoding, delimiter=options.delimiter,
                    header_row=options.header_row, sample_rows=sample_rows)


def preview_rows(data, kind, upload, mapping):
    header, rows = read_sheet(data, kind, mapping, sample_rows=PREVIEW_ROWS)
    with_decimal = mapping.parse_options.decimal_pattern()
    mapping.semantic_rules.validate()
    with localcontext(Context(prec=50)):
        canonical = _flag_identity(_map_sheet(str(upload["id"]), header, rows, mapping, upload["currency"], with_decimal))
    visible = ("upload_id", "sheet_name", "source_row_number", "invoice_id", "product_id", "event_local",
               "quantity", "unit_price", "signed_amount", "customer_id", "country", "bucket", "rule_codes")
    columns = {field: header.index(column) for field, column in mapping.field_map.items()}
    for source, row in zip(rows, canonical, strict=True):
        result = {field: getattr(row, field) for field in visible}
        for field in ("quantity", "unit_price", "signed_amount"):
            if result[field] is not None:
                result[field] = format(result[field], "f")
        for field in ("invoice_id", "product_id", "customer_id", "country"):
            if result[field] is not None:
                result[field] = result[field][:500]
        yield {**result, "original": {field: source.values[index][:500] or None for field, index in columns.items()}}


def infer_type(value):
    if re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?", value):
        return "number"
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return "string"
    return "datetime"


def profile_source(data, original_name, encoding):
    warnings = []
    delimiter = ","
    if _input_kind(original_name) == "xlsx":
        sheets = read_xlsx(data, None, sample_rows=PROFILE_ROWS, profile_warnings=warnings)
    else:
        try:
            sample = data[:65536].decode(encoding, errors="ignore").splitlines(keepends=True)
            if len(sample) > 1:
                sample.pop()
            delimiter = csv.Sniffer().sniff("".join(sample), delimiters="".join(CSV_DELIMITERS)).delimiter
        except csv.Error:
            warnings.append("delimiter_not_inferred")
        try:
            sheets = {"": read_csv(data, encoding=encoding, delimiter=delimiter, sample_rows=PROFILE_ROWS)}
        except SourceError as exc:
            if str(exc) not in ("invalid_header", "column_count_mismatch"):
                raise
            sheets = {"": ((), ())}
            warnings.append(f"csv_profile_{exc}")
    profile = []
    for name, (header, rows) in sheets.items():
        if len(header) > PROFILE_COLUMNS:
            warnings.append("profile_column_limit")
        columns = []
        for index, column in enumerate(header[:PROFILE_COLUMNS]):
            values = [row.values[index].strip() for row in rows]
            present = [value for value in values if value]
            kinds = {infer_type(value) for value in present}
            columns.append({
                "name": column[:200], "inferred_type": next(iter(kinds)) if len(kinds) == 1 else (
                    "mixed" if kinds else "empty"),
                "missing_count_sample": len(values) - len(present),
                "examples": [value[:500] or None for value in values[:5]],
            })
        profile.append({"sheet_name": name, "columns": columns, "sampled_rows": len(rows),
                        "estimated_rows": len(rows) if header and len(rows) < PROFILE_ROWS else None,
                        "delimiter": delimiter})
    return {"sheets": profile, "warnings": sorted(set(warnings))}
