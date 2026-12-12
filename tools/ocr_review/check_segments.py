#!/usr/bin/env python3
"""Evaluate ssocr on reviewed display crops without changing review data."""
import argparse
from collections import Counter
import json
from pathlib import Path
import shutil
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import cv2
from kiln.vision import crop_digits, read_digits_temperature, read_segment_digits
from server import load_items


def read_segments(digits, executable):
    """Return a complete three-digit reading, or None if ssocr cannot read it."""
    raw = read_segment_digits(digits, executable, strict=True)
    return int(raw) if raw else None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', type=Path, default=ROOT / 'data/ocr-archive')
    parser.add_argument('--database', type=Path, default=ROOT / 'data/ocr-review/reviews.sqlite3')
    parser.add_argument('--ssocr', default='ssocr', help='ssocr executable')
    parser.add_argument('--compare-tesseract', action='store_true', help='compare both readers where ssocr recognizes a value')
    parser.add_argument('--output', type=Path, default=ROOT / 'data/ocr-review/segments-results.json')
    args = parser.parse_args()
    if not args.archive.is_dir() or not args.database.is_file():
        parser.error('Archive directory and review database must exist')
    if shutil.which(args.ssocr) is None:
        parser.error('ssocr executable not found')
    if args.compare_tesseract and shutil.which('tesseract') is None:
        parser.error('tesseract executable not found')
    items, errors = load_items(args.archive)
    with sqlite3.connect(f'file:{args.database.resolve()}?mode=ro', uri=True) as db:
        reviews = {row[0]: (row[1], row[2]) for row in db.execute('SELECT id, decision, value FROM reviews')}
    counts, comparisons, results = Counter(), Counter(), []
    for item in items:
        review = reviews.get(item['id'])
        if not review or review[0] not in ('accept', 'correct'):
            continue
        image = cv2.imread(str(args.archive / item['image'])) if item['image'] else None
        roi = item.get('digits_roi') if item['kind'] == 'frame' else None
        if image is None or not roi:
            counts['skipped'] += 1
            continue
        digits = crop_digits(image, tuple(roi))
        if not digits.size:
            counts['skipped'] += 1
            continue
        value = read_segments(digits, args.ssocr)
        outcome = 'unrecognized' if value is None else 'correct' if value == review[1] else 'incorrect'
        counts[outcome] += 1
        result = {'id': item['id'], 'expected': review[1], 'actual': value, 'decision': review[0], 'outcome': outcome}
        if args.compare_tesseract and value is not None:
            current = read_digits_temperature(digits, use_segments=False)
            result['tesseract'] = current
            comparisons['compared'] += 1
            comparisons['disagree'] += current != value
            comparisons['fixed'] += current != review[1] and value == review[1]
            comparisons['regressed'] += current == review[1] and value != review[1]
        results.append(result)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps({'counts': dict(counts), 'comparison': dict(comparisons), 'archive_errors': errors, 'results': results}, indent=2, ensure_ascii=False) + '\n')
    print(json.dumps({'counts': dict(counts), 'comparison': dict(comparisons), 'archive_errors': len(errors), 'report': str(args.output)}, ensure_ascii=False))
    return 1 if errors else 0


if __name__ == '__main__':
    raise SystemExit(main())
