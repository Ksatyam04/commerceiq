import unittest

from backend.app.csv_source import SourceError, read_csv


class CsvSourceTests(unittest.TestCase):
    def test_fresh_columns_and_physical_lineage(self):
        header, rows = read_csv(b'order,sku,note\r\nA,001,"two\r\nlines"\r\nB,002,ok\r\n')
        self.assertEqual(header, ("order", "sku", "note"))
        self.assertEqual([row.source_row_number for row in rows], [2, 4])
        self.assertEqual(rows[0].values[1], "001")

    def test_rejects_malformed_and_bounded_input(self):
        for data, options in [(b'a,b\n"bad', {}), (b'a,b\n1\n', {}),
                              (b'a\n1\n2\n', {"max_rows": 1}),
                              (b'a\n1\n', {"max_bytes": 2}),
                              (b'a,a\n1,2\n', {}), (b'a\n\xff', {})]:
            with self.subTest(data=data), self.assertRaises(SourceError):
                read_csv(data, **options)


if __name__ == "__main__":
    unittest.main()
