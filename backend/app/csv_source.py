"""Bounded in-memory source readers' common row and CSV parsing."""
import csv
import io
from dataclasses import dataclass

MAX_BYTES = 100 * 1024 * 1024
MAX_ROWS = 3_000_000
MAX_CELL = 32_768
MAX_COLUMNS = 16_384
CSV_ENCODINGS = ("utf-8", "utf-8-sig", "cp1252")
CSV_DELIMITERS = (",", ";", "\t", "|")


class SourceError(ValueError):
    """A safe error code for input that cannot be consumed."""


@dataclass(frozen=True)
class SourceRow:
    sheet_name: str
    source_row_number: int
    values: tuple[str, ...]
    numeric_columns: frozenset[int] = frozenset()
    date_columns: frozenset[int] = frozenset()
    formula_columns: frozenset[int] = frozenset()
    non_value_columns: frozenset[int] = frozenset()


def source_header(values: tuple[str, ...]) -> tuple[str, ...]:
    if len(values) > MAX_COLUMNS:
        raise SourceError("too_many_columns")
    if any(len(value) > MAX_CELL for value in values):
        raise SourceError("cell_too_large")
    if not values or any(not name.strip() for name in values) or len(set(values)) != len(values):
        raise SourceError("invalid_header")
    return values


def read_csv(
    data: bytes, *, max_bytes: int = MAX_BYTES, max_rows: int = MAX_ROWS,
    encoding: str = "utf-8-sig", delimiter: str = ",", header_row: int = 1,
    sample_rows: int | None = None,
) -> tuple[tuple[str, ...], tuple[SourceRow, ...]]:
    if len(data) > max_bytes:
        raise SourceError("upload_too_large")
    if (encoding not in CSV_ENCODINGS or delimiter not in CSV_DELIMITERS
            or type(header_row) is not int or not 1 <= header_row <= 100):
        raise SourceError("invalid_parse_options")
    try:
        with io.TextIOWrapper(io.BytesIO(data), encoding=encoding, newline="") as stream:
            reader = csv.reader(stream, delimiter=delimiter, strict=True)
            while reader.line_num + 1 < header_row:
                if next(reader, None) is None or reader.line_num >= header_row:
                    raise SourceError("invalid_header")
            header = source_header(tuple(next(reader, ())))
            rows = []
            while sample_rows is None or len(rows) < sample_rows:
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
                formulas = frozenset(index for index, value in enumerate(row) if value.lstrip().startswith("="))
                rows.append(SourceRow("", first_line, tuple(row), formula_columns=formulas))
    except UnicodeDecodeError as exc:
        raise SourceError("invalid_encoding") from exc
    except csv.Error as exc:
        if str(exc).startswith("field larger than field limit"):
            raise SourceError("cell_too_large") from exc
        raise SourceError("malformed_csv") from exc
    return header, tuple(rows)
