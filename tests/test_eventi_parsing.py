import tempfile
import unittest
from pathlib import Path

from verifica_eventi_lib.arpa_import import parse_arpa_file
from verifica_eventi_lib.eventi import read_and_process_file, read_file_his


class MeasurementParsingTests(unittest.TestCase):
    def test_reads_translatehis_csv_without_modification(self):
        content = (
            '"Station","Date","Time","Second","Half Second","LAeq","LAf"\n'
            '1511,14/04/2026,00:00:00,0,0,42.8,43.4\n'
            '1511,14/04/2026,00:00:01,1,0,43.9,42.1\n'
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'station.his.CSV'
            path.write_text(content, encoding='latin1')

            result = read_file_his(path)

        self.assertEqual(
            result.to_dict('records'),
            [
                {'Time': '14/04/2026 00:00:00', 'LAeq': 42.8},
                {'Time': '14/04/2026 00:00:01', 'LAeq': 43.9},
            ],
        )

    def test_reads_arpa_data_after_variable_metadata(self):
        for header_lines in (7, 8):
            with self.subTest(header_lines=header_lines), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / 'arpa.txt'
                metadata = ['metadata\tfield'] * header_lines
                samples = [
                    '14/04/2026 12:11:06;56,2',
                    '14/04/2026 12:11:07;57',
                ]
                path.write_text('\n'.join(metadata + samples), encoding='latin1')

                result = read_and_process_file(path)

                self.assertEqual(
                    result.to_dict('records'),
                    [
                        {'Time': '14/04/2026 12:11:06', 'LAeq': 56.2},
                        {'Time': '14/04/2026 12:11:07', 'LAeq': 57.0},
                    ],
                )

    def test_reads_user_mapped_arpa_format(self):
        content = (
            "metadata\n"
            "Date,Clock,Level\n"
            "04.14.2026,12:11:06,56.2\n"
            "04.14.2026,12:11:07,57.0\n"
        )
        profile = {
            "delimiter": ",",
            "skiprows": 1,
            "has_header": True,
            "timestamp_column": None,
            "date_column": 0,
            "time_column": 1,
            "value_column": 2,
            "decimal": ".",
            "timestamp_format": "%m.%d.%Y %H:%M:%S",
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "custom.csv"
            path.write_text(content, encoding="latin1")

            result = parse_arpa_file(path, profile)

        self.assertEqual(
            result.to_dict("records"),
            [
                {"Time": "14/04/2026 12:11:06", "LAeq": 56.2},
                {"Time": "14/04/2026 12:11:07", "LAeq": 57.0},
            ],
        )


if __name__ == '__main__':
    unittest.main()
