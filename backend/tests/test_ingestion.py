import unittest
from dataclasses import replace
from datetime import datetime
from decimal import Decimal, localcontext
from hashlib import sha256

from backend.app.csv_source import MAX_CELL, SourceError
from backend.app.ingestion import ParseOptions, SemanticRules, SheetMapping, ingest_upload
from backend.app.xlsx_source import SourceLimits
from backend.tests.synthetic_xlsx import MAIN, book_parts, row, zip_parts

UPLOAD = "620fd053-bd62-479f-b799-325b31c695f6"
FIELDS = {
    "invoice_id": "bill",
    "product_id": "sku",
    "event_local": "local",
    "quantity": "units",
    "unit_price": "price",
}
HEADER = tuple(FIELDS.values())
SALE = ("R-18", "0007", "2026-03-04", "2.1250", "10.123456")


def csv_upload(data, mapping=None, **options):
    return ingest_upload(data, original_name=options.pop("original_name", "market.csv"),
                         upload_id=UPLOAD, mappings=[mapping or SheetMapping("", FIELDS)],
                         currency="USD", **options)


def xlsx_upload(data, mappings=None, **options):
    return ingest_upload(data, original_name="market.xlsx", upload_id=UPLOAD,
                         mappings=mappings or [SheetMapping("Market", FIELDS)], currency="USD", **options)


class IngestionTests(unittest.TestCase):
    def test_csv_exact_reconciliation_and_physical_lineage(self):
        data = (
            'Reçu du marché\n'
            'Commande;Article;Quand;Unités;Prix;Acheteur;Nature;Devise;Notes\n'
            'A-1;0007;04/03/2026 09:10;2,1250;10,123456;;retail;USD;"two\nlines"\n'
            'A-1;0007;04/03/2026 09:10;2,1250;10,123456;;retail;USD;retry\n'
            'A-1;0007;04/03/2026 09:10;1;0,000001;;retail;USD;different line\n'
            'X-A;0007;04/03/2026 09:10;-1,1250;10,123456;0042;refund;USD;return\n'
            'X-ERR;0007;04/03/2026 09:10;1;5,000001;0042;refund;USD;contradiction\n'
            'A-D;0007;31/02/2026 09:10;3;2,100001;0042;retail;USD;invalid date\n'
            'A-U;0011;04/03/2026 09:10;2;1;0042;mystery;USD;unsupported type\n'
            'X-Q;0011;04/03/2026 09:10;1;3;0042;writeoff;USD;adjustment first\n'
            'X-F;FEE;04/03/2026 09:10;1;4;0042;retail;USD;non-merchandise first\n'
            'A-N;0011;04/03/2026 09:10;two;2,2;0042;retail;USD;bad quantity\n'
        ).encode("cp1252")
        mapping = SheetMapping(
            "", dict(zip((*FIELDS, "customer_id", "transaction_type", "currency"),
                         ("Commande", "Article", "Quand", "Unités", "Prix", "Acheteur", "Nature", "Devise"))),
            ParseOptions("DD/MM/YYYY HH:mm", ",", ".", "cp1252", ";", 2),
            SemanticRules(("X-",), {"retail": "sale", "refund": "return", "writeoff": "adjustment"}, ("FEE",)),
        )
        result = csv_upload(data, mapping)
        self.assertEqual(result.source_sha256, sha256(data).hexdigest())
        self.assertEqual(result.timezone_basis, "unknown")
        self.assertIsNone(result.rows[0].event_local.tzinfo)
        self.assertEqual(result.rows[0].event_local, datetime(2026, 3, 4, 9, 10))
        self.assertEqual(result.rows[0].product_id, "0007")
        self.assertIsNone(result.rows[0].customer_id)
        self.assertEqual(result.rows[3].customer_id, "0042")
        self.assertEqual([r.source_identity for r in result.rows],
                         [(UPLOAD, "", n) for n in (3, 5, 6, 7, 8, 9, 10, 11, 12, 13)])
        self.assertEqual([r.bucket for r in result.rows],
                         ["sale", "sale", "sale", "return", *(["excluded"] * 5), "unparseable"])
        self.assertEqual(result.rows[0].rule_codes, ("missing_customer_id",))
        self.assertEqual(result.rows[1].rule_codes, ("missing_customer_id", "duplicate_content"))
        self.assertEqual(result.rows[2].rule_codes, ("missing_customer_id",))
        self.assertEqual([r.rule_codes for r in result.rows[4:]],
                         [(c,) for c in ("contradictory_sign", "invalid_date", "unknown_transaction_type",
                                         "unsupported_adjustment", "non_merchandise", "invalid_quantity")])
        self.assertIsNone(result.rows[-1].signed_amount)
        totals = result.reconciliation
        self.assertEqual((totals.input_rows, totals.sale_rows, totals.return_rows,
                          totals.excluded_rows, totals.unparseable_rows), (10, 3, 1, 5, 1))
        self.assertEqual(tuple(format(amount, "f") for amount in (
            totals.raw_signed_amount, totals.accepted_sales_amount, totals.accepted_returns_amount,
            totals.excluded_parseable_amount, totals.duplicate_sales_amount, totals.duplicate_returns_amount,
        )), ("51.9358050000", "43.0246890000", "-11.3888880000", "20.3000040000", "21.5123440000", "0.0000000000"))
        findings = {finding.rule_code: finding for finding in result.findings}
        self.assertEqual(findings["missing_customer_id"].affected_rows, 3)
        self.assertEqual(findings["invalid_date"].parseable_amount, Decimal("6.3000030000"))
        self.assertIsNone(findings["invalid_quantity"].parseable_amount)

    def test_xlsx_selects_sheets_and_preserves_native_cells_and_sparse_rows(self):
        shared = f'<sst xmlns="{MAIN}"><si><r><t>bi</t></r><r><t>ll</t></r></si><si><t>0008</t></si></sst>'
        styles = f'<styleSheet xmlns="{MAIN}"><cellXfs count="2"><xf numFmtId="0"/><xf numFmtId="22"/></cellXfs></styleSheet>'
        sheets = {
            "Harbor": [
                row(1, "December report"),
                row(3, ('t="s"><v>0</v>',), *HEADER[1:], "customer", "notes"),
                row(4, "Harbor-9", ('t="s"><v>1</v>',), ('s="1"><v>1.5</v>',), ('><v>2.2500</v>',),
                    ('><v>8.123456</v>',), None, ('><f>1+1</f><v>2</v>',)),
                row(7, "Bad Calendar", "0008", ('t="d"><v>2026-02-31</v>',),
                    ('><v>2</v>',), "1,0"),
            ],
            "Ridge": [
                row(1, "Item number", "Reference", "Count", "Cost", "Recorded"),
                row(4, "0008", "RET-4", ('><v>-2.5E-1</v>',), ('><v>8.123456</v>',), "04/03/2026"),
            ],
            "Ignored": [row(1, "unselected")],
        }
        data = zip_parts(book_parts(sheets, shared_strings=shared, styles=styles, date_1904=True))
        result = xlsx_upload(data, [
            SheetMapping("Harbor", {**FIELDS, "customer_id": "customer"},
                         ParseOptions("DD/MM/YYYY", ",", ".", header_row=3)),
            SheetMapping("Ridge", dict(zip(FIELDS, ("Reference", "Item number", "Recorded", "Count", "Cost"))),
                         ParseOptions("DD/MM/YYYY"), SemanticRules(("RET-",))),
        ], timezone_name="Asia/Kolkata")
        self.assertEqual(result.source_sha256, sha256(data).hexdigest())
        self.assertEqual(result.timezone_basis, "declared")
        self.assertEqual(result.timezone_name, "Asia/Kolkata")
        self.assertEqual([r.source_identity for r in result.rows],
                         [(UPLOAD, "Harbor", 4), (UPLOAD, "Harbor", 7), (UPLOAD, "Ridge", 4)])
        self.assertEqual([r.bucket for r in result.rows], ["sale", "excluded", "return"])
        self.assertEqual(result.rows[0].event_local, datetime(1904, 1, 2, 12))
        self.assertEqual(result.rows[2].event_local, datetime(2026, 3, 4))
        self.assertEqual(result.rows[0].product_id, "0008")
        self.assertIsNone(result.rows[0].customer_id)
        self.assertEqual(result.reconciliation.accepted_sales_amount, Decimal("18.2777760000"))
        self.assertEqual(result.reconciliation.accepted_returns_amount, Decimal("-2.0308640000"))
        self.assertEqual(result.reconciliation.excluded_parseable_amount, Decimal("2.0000000000"))
        self.assertEqual(result.reconciliation.raw_signed_amount, Decimal("18.2469120000"))

    def test_xlsx_date_serials_and_typed_non_numeric_cells(self):
        styles = (
            f'<styleSheet xmlns="{MAIN}"><numFmts count="1">'
            '<numFmt numFmtId="164" formatCode="yyyy-mm-dd hh:mm"/>'
            '</numFmts><cellXfs count="2"><xf numFmtId="0"/><xf numFmtId="164"/></cellXfs></styleSheet>'
        )
        rows = [
            row(1, *HEADER),
            row(2, "Bay-1", "0009", ('s="1"><v>59</v>',), ('t="b"><v>1</v>',), "2"),
            row(3, "Bay-1", "0009", ('s="1"><v>60</v>',), "1", "2"),
            row(4, "Bay-2", "0009", ('s="1"><v>61</v>',), "1", "2"),
        ]
        result = xlsx_upload(zip_parts(book_parts({"Market": rows}, styles=styles)))
        self.assertEqual([line.bucket for line in result.rows], ["unparseable", "excluded", "sale"])
        self.assertEqual(result.rows[0].event_local, datetime(1900, 2, 28))
        self.assertIsNone(result.rows[0].signed_amount)
        self.assertIn("invalid_quantity", result.rows[0].rule_codes)
        self.assertIsNone(result.rows[1].event_local)
        self.assertIn("invalid_date", result.rows[1].rule_codes)
        self.assertEqual(result.rows[2].event_local, datetime(1900, 3, 1))

    def test_exact_fixed_point_is_independent_of_callers_decimal_context(self):
        maximum = "R-9,S-44,2026-03-05,99999999999999.9999,999999999999.999999\n"
        header = ",".join(HEADER) + "\n"
        data = (header + maximum).encode()
        with localcontext() as ctx:
            ctx.prec = 6
            result = csv_upload(data)
        self.assertEqual(str(result.reconciliation.raw_signed_amount), "99999999999999999800000000.0000000001")
        self.assertEqual(result.reconciliation.raw_signed_amount, result.reconciliation.accepted_sales_amount)
        with self.assertRaisesRegex(SourceError, "^aggregate_amount_overflow$"):
            csv_upload((header + maximum * 101).encode())

    def test_numeric_rules_never_round_or_coerce_invalid_amounts(self):
        data = (
            "bill|sku|local|units|price\n"
            "a|001|03/04/2026|1 234,0500|2,5000000\n"
            "b|001|03/04/2026|12 34,05|2,5\n"
            "c|001|03/04/2026|100000000000000|1\n"
            "d|001|03/04/2026|1|1000000000000\n"
            "e|001|03/04/2026|1,00001|0,1000001\n"
            "f|001|03/04/2026|0|3\n"
            "g|001|03/04/2026|2|-3\n"
            "h|001|03/04/2026||4\n"
            "|001|03/04/2026|1|4\n"
        ).encode()
        result = csv_upload(data, SheetMapping("", FIELDS, ParseOptions("MM/DD/YYYY", ",", " ", delimiter="|")))
        self.assertEqual(result.rows[0].event_local, datetime(2026, 3, 4))
        self.assertEqual(result.rows[0].signed_amount, Decimal("3085.1250000000"))
        self.assertEqual([r.bucket for r in result.rows],
                         ["sale", *["unparseable"] * 4, "excluded", "excluded", "unparseable", "excluded"])
        codes = {f.rule_code for f in result.findings}
        self.assertTrue({"invalid_quantity", "quantity_overflow", "unit_price_overflow",
                         "quantity_excess_precision", "unit_price_excess_precision", "zero_quantity",
                         "negative_price", "missing_quantity", "missing_invoice_id"} <= codes)
        self.assertEqual(result.reconciliation.excluded_parseable_amount, Decimal("-2.0000000000"))

    def test_conflicting_stable_ids_and_currency_are_blocking(self):
        data = (
            "bill,sku,local,units,price,key,cur\n"
            "a,p,2026-01-02,1,2,e-01,USD\n"
            "a,p,2026-01-02,1,2,e-01,USD\n"
            "b,p,2026-01-02,1,2,e-02,USD\n"
            "b,p,2026-01-02,2,2,e-02,USD\n"
            "c,p,2026-01-02,1,3,e-03,CAD\n"
            "d,p,2026-01-02,1,4,e-04,\n"
        ).encode()
        result = csv_upload(data, SheetMapping("", {**FIELDS, "external_line_id": "key", "currency": "cur"}))
        self.assertEqual([r.bucket for r in result.rows], ["sale", "sale", *["excluded"] * 4])
        self.assertEqual(result.blocking_rule_codes, ("conflicting_external_line_id", "currency_mismatch", "invalid_currency"))
        self.assertIn("duplicate_content", result.rows[1].rule_codes)
        self.assertEqual(result.reconciliation.accepted_sales_amount, Decimal("4.0000000000"))
        self.assertEqual(result.reconciliation.excluded_parseable_amount, Decimal("13.0000000000"))

    def test_mapping_must_name_real_columns_and_select_sheets_once(self):
        data = (",".join(HEADER) + "\n" + ",".join(SALE)).encode()
        for mapping, error in [
            (SheetMapping("", {"invoice_id": "bill"}), "invalid_field_map"),
            (SheetMapping("", {**FIELDS, "quantity": "unknown"}), "unknown_mapped_column"),
            (SheetMapping("", FIELDS, ParseOptions(thousands_separator=".")), "invalid_parse_options"),
            (SheetMapping("", FIELDS, semantic_rules=SemanticRules(("",))), "invalid_semantic_rules"),
        ]:
            with self.subTest(error=error), self.assertRaisesRegex(SourceError, f"^{error}$"):
                csv_upload(data, mapping)
        data = zip_parts(book_parts({"Market": [row(1, *HEADER), row(2, *SALE)]}))
        selected = SheetMapping("Market", FIELDS)
        for mappings, error in [([selected, selected], "invalid_sheet_selection"),
                                ([replace(selected, sheet_name="missing")], "unknown_worksheet")]:
            with self.subTest(error=error), self.assertRaisesRegex(SourceError, f"^{error}$"):
                xlsx_upload(data, mappings)


class UnsafeSourceTests(unittest.TestCase):
    def setUp(self):
        self.parts = book_parts({"Market": [row(1, *HEADER), row(2, *SALE)]})
        self.xlsx = zip_parts(self.parts)
        self.csv = (",".join(HEADER) + "\n" + ",".join(SALE) + "\n").encode()

    def test_malformed_macro_and_external_workbooks(self):
        rels = "xl/_rels/workbook.xml.rels"
        external = self.parts[rels].replace(
            "</Relationships>",
            '<Relationship Id="other" Type="urn:worksheet-link" TargetMode="External" '
            'Target="https://example.invalid/other.xlsx"/></Relationships>',
        )
        tests = [
            (b"not a zip", "malformed_xlsx"),
            (self.xlsx[:-8], "malformed_xlsx"),
            (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "encrypted_or_legacy_workbook"),
            (zip_parts({**self.parts, "xl/vbaProject.bin": b"inert"}), "macro_workbook"),
            (zip_parts({**self.parts, rels: external}), "external_workbook_link"),
            (zip_parts({**self.parts, "xl/workbook.xml": "<workbook"}), "malformed_xlsx_xml"),
            (zip_parts({**self.parts, "xl/workbook.xml": '<?xml version="1.0" encoding="x-invalid"?>'
                                                        + self.parts["xl/workbook.xml"]}),
             "malformed_xlsx_xml"),
            (zip_parts({**self.parts, "xl/workbook.xml": ('<!DOCTYPE workbook>' +
                                                        self.parts["xl/workbook.xml"]).encode("utf-16")}),
             "unsafe_xlsx_xml"),
            (zip_parts({**self.parts, "XL/WORKBOOK.XML": b"ambiguous"}), "duplicate_archive_entry"),
        ]
        for data, error in tests:
            with self.subTest(error=error), self.assertRaisesRegex(SourceError, f"^{error}$"):
                xlsx_upload(data)

    def test_formula_cells_rejected_in_mapped_fields_and_headers(self):
        formula = ('><f>1+1</f><v>2</v>',)
        for rows, error in [
            ([row(1, *HEADER), row(2, *SALE[:-1], formula)], "formula_in_mapped_field"),
            ([row(1, *HEADER[:-1], formula), row(2, *SALE)], "formula_in_header"),
        ]:
            with self.subTest(error=error), self.assertRaisesRegex(SourceError, f"^{error}$"):
                xlsx_upload(zip_parts(book_parts({"Market": rows})))
        with self.assertRaisesRegex(SourceError, "^formula_in_mapped_field$"):
            csv_upload(self.csv.replace(b"10.123456", b" =1+1"))

    def test_explicit_size_row_cell_and_entry_limits(self):
        for limits, error in [
            (SourceLimits(max_bytes=len(self.xlsx) - 1), "upload_too_large"),
            (SourceLimits(max_entry_bytes=100), "archive_entry_too_large"),
            (SourceLimits(max_expanded_bytes=100), "archive_expanded_too_large"),
            (SourceLimits(max_entries=1), "too_many_archive_entries"),
            (SourceLimits(max_rows=0), "too_many_rows"),
        ]:
            with self.subTest(error=error), self.assertRaisesRegex(SourceError, f"^{error}$"):
                xlsx_upload(self.xlsx, limits=limits)
        sheets = {"North": [row(1, *HEADER), row(2, *SALE)], "South": [row(1, *HEADER), row(2, *SALE)]}
        with self.assertRaisesRegex(SourceError, "^too_many_rows$"):
            xlsx_upload(zip_parts(book_parts(sheets)), [SheetMapping(name, FIELDS) for name in sheets],
                        limits=SourceLimits(max_rows=1))
        with self.assertRaisesRegex(SourceError, "^cell_too_large$"):
            xlsx_upload(zip_parts(book_parts({"Market": [row(1, *HEADER), row(2, *SALE[:-1], "1" * (MAX_CELL + 1))]})))
        with self.assertRaisesRegex(SourceError, "^cell_too_large$"):
            csv_upload(self.csv.replace(b"10.123456", b"1" * (MAX_CELL + 1)))

    def test_unsafe_display_member_and_relationship_paths(self):
        for name in ("../market.csv", r"C:\market.csv", "/market.csv", "private/market.csv", "NUL.csv"):
            with self.subTest(name=name), self.assertRaisesRegex(SourceError, "^unsafe_upload_name$"):
                csv_upload(self.csv, original_name=name)
        for entry in ("../outside.xml", "/root.xml", "C:/root.xml", "xl/../outside.xml"):
            with self.subTest(entry=entry), self.assertRaisesRegex(SourceError, "^unsafe_archive_path$"):
                xlsx_upload(zip_parts({**self.parts, entry: b"inert"}))
        for target in ("../../outside.xml", "worksheets/%2e%2e/file.xml"):
            rels = "xl/_rels/workbook.xml.rels"
            parts = {**self.parts, rels: self.parts[rels].replace("worksheets/sheet1.xml", target)}
            with self.subTest(target=target), self.assertRaisesRegex(SourceError, "^unsafe_archive_path$"):
                xlsx_upload(zip_parts(parts))
