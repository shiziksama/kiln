from pathlib import Path
import unittest
from unittest.mock import patch, Mock

import cv2
import numpy as np

from kiln.vision import _read_with_tesseract, find_display_roi, read_digits_temperature, read_kiln_temperature, read_segment_digits

FIXTURES = Path(__file__).parent / 'fixtures'


class DisplayOCRTests(unittest.TestCase):
    def test_reviewed_archived_displays(self):
        for name, value in (('156-reviewed', 156), ('157-reviewed', 157), ('163-edge', 163), ('170-misread', 170), ('170-second', 170), ('170-third', 170), ('170-fourth', 170), ('170-fifth', 170), ('171-reviewed', 171), ('171-second', 171), ('171-third', 171), ('174-reviewed', 174), ('176-reviewed', 176), ('176-second', 176), ('190-reviewed', 190), ('200-reviewed', 200), ('201-reviewed', 201), ('206-reviewed', 206), ('211-reviewed', 211)):
            with self.subTest(name=name), patch.dict('os.environ', {'KILN_OCR_CHANNEL': 'green'}):
                display = cv2.imread(str(FIXTURES / f'display-{name}.png'))
                self.assertEqual(read_digits_temperature(display[2:-2, 2:-2]), value)

    def test_archived_158_with_extra_edge(self):
        display = cv2.imread(str(FIXTURES / 'display-158-edge.png'))
        with patch.dict('os.environ', {'KILN_OCR_CHANNEL': 'green'}):
            self.assertEqual(read_digits_temperature(display[2:-2, 2:-2]), 158)

    def test_dim_display_uses_fixed_threshold(self):
        display = cv2.imread(str(FIXTURES / 'display-156-dim.png'))
        with patch.dict('os.environ', {'KILN_OCR_CHANNEL': 'green'}):
            self.assertEqual(read_digits_temperature(display[2:-2, 2:-2]), 156)

    def test_archived_display_crops(self):
        for value in (156, 174, 215, 279):
            with self.subTest(value=value), patch.dict('os.environ', {'KILN_OCR_CHANNEL': 'green'}):
                display = cv2.imread(str(FIXTURES / f'display-{value:03}.png'))
                self.assertEqual(read_digits_temperature(display[2:-2, 2:-2]), value)

    def test_real_displays_at_different_positions(self):
        for value in (156, 174, 215, 279):
            display = cv2.imread(str(FIXTURES / f'display-{value:03}.png'))
            for x, y in ((490, 210), (700, 400)):
                frame = np.zeros((720, 1280, 3), np.uint8)
                h, w = display.shape[:2]
                frame[y:y+h, x:x+w] = display
                cv2.rectangle(frame, (1000, 500), (1200, 600), (0, 0, 255), -1)
                with self.subTest(value=value, position=(x, y)):
                    self.assertEqual(read_kiln_temperature(frame), value)

    def test_no_display_has_no_temperature(self):
        self.assertIsNone(read_kiln_temperature(np.zeros((720, 1280, 3), np.uint8)))

    def test_dark_full_frame_locates_and_reads_051(self):
        frame = cv2.imread(str(FIXTURES / 'full-frame-051-dark.png'))
        with patch.dict('os.environ', {'KILN_AUTO_DISPLAY': '1', 'KILN_OCR_DIGITS': '3', 'KILN_OCR_CHANNEL': 'green'}):
            roi = find_display_roi(frame)
            self.assertIsNotNone(roi)
            x, y, w, h = roi
            self.assertLessEqual(x, 602)
            self.assertLessEqual(y, 262)
            self.assertGreaterEqual(x + w, 675)
            self.assertGreaterEqual(y + h, 294)
            self.assertLess(y + h, 315)  # Status LEDs below the digits stay outside.
            self.assertEqual(read_kiln_temperature(frame), 51)

            shifted = np.zeros_like(frame)
            shifted[400:440, 800:890] = frame[258:298, 595:685]
            self.assertEqual(read_kiln_temperature(shifted), 51)

    def test_dark_status_leds_and_incomplete_row_are_not_a_display(self):
        frame = cv2.imread(str(FIXTURES / 'full-frame-051-dark.png'))
        with patch.dict('os.environ', {'KILN_AUTO_DISPLAY': '1', 'KILN_OCR_DIGITS': '3'}):
            # Keep the status LEDs and two visible digits, then LEDs alone.
            frame[250:300, 655:685] = 0
            self.assertIsNone(find_display_roi(frame))
            frame[250:300, 595:685] = 0
            self.assertIsNone(read_kiln_temperature(frame))

    def test_truncated_and_disagreeing_results_are_rejected(self):
        image = cv2.imread(str(FIXTURES / 'display-156.png'))
        for outputs in (['02'] * 15, ['025', '028', '029']):
            with patch('kiln.vision._run_tesseract', side_effect=outputs):
                self.assertEqual(_read_with_tesseract(image), '')

    def test_known_incorrect_reading_412(self):
        display = cv2.imread(str(FIXTURES / 'display-412.png'))
        self.assertEqual(read_digits_temperature(display[2:-2, 2:-2]), 412)

    def test_reviewed_high_temperature_displays(self):
        for value in (340, 346):
            with self.subTest(value=value), patch.dict('os.environ', {'KILN_OCR_CHANNEL': 'green'}):
                display = cv2.imread(str(FIXTURES / f'display-{value}-reviewed.png'))
                self.assertEqual(read_digits_temperature(display[2:-2, 2:-2]), value)

    def test_alternative_requires_agreement_between_channels(self):
        image = np.zeros((5, 5, 3), np.uint8)
        for green, expected in (('412', 412), ('912', 912), ('', 912)):
            with self.subTest(green=green), patch.dict('os.environ', {'KILN_OCR_CHANNEL': 'green', 'KILN_SSOCR_ENABLED': '0'}), \
                    patch('kiln.vision._read_with_tesseract', side_effect=['912', '412', green]):
                self.assertEqual(read_digits_temperature(image), expected)

    def test_segment_result_and_fallback_to_tesseract(self):
        image = np.zeros((5, 5, 3), np.uint8)
        with patch.dict('os.environ', {'KILN_SSOCR_ENABLED': '1', 'KILN_OCR_CHANNEL': 'blue'}), \
                patch('kiln.vision._find_ssocr', return_value='/ssocr'), \
                patch('kiln.vision.read_segment_digits', side_effect=['025', '']), \
                patch('kiln.vision._read_with_tesseract', return_value='026') as tesseract:
            self.assertEqual(read_digits_temperature(image), 25)
            tesseract.assert_not_called()
            self.assertEqual(read_digits_temperature(image), 26)
            tesseract.assert_called_once()

    def test_segment_thresholds_must_not_conflict(self):
        image = np.zeros((5, 5, 3), np.uint8)
        for second, expected in (('123', '123'), ('124', ''), ('', '123')):
            outputs = [Mock(returncode=0, stdout='123', stderr=''),
                       Mock(returncode=0 if second else 1, stdout=second, stderr='')]
            with self.subTest(second=second), patch('kiln.vision.subprocess.run', side_effect=outputs):
                self.assertEqual(read_segment_digits(image, '/ssocr'), expected)

    def test_missing_or_broken_ssocr_falls_back(self):
        image = np.zeros((5, 5, 3), np.uint8)
        with patch.dict('os.environ', {'KILN_SSOCR_ENABLED': '1', 'KILN_OCR_CHANNEL': 'blue'}), \
                patch('kiln.vision._find_ssocr', return_value=None), \
                patch('kiln.vision._read_with_tesseract', return_value='026'):
            self.assertEqual(read_digits_temperature(image), 26)
        with patch('kiln.vision.subprocess.run', side_effect=OSError('unavailable')), \
                self.assertLogs('kiln.vision', level='WARNING'):
            self.assertEqual(read_segment_digits(image, '/ssocr'), '')

    def test_all_digit_shapes_and_mixed_numbers(self):
        # Synthetic OCR fixtures exercise every numeral; this is not a decoder.
        patterns = ['abcdef', 'bc', 'abged', 'abgcd', 'fgbc', 'afgcd', 'afgecd', 'abc', 'abcdefg', 'abfgcd']
        strokes = {
            'a': ((8, 5), (30, 5)), 'b': ((32, 8), (32, 28)),
            'c': ((32, 34), (32, 54)), 'd': ((8, 57), (30, 57)),
            'e': ((5, 34), (5, 54)), 'f': ((5, 8), (5, 28)),
            'g': ((8, 31), (30, 31)),
        }
        for text in [str(d) * 3 for d in range(10)] + ['012', '345', '678', '901', '025', '026', '123', '456', '789']:
            mask = np.full((63, 126), 255, np.uint8)
            for i, digit in enumerate(text):
                for stroke in patterns[int(digit)]:
                    a, b = strokes[stroke]
                    cv2.line(mask, (a[0] + 42*i, a[1]), (b[0] + 42*i, b[1]), 0, 5)
            mask = cv2.resize(mask, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
            mask = cv2.copyMakeBorder(mask, 24, 24, 24, 24, cv2.BORDER_CONSTANT, value=255)
            with self.subTest(text=text):
                with patch('kiln.vision._prepare_for_ocr', return_value=mask):
                    self.assertEqual(_read_with_tesseract(np.zeros((1, 1, 3), np.uint8)), text)


if __name__ == '__main__':
    unittest.main()
