#!/usr/bin/env python3
"""Compare the current OCR with reviewed archive images."""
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
from kiln.vision import crop_digits, extract_display, read_digits_temperature, read_kiln_temperature
from check_segments import read_segments
from server import load_items


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', type=Path, default=ROOT / 'data/ocr-archive')
    parser.add_argument('--database', type=Path, default=ROOT / 'data/ocr-review/reviews.sqlite3')
    parser.add_argument('--output', type=Path, default=ROOT / 'data/ocr-review/check-results.json')
    parser.add_argument('--ssocr', default='ssocr', help='ssocr executable (optional)')
    parser.add_argument('--no-segments', action='store_true', help='skip seven-segment comparison')
    args = parser.parse_args()
    segment_executable = None if args.no_segments else shutil.which(args.ssocr)
    segment_status = 'disabled' if args.no_segments else 'available' if segment_executable else 'unavailable'
    items, errors = load_items(args.archive)
    if not args.database.exists():
        parser.error('Review database does not exist; start the review page first')
    with sqlite3.connect(args.database) as db:
        reviews = {row[0]: (row[1], row[2]) for row in db.execute('SELECT id, decision, value FROM reviews')}
    results, counts, segment_counts, combined_counts, comparisons = [], Counter(), Counter(), Counter(), Counter()
    for item in items:
        review = reviews.get(item['id'])
        if not review:
            counts['unreviewed'] += 1
            continue
        if review[0] == 'unreadable':
            counts['unreadable'] += 1
            continue
        image = cv2.imread(str(args.archive / item['image'])) if item['image'] else None
        digits = None
        if image is None:
            actual, outcome = None, 'image_missing'
        else:
            if item['kind'] == 'frame':
                roi = item.get('digits_roi')
                digits = crop_digits(image, tuple(roi)) if roi else None
                actual = read_digits_temperature(digits, use_segments=False) if roi else None
                outcome = 'missing_geometry' if not roi else None
            elif item['kind'] == 'snapshot':
                actual, outcome = read_kiln_temperature(image, use_segments=False), None
                if segment_executable:
                    _, digits = extract_display(image)
            else:
                actual, outcome = None, 'unknown_geometry'
            outcome = outcome or ('correct' if actual == review[1] else 'not_recognized' if actual is None else 'incorrect')
        counts[outcome] += 1
        result = {'id': item['id'], 'expected': review[1], 'actual': actual, 'outcome': outcome}
        if segment_executable and digits is not None and digits.size:
            segment = read_segments(digits, segment_executable)
            combined = segment if segment is not None else actual
            segment_outcome = 'not_recognized' if segment is None else 'correct' if segment == review[1] else 'incorrect'
            combined_outcome = 'not_recognized' if combined is None else 'correct' if combined == review[1] else 'incorrect'
            segment_counts[segment_outcome] += 1
            combined_counts[combined_outcome] += 1
            if segment is not None:
                comparisons['compared'] += 1
                comparisons['disagree'] += actual != segment
                comparisons['fixed'] += actual != review[1] and combined == review[1]
                comparisons['regressed'] += actual == review[1] and combined != review[1]
            result.update({'segments': segment, 'segments_outcome': segment_outcome,
                           'combined': combined, 'combined_outcome': combined_outcome})
        elif segment_executable:
            segment_counts['skipped'] += 1
        results.append(result)
    segments = {'status': segment_status, 'counts': dict(segment_counts),
                'combined_counts': dict(combined_counts), 'comparison': dict(comparisons)}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps({'counts': dict(counts), 'segments': segments, 'errors': errors, 'results': results}, indent=2, ensure_ascii=False) + '\n')
    print(json.dumps({'total': len(items), 'counts': dict(counts), 'segments': segments, 'archive_errors': len(errors), 'report': str(args.output)}, ensure_ascii=False))
    if errors or any(counts[k] for k in ('incorrect', 'not_recognized', 'image_missing', 'missing_geometry', 'unknown_geometry')):
        return 1
    return 2 if counts['unreviewed'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
