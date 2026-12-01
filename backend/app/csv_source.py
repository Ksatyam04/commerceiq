"""Bounded CSV source reader. This does not yet implement canonical mapping."""
import csv
import io
from dataclasses import dataclass

MAX_BYTES = 100 * 1024 * 1024
MAX_ROWS = 3_000_000
MAX_CELL = 32_768


class SourceError(ValueError):
    """Input cannot safely be consumed as a CSV source."""


@dataclass(frozen=True)
class SourceRow:
    sheet_name: str
    source_row_number: int
    values: tuple[str, ...]


def read_csv(data: bytes, *, max_bytes: int = MAX_BYTES, max_rows: int = MAX_ROWS):
    if len(data) > max_bytes:
        raise SourceError("upload_too_large")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise SourceError("invalid_encoding") from exc
    try:
        reader = csv.reader(io.StringIO(text, newline=""), strict=True)
        header = next(reader, None)
        if not header or any(not name.strip() for name in header) or len(set(header)) != len(header):
            raise SourceError("invalid_header")
        if any(len(value) > MAX_CELL for value in header):
            raise SourceError("cell_too_large")
        rows = []
        while True:
            first_line = reader.line_num + 1
            row = next(reader, None)
            if row is None:
                break
            if len(rows) >= max_rows:
                raise SourceError("too_many_rows")
            if len(row) != len(header):
                raise SourceError("column_count_mismatch")
            if any(len(value) > MAX_CELL for value in row):
                raise SourceError("cell_too_large")
            rows.append(SourceRow("", first_line, tuple(row)))
    except csv.Error as exc:
        raise SourceError("malformed_csv") from exc
    return tuple(header), tuple(rows)
