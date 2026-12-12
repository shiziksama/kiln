import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools' / 'ocr_review'))
import check_labels


class LabelComparisonTests(unittest.TestCase):
    def test_combined_comparison_reports_fixes_regressions_and_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cv2.imwrite(str(root / 'frame.png'), np.zeros((10, 10, 3), np.uint8))
            database, output = root / 'reviews.db', root / 'results.json'
            with sqlite3.connect(database) as db:
                db.execute('CREATE TABLE reviews (id TEXT, decision TEXT, value INTEGER)')
                db.executemany('INSERT INTO reviews VALUES (?, ?, ?)',
                               [('fix', 'correct', 123), ('regress', 'accept', 456), ('fallback', 'accept', 789)])
            items = [{'id': name, 'kind': 'frame', 'image': 'frame.png', 'digits_roi': (0, 0, 10, 10)}
                     for name in ('fix', 'regress', 'fallback')]
            argv = ['check_labels.py', '--archive', str(root), '--database', str(database), '--output', str(output)]
            with patch.object(sys, 'argv', argv), patch.object(check_labels, 'load_items', return_value=(items, [])), \
                    patch.object(check_labels.shutil, 'which', return_value='/usr/bin/ssocr'), \
                    patch.object(check_labels, 'read_digits_temperature', side_effect=[124, 456, 789]), \
                    patch.object(check_labels, 'read_segments', side_effect=[123, 457, None]):
                self.assertEqual(check_labels.main(), 1)
            report = json.loads(output.read_text())
            self.assertEqual(report['segments']['comparison'], {'compared': 2, 'disagree': 2, 'fixed': 1, 'regressed': 1})
            self.assertEqual(report['segments']['combined_counts'], {'correct': 2, 'incorrect': 1})
            self.assertEqual([r['combined'] for r in report['results']], [123, 457, 789])


if __name__ == '__main__':
    unittest.main()
