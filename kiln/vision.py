import os
import re
import logging
import shutil
import subprocess
import tempfile
from collections import Counter
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np


DEFAULT_DISPLAY_ROI = (510, 225, 110, 65)
DEFAULT_DIGITS_ROI = (23, 17, 66, 32)
TESSDATA_DIR = Path(__file__).resolve().parent.parent / "models" / "tessdata"


def read_kiln_temperature(
    frame: np.ndarray,
    crop_path: Path | None = None,
    display_roi: tuple[int, int, int, int] = DEFAULT_DISPLAY_ROI,
    digits_roi: tuple[int, int, int, int] = DEFAULT_DIGITS_ROI,
    *,
    use_segments: bool = True,
) -> float | None:
    display, digits = extract_display(frame, display_roi, digits_roi)
    if display.size == 0:
        return None
    if crop_path is not None:
        crop_path.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(crop_path), display)

    return read_digits_temperature(digits, use_segments=use_segments)


def read_digits_temperature(digits: np.ndarray, *, use_segments: bool = True) -> float | None:
    if digits.size == 0:
        return None
    expected_digits = int(os.getenv("KILN_OCR_DIGITS", "3"))
    if use_segments and expected_digits == 3 and os.getenv('KILN_SSOCR_ENABLED', '1') == '1':
        executable = _find_ssocr(os.getenv('KILN_SSOCR_PATH', 'ssocr'))
        if executable:
            text = read_segment_digits(digits, executable)
            if text:
                return _parse_number(text)
    text = _read_with_tesseract(digits)
    # Agreement across page segmentation modes can still be a systematic
    # misreading. Allow two differently processed channels to corroborate an
    # alternative, but never replace a result with a single channel's guess.
    if text and os.getenv("KILN_OCR_CHANNEL", "green") == "green":
        blue = _read_with_tesseract(digits, channel="blue", threshold=160, require_consensus=True)
        if blue and _parse_number(blue) != _parse_number(text):
            green = _read_with_tesseract(digits, channel="green", threshold=190, require_consensus=True)
            if green and _parse_number(green) == _parse_number(blue):
                text = blue
    # All three positions must be read, including leading zeroes. A truncated
    # result such as '02' from '025' must never become a temperature of 2.
    if len(text.replace(".", "")) != expected_digits:
        return None
    value = _parse_number(text)
    return value if _is_plausible_temperature(value) else None


@lru_cache(maxsize=8)
def _find_ssocr(name: str) -> str | None:
    executable = shutil.which(name)
    if not executable:
        logging.getLogger(__name__).warning('ssocr not found; using Tesseract only')
    return executable


def read_segment_digits(image: np.ndarray, executable: str, *, strict: bool = False) -> str:
    """Read three digits; reject contradictory threshold variants."""
    def read(threshold):
        processed = _prepare_for_ocr(image, 'green', threshold)
        with tempfile.NamedTemporaryFile(suffix='.png') as src:
            if not cv2.imwrite(src.name, processed):
                raise OSError('Cannot write ssocr input image')
            result = subprocess.run([executable, '-d', '3', '-C', src.name],
                                    capture_output=True, text=True, timeout=3, check=False)
        if result.returncode not in (0, 1, 2):
            raise RuntimeError(f'ssocr failed ({result.returncode}): {result.stderr.strip()}')
        text = result.stdout.strip()
        return text if result.returncode == 0 and re.fullmatch(r'[0-9]{3}', text) else ''

    try:
        fixed = read(190)
        if not fixed:
            return ''
        otsu = read(None)
        return fixed if not otsu or otsu == fixed else ''
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
        if strict:
            raise
        _warn_ssocr_failure(str(error))
        return ''


@lru_cache(maxsize=8)
def _warn_ssocr_failure(message: str) -> None:
    logging.getLogger(__name__).warning('ssocr failed; using Tesseract: %s', message)


def crop_display(
    frame: np.ndarray, display_roi: tuple[int, int, int, int] = DEFAULT_DISPLAY_ROI
) -> np.ndarray:
    x, y, w, h = display_roi
    return frame[y : y + h, x : x + w]


def crop_digits(
    display: np.ndarray, digits_roi: tuple[int, int, int, int] = DEFAULT_DIGITS_ROI
) -> np.ndarray:
    x, y, w, h = digits_roi
    return display[y : y + h, x : x + w]


def find_display_roi(
    frame: np.ndarray, expected_roi=DEFAULT_DISPLAY_ROI,
) -> tuple[int, int, int, int] | None:
    """Locate the red cover, or aligned luminous digits in a dark scene."""
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, (0, 80, 100), (15, 255, 255))
    mask |= cv2.inRange(hsv, (165, 80, 100), (180, 255, 255))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3, 5), np.uint8))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    candidates = []
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        area = cv2.contourArea(contour)
        if w >= 32 and h >= 15 and 1.5 < w / h < 4 and area > 300 and area / (w * h) > 0.4:
            candidates.append((area, (x, y, w, h)))
    if not candidates:
        return _find_luminous_display_roi(frame, expected_roi)
    ex, ey, ew, eh = expected_roi
    center_x, center_y = ex + ew / 2, ey + eh / 2
    # Red objects elsewhere in the workshop can be larger than the display.
    # Prefer the panel nearest its calibrated position instead of the largest.
    return min(candidates, key=lambda item: (
        (item[1][0] + item[1][2] / 2 - center_x) ** 2
        + (item[1][1] + item[1][3] / 2 - center_y) ** 2
    ))[1]


def _find_luminous_display_roi(frame, expected_roi):
    # In darkness the cover disappears, while the digit cores remain bright.
    # Restrict this fallback to dark scenes and a row of complete digit-sized
    # components so nearby status LEDs cannot become a display on their own.
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    if np.mean(gray > 60) > 0.15:
        return None
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, (0, 80, 100), (90, 255, 255))
    mask &= cv2.inRange(frame[:, :, 1], 140, 255)
    _, _, stats, _ = cv2.connectedComponentsWithStats(mask)
    components = [tuple(map(int, s[:4])) for s in stats[1:]
                  if s[3] >= 15 and 0.12 <= s[2] / s[3] <= 1.0
                  and s[4] >= max(20, s[2] * s[3] * 0.15)]
    count = int(os.getenv('KILN_OCR_DIGITS', '3'))
    if count < 2 or len(components) < count:
        return None
    candidates = set()
    for _, y, _, h in components:
        row = sorted((c for c in components
                      if 0.7 * h <= c[3] <= h / 0.7
                      and abs(c[1] + c[3] / 2 - y - h / 2) <= 0.2 * h))
        for i in range(len(row) - count + 1):
            group = row[i:i + count]
            height = max(c[3] for c in group)
            if any(not 0 <= b[0] - a[0] - a[2] <= height
                   for a, b in zip(group, group[1:])):
                continue
            x0, y0 = min(c[0] for c in group), min(c[1] for c in group)
            x1, y1 = max(c[0] + c[2] for c in group), max(c[1] + c[3] for c in group)
            if not 0.5 * count <= (x1 - x0) / (y1 - y0) <= 1.5 * count:
                continue
            pad = max(4, round(height * 0.12))
            left, top = max(0, x0 - pad), max(0, y0 - pad)
            right, bottom = min(frame.shape[1], x1 + pad), min(frame.shape[0], y1 + pad)
            candidates.add((left, top, right - left, bottom - top))
    ex, ey, ew, eh = expected_roi
    return min(candidates, key=lambda r: (
        (r[0] + r[2] / 2 - ex - ew / 2) ** 2
        + (r[1] + r[3] / 2 - ey - eh / 2) ** 2, r
    ), default=None)


def extract_display(frame, display_roi=DEFAULT_DISPLAY_ROI, digits_roi=DEFAULT_DIGITS_ROI):
    if os.getenv("KILN_AUTO_DISPLAY", "1") == "1":
        located = find_display_roi(frame, display_roi)
        if located is None:
            # Never OCR an unrelated patch when the display cannot be located.
            return frame[:0, :0], frame[:0, :0]
        display = crop_display(frame, located)
        return display, display[2:-2, 2:-2]
    display = crop_display(frame, display_roi)
    return display, crop_digits(display, digits_roi)


def _read_with_tesseract(image: np.ndarray, channel: str | None = None, threshold: int | None = None, require_consensus: bool = False) -> str:
    if threshold is not None:
        processed = _prepare_for_ocr(image, channel, threshold)
    else:
        processed = _prepare_for_ocr(image, channel) if channel else _prepare_for_ocr(image)
    votes: Counter[float] = Counter()
    texts: dict[float, str] = {}
    for psm in (7, 13, 8):
        text = _run_tesseract(processed, psm)
        if len(text.replace(".", "")) != int(os.getenv("KILN_OCR_DIGITS", "3")):
            continue
        value = _parse_number(text)
        if value is not None:
            votes[value] += 1
            texts[value] = text
            if votes[value] >= 2:
                return text
    # A complete reading can survive modes that return nothing/truncated text;
    # the burst still needs a strict majority of frames before publishing it.
    if len(votes) == 1:
        value = next(iter(votes))
        if require_consensus:
            return ""
        if channel is None and os.getenv("KILN_OCR_CHANNEL", "green") == "green":
            # A lone green-mode reading is weak: prefer a blue result agreed
            # upon by two modes when it is available.
            for fixed_threshold in (160, 190, 220):
                green_fixed = _read_with_tesseract(image, channel="green", threshold=fixed_threshold, require_consensus=True)
                if green_fixed and _parse_number(green_fixed) == value:
                    return green_fixed
            blue = _read_with_tesseract(image, channel="blue", require_consensus=True)
            if not blue:
                blue = _read_with_tesseract(image, channel="blue", threshold=220, require_consensus=True)
            if not blue:
                blue = _read_with_tesseract(image, channel="green", threshold=190, require_consensus=True)
            if blue and green_fixed and _parse_number(blue) != _parse_number(green_fixed):
                blue_low = _read_with_tesseract(image, channel="blue", threshold=100, require_consensus=True)
                if blue_low and _parse_number(blue_low) == _parse_number(green_fixed):
                    return green_fixed
            if not blue:
                green_high = _read_with_tesseract(image, channel="green", threshold=220, require_consensus=True)
                gray_high = _read_with_tesseract(image, channel="gray", threshold=220, require_consensus=True)
                if green_high and green_high == gray_high:
                    blue = green_high
            if blue and _parse_number(blue) != value:
                green_fixed = _read_with_tesseract(image, channel="green", threshold=190, require_consensus=True)
                blue_fixed = _read_with_tesseract(image, channel="blue", threshold=190, require_consensus=True)
                if green_fixed and green_fixed == blue_fixed:
                    return green_fixed
            if blue:
                return blue
        if channel == "blue" and threshold is None:
            blue_low = _read_with_tesseract(image, channel="blue", threshold=100, require_consensus=True)
            if blue_low and _parse_number(blue_low) == value:
                return blue_low
            alternative = _read_with_tesseract(image, channel="blue", threshold=160, require_consensus=True)
            if alternative:
                return alternative
            if blue_low and _parse_number(blue_low) != value:
                gray_low = _read_with_tesseract(image, channel="gray", threshold=100, require_consensus=True)
                if blue_low == gray_low:
                    return blue_low
        return texts[value]
    if require_consensus:
        return ""
    if not votes and channel is None and os.getenv("KILN_OCR_CHANNEL", "green") == "green":
        # Do not override disagreements between complete green-channel readings.
        blue = _read_with_tesseract(image, channel="blue")
        if blue:
            green = _read_with_tesseract(image, channel="green", threshold=190, require_consensus=True)
            if green and green != blue:
                blue_fixed = _read_with_tesseract(image, channel="blue", threshold=160, require_consensus=True)
                if not blue_fixed:
                    blue_fixed = _read_with_tesseract(image, channel="blue", threshold=220, require_consensus=True)
                if not blue_fixed:
                    blue_fixed = _read_with_tesseract(image, channel="gray", threshold=220, require_consensus=True)
                if blue_fixed == green:
                    return green
        return blue
    if not votes and channel == "blue" and threshold is None:
        # Some dim displays need a fixed threshold after Otsu fails.
        return _read_with_tesseract(image, channel="blue", threshold=100)
    if not votes and channel == "blue" and threshold == 100:
        return _read_with_tesseract(image, channel="blue", threshold=160)
    if not votes and channel == "blue" and threshold == 160:
        return _read_with_tesseract(image, channel="green", threshold=190)
    return ""


def _run_tesseract(processed: np.ndarray, psm: int = 7) -> str:
    with tempfile.NamedTemporaryFile(suffix=".png") as src:
        cv2.imwrite(src.name, processed)
        try:
            result = subprocess.run(
                [
                    "tesseract", src.name, "stdout",
                    "--tessdata-dir", str(TESSDATA_DIR),
                    "-l", "display", "--psm", str(psm),
                    "-c", "tessedit_char_whitelist=0123456789.",
                ],
                check=False, capture_output=True, text=True, timeout=3,
            )
        except (OSError, subprocess.TimeoutExpired):
            return ""
    if result.returncode != 0:
        return ""
    return result.stdout.strip()


def _prepare_for_ocr(image: np.ndarray, channel: str | None = None, threshold: int | None = None) -> np.ndarray:
    # The red cover saturates R; G retains the contrast of the white digit cores.
    channel = channel or os.getenv("KILN_OCR_CHANNEL", "green")
    channels = {"blue": 0, "green": 1, "red": 2}
    if channel == "gray":
        plane = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    elif channel in channels:
        plane = image[:, :, channels[channel]]
    else:
        raise ValueError(f"Unknown OCR channel: {channel}")
    plane = cv2.resize(plane, None, fx=4, fy=4, interpolation=cv2.INTER_CUBIC)
    mode = cv2.THRESH_BINARY_INV | (cv2.THRESH_OTSU if threshold is None else 0)
    _, mask = cv2.threshold(plane, 0 if threshold is None else threshold, 255, mode)
    return cv2.copyMakeBorder(mask, 24, 24, 24, 24, cv2.BORDER_CONSTANT, value=255)


def _parse_number(text: str) -> float | None:
    cleaned = text.strip()
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]*)?", cleaned):
        return None
    return float(cleaned)


def _is_plausible_temperature(value: float | None) -> bool:
    return value is not None and 0 <= value <= 999
