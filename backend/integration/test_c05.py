"""Check the C05 SQL through the authenticated API on native PostgreSQL."""

import csv
from decimal import Decimal
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from uuid import uuid4

from backend.app.parquet_artifact import PARQUET
from backend.integration import test_c04 as publication
from backend.integration.test_c01 import TENANTS

def retail_fixture():
    rows = json.loads(Path(__file__).with_name("c05_retail.json").read_text(encoding="utf-8"))
    output = StringIO(newline="")
    csv.writer(output, lineterminator="\n").writerows(rows)
    # The previously verified fixture ends with CRLF after its LF-separated records.
    return (output.getvalue().removesuffix("\n") + "\r\n").encode("utf-8")


CSV = retail_fixture()
COVERAGE = {
    "complete_from": "2026-01-01", "complete_to": "2026-03-31",
    "missing_day_policy": "observed_zero", "unknown_dates": ["2026-03-11"],
    "assertion": "Synthetic complete days except March 11.",
}
FEB_P_US = {"date_from": "2026-02-01", "date_to": "2026-02-28", "product_id": "P", "country": "US"}
MONTHS = {"cohort_from": "2026-01-01", "cohort_to": "2026-03-31", "max_months": 3}


def metrics(result):
    return {m["name"]: Decimal(m["value"]) if m["value"] is not None else None for m in result["metrics"]}


class NativeAnalytics(publication.PublicationFixture):
    def retail_snapshot(self, coverage=COVERAGE):
        headers = ("Ticket", "Item", "Date", "Units", "Price", "Buyer", None, "Country")
        self.assertEqual(sha256(CSV).hexdigest(), "acef4a11222f9c1cbe9eeef9414822ce095ea655be6ba1ce41a0ee57a0e31861")
        version = self.build(self.profile_and_map(CSV, headers=headers), coverage)
        return version, self.version_path(version)

    def test_kpis_cohorts_reconciliation_and_source_lineage(self):
        version, path = self.retail_snapshot()
        self.acknowledge_all(version)
        self.accepted(self.publish(version, 0), 201)

        totals = self.accepted(self.owner.get(path + "/analytics"), 200)
        self.assertEqual(metrics(totals), {
            "positive_sales": 93, "signed_returns": -10, "net_sales": 83, "sold_units": 11,
            "paid_orders": 6, "average_paid_order_value": Decimal("15.5"),
            "repeat_customer_share": Decimal("0.6666666667"), "top_product_share": Decimal("0.6881720430"),
            "top_country_share": Decimal("0.6666666667"),
        })
        self.assertEqual((totals["paid_lines"], totals["anonymous_paid_lines"], totals["missing_identity_share"]),
                         (8, 1, "0.1250000000"))
        self.assertEqual([m["denominator"] for m in totals["metrics"] if m["denominator"] is not None],
                         ["6", "3", "93.0000000000", "93.0000000000"])
        self.assertTrue(all(m["definition"] for m in totals["metrics"]))
        self.assertEqual(totals["reconciliation"], {
            "source_rows": 12, "sale_rows": 9, "return_rows": 1, "excluded_rows": 1, "unparseable_rows": 1,
            "raw_amount": "87.0000000000", "sales": "93.0000000000", "returns": "-10.0000000000",
            "excluded_amount": "4.0000000000", "reconciliation_difference": "0.0000000000",
        })
        self.assertEqual((totals["version_id"], totals["currency"], totals["metric_version"]), (version, "USD", "retail-v1"))
        self.assertTrue(totals["computed_at"])
        self.assertIn("Timezone unknown", totals["warnings"][0])

        for group, expected in {
            "day": {"2026-01-05": 28, "2026-01-12": 12, "2026-02-10": 20, "2026-02-11": 14,
                    "2026-02-12": 9, "2026-02-13": -10, "2026-02-14": 0, "2026-03-10": 10},
            "product": {"P": 54, "Q": 29}, "country": {"CA": 22, "US": 52, None: 9},
        }.items():
            grouped = self.accepted(self.owner.get(path + "/analytics", params={"group_by": group}), 200)
            self.assertEqual({b["key"]: metrics(b)["net_sales"] for b in grouped["buckets"]}, expected)
            self.assertEqual(metrics(grouped), metrics(totals))

        filtered = self.accepted(self.owner.get(path + "/analytics", params={**FEB_P_US, "group_by": "day", "bucket_limit": 1}), 200)
        self.assertEqual(filtered["filters"], FEB_P_US)
        self.assertEqual((filtered["buckets_truncated"], len(filtered["buckets"]), metrics(filtered)["net_sales"]),
                         (True, 1, 10))
        self.assertEqual((filtered["reconciliation"]["source_rows"], filtered["reconciliation"]["raw_amount"]),
                         (3, "14.0000000000"))

        whole = self.accepted(self.owner.get(path + "/cohorts", params=MONTHS), 200)
        feb = self.accepted(self.owner.get(path + "/cohorts", params={**MONTHS, **FEB_P_US}), 200)
        self.assertEqual((feb["version_id"], feb["filters"]), (version, FEB_P_US))
        cells = {(c["cohort_month"], c["month_index"]): c for c in whole["rows"]}
        filtered_cells = {(c["cohort_month"], c["month_index"]): c for c in feb["rows"]}
        self.assertEqual({k: v["cohort_size"] for k, v in cells.items()},
                         {k: v["cohort_size"] for k, v in filtered_cells.items()})
        self.assertEqual(cells["2026-01", 1], {
            "cohort_month": "2026-01", "month_index": 1, "cohort_size": 2, "active_customers": 1,
            "observed_days": 28, "window_days": 28, "retention": "0.5000000000",
        })
        self.assertEqual((filtered_cells["2026-01", 1]["retention"], filtered_cells["2026-02", 0]["retention"]),
                         ("0.5000000000", "0.0000000000"))
        self.assertEqual((cells["2026-02", 0]["cohort_size"], cells["2026-02", 0]["retention"]), (1, "1.0000000000"))
        march = cells["2026-01", 2]
        self.assertEqual((march["active_customers"], march["observed_days"], march["window_days"], march["retention"]),
                         (1, 30, 31, None))
        self.assertEqual((filtered_cells["2026-01", 0]["window_days"], filtered_cells["2026-01", 0]["retention"]),
                         (0, None))

        row_params = {**FEB_P_US, "bucket": "accepted", "limit": 1}
        first = self.accepted(self.owner.get(path + "/rows", params=row_params), 200)
        cursor = first["next_cursor"]
        second = self.accepted(self.owner.get(path + "/rows", params={**row_params, "cursor": cursor}), 200)
        self.assertIsNone(second["next_cursor"])
        self.assertEqual((second["version_id"], second["filters"]), (version, FEB_P_US))
        rows = first["items"] + second["items"]
        self.assertEqual([(r["source_row_number"], r["invoice_id"], r["signed_amount"]) for r in rows],
                         [(6, "T3", "20.0000000000"), (9, "R1", "-10.0000000000")])
        self.assertEqual(sum(Decimal(row["signed_amount"]) for row in rows), metrics(filtered)["net_sales"])
        upload = self.accepted(self.owner.get(f"{self.prefix}/uploads/{rows[0]['upload_id']}"), 200)
        self.assertEqual(upload["original_name"], "test.csv")
        self.assertTrue(all(r["upload_id"] == upload["id"] and r["sheet_name"] == "" for r in rows))
        self.denied(self.owner.get(path + "/rows", params={**row_params, "cursor": cursor, "product_id": "Q"}),
                     422, "INVALID_ROW_CURSOR")
        excluded = self.accepted(self.owner.get(path + "/rows", params={**FEB_P_US, "bucket": "excluded"}), 200)
        self.assertEqual([(r["source_row_number"], r["signed_amount"]) for r in excluded["items"]],
                         [(11, "4.0000000000")])
        january = self.accepted(self.owner.get(path + "/rows", params={"date_to": "2026-01-31", "paid_only": True}), 200)
        self.assertEqual([r["source_row_number"] for r in january["items"] if r["invoice_id"] == "T1"], [2, 3, 4])
        empty = self.accepted(self.owner.get(path + "/analytics", params={"product_id": "absent"}), 200)
        self.assertEqual((empty["qualifying_rows"], metrics(empty)["net_sales"], metrics(empty)["repeat_customer_share"]),
                         (0, 0, None))

    def test_coverage_counts_source_dates_independently_of_sales_and_filters(self):
        version, path = self.retail_snapshot({**COVERAGE, "missing_day_policy": "unknown"})
        self.acknowledge_all(version)
        self.accepted(self.publish(version, 0), 201)

        params = {**MONTHS, "date_from": "2026-02-14", "date_to": "2026-02-16", "product_id": "P"}
        cells = self.accepted(self.owner.get(path + "/cohorts", params=params), 200)["rows"]
        january = next(cell for cell in cells if cell["cohort_month"] == "2026-01" and cell["month_index"] == 1)
        self.assertEqual((january["cohort_size"], january["active_customers"], january["observed_days"],
                          january["window_days"], january["retention"]), (2, 0, 3, 3, "0.0000000000"))

        params["date_to"] = "2026-02-17"
        cells = self.accepted(self.owner.get(path + "/cohorts", params=params), 200)["rows"]
        january = next(cell for cell in cells if cell["cohort_month"] == "2026-01" and cell["month_index"] == 1)
        self.assertEqual((january["observed_days"], january["window_days"], january["retention"]), (3, 4, None))

    def test_ready_only_authorization_and_immutable_replacement(self):
        version, path = self.retail_snapshot()
        other, other_user, _ = self.account()
        foreign_tenant = self.tenant(other)
        reads = [("/analytics", {}), ("/cohorts", MONTHS), ("/rows", {})]
        for endpoint, params in reads:
            self.assertEqual(self.owner.get(path + endpoint, params=params).status_code, 404)
        self.acknowledge_all(version)
        self.accepted(self.publish(version, 0), 201)
        before = self.accepted(self.owner.get(path + "/analytics"), 200)
        for endpoint, params in reads:
            self.assertEqual(other.get(path + endpoint, params=params).status_code, 404)
            self.assertEqual(other.get(f"{TENANTS}/{foreign_tenant}/versions/{version}{endpoint}", params=params).status_code, 404)
            self.assertEqual(other.get(f"{TENANTS}/{foreign_tenant}/versions/{uuid4()}{endpoint}", params=params).status_code, 404)
        self.add_member(self.owner, self.tenant_id, other_user, "viewer")
        for endpoint, params in reads:
            self.accepted(other.get(path + endpoint, params=params), 200)
        replacement = self.build(self.profile_and_map())
        self.acknowledge_all(replacement)
        self.accepted(self.publish(replacement, 1), 201)
        after = self.accepted(other.get(path + "/analytics"), 200)
        self.assertEqual(({k: v for k, v in after.items() if k != "computed_at"},
                          metrics(self.accepted(other.get(self.version_path(replacement) + "/analytics"), 200))["net_sales"]),
                         ({k: v for k, v in before.items() if k != "computed_at"}, Decimal("6.300003")))
        (self.artifact(version) / PARQUET).unlink()
        for endpoint, params in reads:
            self.denied(other.get(path + endpoint, params=params), 503, "ARTIFACT_UNAVAILABLE")
