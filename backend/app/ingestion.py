"""Offline retail canonicalization and quality reconciliation for one upload."""

import re
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from decimal import Context, Decimal, InvalidOperation, localcontext
from hashlib import sha256

from .csv_source import CSV_DELIMITERS, CSV_ENCODINGS, SourceError, SourceRow, read_csv
from .xlsx_source import SourceLimits, read_xlsx

REQUIRED_FIELDS = frozenset(("invoice_id", "product_id", "event_local", "quantity", "unit_price"))
OPTIONAL_FIELDS = frozenset(("customer_id", "country", "description", "external_line_id", "transaction_type", "currency"))
DATE_FORMATS = {
    "DD/MM/YYYY HH:mm": "%d/%m/%Y %H:%M",
    "MM/DD/YYYY HH:mm": "%m/%d/%Y %H:%M",
    "DD/MM/YYYY": "%d/%m/%Y",
    "MM/DD/YYYY": "%m/%d/%Y",
}
ISO_LOCAL = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?:[T ][0-9]{2}:[0-9]{2}"
    r"(?::[0-9]{2}(?:\.[0-9]{1,6})?)?(?:Z|[+-][0-2][0-9]:[0-5][0-9])?)?"
)
CURRENCY = re.compile(r"[A-Z]{3}")
XLSX_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]{1,4})?")
AMOUNT_ZERO = Decimal("0.0000000000")
BUCKETS = ("sale", "return", "excluded", "unparseable")


@dataclass(frozen=True)
class ParseOptions:
    date_format: str = "ISO8601"
    decimal_separator: str = "."
    thousands_separator: str | None = None
    encoding: str = "utf-8-sig"
    delimiter: str = ","
    header_row: int = 1

    def decimal_pattern(self) -> re.Pattern[str]:
        if (self.date_format not in DATE_FORMATS and self.date_format != "ISO8601"
                or self.decimal_separator not in (".", ",")
                or self.thousands_separator not in (None, ".", ",", " ")
                or self.thousands_separator == self.decimal_separator
                or self.encoding not in CSV_ENCODINGS
                or self.delimiter not in CSV_DELIMITERS
                or type(self.header_row) is not int or not 1 <= self.header_row <= 100):
            raise SourceError("invalid_parse_options")
        integer = r"[0-9]+"
        if self.thousands_separator is not None:
            group = re.escape(self.thousands_separator)
            integer = rf"(?:[0-9]{{1,3}}(?:{group}[0-9]{{3}})+|[0-9]+)"
        fraction = re.escape(self.decimal_separator)
        return re.compile(rf"[+-]?(?:{integer}(?:{fraction}[0-9]+)?|{fraction}[0-9]+)")


@dataclass(frozen=True)
class SemanticRules:
    cancellation_prefixes: tuple[str, ...] = ()
    transaction_type_values: Mapping[str, str] = field(default_factory=dict)
    non_merchandise_product_codes: tuple[str, ...] = ()
    duplicate_content_policy: str = "retain_and_flag"
    contradictory_sign_policy: str = "quarantine"
    missing_customer_policy: str = "retain_for_sales"

    def validate(self) -> None:
        if (len(self.cancellation_prefixes) > 10
                or any(not prefix.strip() or len(prefix) > 20 for prefix in self.cancellation_prefixes)
                or any(not value.strip() or kind not in ("sale", "return", "adjustment")
                       for value, kind in self.transaction_type_values.items())
                or len(self.non_merchandise_product_codes) > 1000
                or len(set(self.non_merchandise_product_codes)) != len(self.non_merchandise_product_codes)
                or any(not code.strip() or len(code) > 200 for code in self.non_merchandise_product_codes)
                or self.duplicate_content_policy != "retain_and_flag"
                or self.contradictory_sign_policy != "quarantine"
                or self.missing_customer_policy != "retain_for_sales"):
            raise SourceError("invalid_semantic_rules")


@dataclass(frozen=True)
class SheetMapping:
    sheet_name: str
    field_map: Mapping[str, str]
    parse_options: ParseOptions = ParseOptions()
    semantic_rules: SemanticRules = field(default_factory=SemanticRules)


@dataclass(frozen=True)
class CanonicalRow:
    upload_id: str
    sheet_name: str
    source_row_number: int
    invoice_id: str | None
    product_id: str | None
    event_local: datetime | None
    quantity: Decimal | None
    unit_price: Decimal | None
    signed_amount: Decimal | None
    customer_id: str | None
    country: str | None
    description: str | None
    external_line_id: str | None
    transaction_type: str | None
    currency: str | None
    bucket: str
    rule_codes: tuple[str, ...]

    @property
    def source_identity(self) -> tuple[str, str, int]:
        return self.upload_id, self.sheet_name, self.source_row_number

    def content_key(self) -> tuple:
        return (
            self.invoice_id, self.product_id, self.event_local.isoformat() if self.event_local else None,
            self.quantity, self.unit_price, self.customer_id, self.country, self.description,
            self.external_line_id, self.transaction_type, self.currency,
        )


@dataclass(frozen=True)
class QualityFinding:
    rule_code: str
    affected_rows: int
    parseable_amount: Decimal | None


@dataclass(frozen=True)
class Reconciliation:
    input_rows: int
    sale_rows: int
    return_rows: int
    excluded_rows: int
    unparseable_rows: int
    raw_signed_amount: Decimal
    accepted_sales_amount: Decimal
    accepted_returns_amount: Decimal
    excluded_parseable_amount: Decimal
    duplicate_sales_amount: Decimal
    duplicate_returns_amount: Decimal


@dataclass(frozen=True)
class IngestionResult:
    source_sha256: str
    currency: str
    timezone_name: str | None
    rows: tuple[CanonicalRow, ...]
    reconciliation: Reconciliation
    findings: tuple[QualityFinding, ...]
    blocking_rule_codes: tuple[str, ...]

    @property
    def timezone_basis(self) -> str:
        return "unknown" if self.timezone_name is None else "declared"


def _input_kind(original_name: str) -> str:
    if (not original_name or len(original_name) > 255 or original_name.endswith((" ", "."))
            or any(char in '<>:"/\\|?*' or ord(char) < 32 for char in original_name)):
        raise SourceError("unsafe_upload_name")
    stem, dot, extension = original_name.rpartition(".")
    if not stem.strip() or not dot or extension.lower() not in ("csv", "xlsx"):
        raise SourceError("unsupported_file_type")
    device_name = stem.split(".")[0].rstrip().upper()
    if device_name in {"CON", "PRN", "AUX", "NUL"} or re.fullmatch(r"(?:COM|LPT)[1-9¹²³]", device_name):
        raise SourceError("unsafe_upload_name")
    return extension.lower()


def _fixed_decimal(
    row: SourceRow, column: int, name: str, scale: int, options: ParseOptions,
    pattern: re.Pattern[str], reasons: list[str],
) -> Decimal | None:
    if column in row.date_columns or column in row.non_value_columns:
        reasons.append("invalid_" + name)
        return None
    raw = row.values[column].strip()
    if not raw:
        reasons.append("missing_" + name)
        return None
    native = column in row.numeric_columns
    if not (XLSX_NUMBER if native else pattern).fullmatch(raw):
        reasons.append("invalid_" + name)
        return None
    if not native:
        if options.thousands_separator is not None:
            raw = raw.replace(options.thousands_separator, "")
        raw = raw.replace(options.decimal_separator, ".")
    try:
        number = Decimal(raw)
        if number and number.adjusted() >= 18 - scale:
            reasons.append(name + "_overflow")
            return None
        fixed = number.quantize(Decimal(1).scaleb(-scale))
    except InvalidOperation:
        reasons.append("invalid_" + name)
        return None
    if fixed != number:
        reasons.append(name + "_excess_precision")
        return None
    return fixed if fixed else fixed.copy_abs()


def _local_date(raw: str | None, date_format: str, reasons: list[str]) -> datetime | None:
    if raw is None:
        reasons.append("missing_event_local")
        return None
    try:
        if date_format != "ISO8601":
            return datetime.strptime(raw, DATE_FORMATS[date_format])
        if ISO_LOCAL.fullmatch(raw):
            return datetime.fromisoformat(raw)
    except ValueError:
        pass
    reasons.append("invalid_date")
    return None


def _classify(
    invoice_id: str | None, product_id: str | None, quantity: Decimal | None, price: Decimal | None,
    transaction_type: str | None, rules: SemanticRules, non_merchandise: frozenset[str], reasons: list[str],
) -> str:
    kind = rules.transaction_type_values.get(transaction_type)
    cancelled = invoice_id is not None and invoice_id.startswith(rules.cancellation_prefixes)
    if product_id in non_merchandise:
        reasons.append("non_merchandise")
    if kind == "adjustment":
        reasons.append("unsupported_adjustment")
    elif transaction_type is not None and kind is None:
        reasons.append("unknown_transaction_type")
    if quantity is None or price is None:
        return "unparseable"
    if quantity == 0:
        reasons.append("zero_quantity")
    if price < 0:
        reasons.append("negative_price")
    if kind != "adjustment" and product_id not in non_merchandise:
        if (quantity > 0 and (cancelled or kind == "return")) or (
            kind == "sale" and (quantity < 0 or cancelled)
        ):
            reasons.append("contradictory_sign")
    if reasons:
        return "excluded"
    return "sale" if quantity > 0 else "return"


def _map_sheet(
    upload_id: str, header: tuple[str, ...], rows: tuple[SourceRow, ...],
    mapping: SheetMapping, currency: str, pattern: re.Pattern[str],
) -> Iterator[tuple[CanonicalRow, tuple]]:
    fields = mapping.field_map
    if (not REQUIRED_FIELDS <= fields.keys() or fields.keys() - REQUIRED_FIELDS - OPTIONAL_FIELDS
            or any(not 1 <= len(column) <= 200 for column in fields.values())):
        raise SourceError("invalid_field_map")
    columns = {name: index for index, name in enumerate(header)}
    if any(column not in columns for column in fields.values()):
        raise SourceError("unknown_mapped_column")
    indices = {field_name: columns[column] for field_name, column in fields.items()}
    mapped_indices = frozenset(indices.values())
    text_required = {indices[name] for name in ("invoice_id", "product_id", "event_local")}
    customer_column = indices.get("customer_id")
    options = mapping.parse_options
    rules = mapping.semantic_rules
    non_merchandise = frozenset(rules.non_merchandise_product_codes)
    for row in rows:
        if row.formula_columns & mapped_indices:
            raise SourceError("formula_in_mapped_field")
        values = {
            name: row.values[column].strip() or None
            for name, column in indices.items()
        }
        invoice_id, product_id = values["invoice_id"], values["product_id"]
        transaction_type = values.get("transaction_type")
        row_currency = values["currency"] if "currency" in values else currency
        reasons = []
        if row.non_value_columns & text_required:
            reasons.append("invalid_cell_type")
        if invoice_id is None:
            reasons.append("missing_invoice_id")
        if product_id is None:
            reasons.append("missing_product_id")
        if row_currency is None or not CURRENCY.fullmatch(row_currency):
            reasons.append("invalid_currency")
        elif row_currency != currency:
            reasons.append("currency_mismatch")
        date_format = "ISO8601" if indices["event_local"] in row.date_columns else options.date_format
        event_local = _local_date(values["event_local"], date_format, reasons)
        quantity = _fixed_decimal(row, indices["quantity"], "quantity", 4, options, pattern, reasons)
        price = _fixed_decimal(row, indices["unit_price"], "unit_price", 6, options, pattern, reasons)
        amount = quantity * price if quantity is not None and price is not None else None
        bucket = _classify(invoice_id, product_id, quantity, price, transaction_type, rules, non_merchandise, reasons)
        customer_id = None if customer_column in row.non_value_columns else values.get("customer_id")
        if customer_id is None:
            reasons.append("missing_customer_id")
        canonical = CanonicalRow(
            upload_id, row.sheet_name, row.source_row_number, invoice_id, product_id, event_local,
            quantity, price, amount, customer_id, values.get("country"), values.get("description"),
            values.get("external_line_id"), transaction_type, row_currency, bucket, tuple(reasons),
        )
        # Keep distinct invalid values distinct when comparing rows, without
        # including raw values in the returned quality report.
        invalid = (
            values["event_local"] if event_local is None else None,
            values["quantity"] if quantity is None else None,
            values["unit_price"] if price is None else None,
        )
        yield canonical, (*canonical.content_key(), invalid, bucket, tuple(reasons))


def _flag_identity(mapped: Iterator[tuple[CanonicalRow, tuple]]) -> list[CanonicalRow]:
    rows = []
    first_by_external_id = {}
    conflicts = set()
    seen = set()
    for row, key in mapped:
        if key in seen:
            row = replace(row, rule_codes=(*row.rule_codes, "duplicate_content"))
        seen.add(key)
        external_id = row.external_line_id
        if external_id is not None and first_by_external_id.setdefault(external_id, key) != key:
            conflicts.add(external_id)
        rows.append(row)
    for index, row in enumerate(rows):
        if row.external_line_id in conflicts:
            rows[index] = replace(
                row, bucket="excluded" if row.signed_amount is not None else "unparseable",
                rule_codes=(*row.rule_codes, "conflicting_external_line_id"),
            )
    return rows


def _summarize(rows: list[CanonicalRow]) -> tuple[Reconciliation, tuple[QualityFinding, ...]]:
    counts: Counter[str] = Counter()
    amounts = dict.fromkeys(BUCKETS, AMOUNT_ZERO)
    duplicates = dict.fromkeys(("sale", "return"), AMOUNT_ZERO)
    rule_counts: Counter[str] = Counter()
    rule_amounts: dict[str, Decimal] = {}
    raw_amount = AMOUNT_ZERO
    for row in rows:
        counts[row.bucket] += 1
        rule_counts.update(row.rule_codes)
        if row.signed_amount is None:
            if row.bucket != "unparseable":
                raise SourceError("reconciliation_failed")
            continue
        if row.bucket not in ("sale", "return", "excluded"):
            raise SourceError("reconciliation_failed")
        raw_amount += row.signed_amount
        amounts[row.bucket] += row.signed_amount
        if "duplicate_content" in row.rule_codes and row.bucket in duplicates:
            duplicates[row.bucket] += row.signed_amount
        for code in row.rule_codes:
            rule_amounts[code] = rule_amounts.get(code, AMOUNT_ZERO) + row.signed_amount
    if (raw_amount != sum(amounts.values(), AMOUNT_ZERO)
            or sum(counts[bucket] for bucket in BUCKETS) != len(rows)):
        raise SourceError("reconciliation_failed")
    for total in (raw_amount, *amounts.values(), *duplicates.values(), *rule_amounts.values()):
        if total and total.adjusted() >= 28:
            raise SourceError("aggregate_amount_overflow")
    return (
        Reconciliation(
            len(rows), counts["sale"], counts["return"], counts["excluded"], counts["unparseable"],
            raw_amount, amounts["sale"], amounts["return"], amounts["excluded"],
            duplicates["sale"], duplicates["return"],
        ),
        tuple(QualityFinding(code, count, rule_amounts.get(code)) for code, count in sorted(rule_counts.items())),
    )


def ingest_upload(
    data: bytes, *, original_name: str, upload_id: str, mappings: Sequence[SheetMapping],
    currency: str, timezone_name: str | None = None, limits: SourceLimits = SourceLimits(),
    sample_rows: int | None = None,
) -> IngestionResult:
    """Apply explicitly selected mappings to bytes from one original upload."""
    kind = _input_kind(original_name)
    if not CURRENCY.fullmatch(currency):
        raise SourceError("invalid_dataset_currency")
    if timezone_name is not None and not timezone_name.strip():
        raise SourceError("invalid_timezone_name")
    sheet_headers = {mapping.sheet_name: mapping.parse_options.header_row for mapping in mappings}
    if not mappings or len(sheet_headers) != len(mappings):
        raise SourceError("invalid_sheet_selection")
    patterns = []
    for mapping in mappings:
        mapping.semantic_rules.validate()
        patterns.append(mapping.parse_options.decimal_pattern())
    if kind == "csv":
        if tuple(sheet_headers) != ("",):
            raise SourceError("invalid_sheet_selection")
        options = mappings[0].parse_options
        sheets = {"": read_csv(data, max_bytes=limits.max_bytes, max_rows=limits.max_rows,
                               encoding=options.encoding, delimiter=options.delimiter,
                               header_row=options.header_row, sample_rows=sample_rows)}
    else:
        sheets = read_xlsx(data, sheet_headers, limits=limits, sample_rows=sample_rows)

    mapped = (
        item
        for mapping, pattern in zip(mappings, patterns, strict=True)
        for item in _map_sheet(upload_id, *sheets[mapping.sheet_name], mapping, currency, pattern)
    )
    # Up to 36 digits per product and seven additional digits for a bounded sum.
    with localcontext(Context(prec=50)):
        rows = _flag_identity(mapped)
        reconciliation, findings = _summarize(rows)
    blocking_codes = {"currency_mismatch", "invalid_currency", "conflicting_external_line_id"}
    return IngestionResult(
        sha256(data).hexdigest(), currency, timezone_name, tuple(rows), reconciliation, findings,
        tuple(finding.rule_code for finding in findings if finding.rule_code in blocking_codes),
    )
