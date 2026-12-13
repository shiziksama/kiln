# kiln

The Raspberry Pi runs a Python collector. It reads sensors and sends readings
to the PHP receiver; Python does not store readings in a local database. The
PHP site stores them in its server-side SQLite database and renders the
dashboard and charts; FastAPI is not used.

- ambient temperature from DHT11
- humidity from DHT11
- kiln temperature parsed from a camera frame when available

If no camera is connected, collection continues using the DHT11 sensor. The
kiln temperature is sent as `null` and the reading source is `sensor-only`.
If `KILN_REMOTE_URL` is unset, readings are collected but not retained.

The PHP dashboard refreshes its charts every 10 seconds and shows the latest
120 readings plus minute averages for the last 24 hours (1440 minute slots).
Missing values break chart lines. Hover over either chart to inspect values.
Zoom the minute chart with the mouse wheel or +/− buttons, drag to pan, and
use “Усі 24 години” to reset. Zoom ranges from 10 minutes to the full day
and stays selected across data refreshes.
The header shows elapsed time since the latest reading and the last successful
data fetch; both timers update every second.

## Remote PHP dashboard

The root `receive.php` endpoint accepts a JSON POST and saves it to SQLite at
`data/readings.sqlite3` on the PHP server. `index.php` renders the two
charts as the old dashboard: recent readings and per-minute averages, with
independent toggles for each measurement. `index.php` serves the dashboard markup; the browser fetches JSON from
`data.php` immediately and every 10 seconds while the page is visible.
`data.php` reads SQLite and returns `readings`, `minutes`, and `latest`. The PHP server needs PHP's SQLite3
extension and write access to the `data/` directory. The receiver accepts POST
requests without authentication.

To send readings from this collector, set these environment variables for the
Python service (for example, add them to `scripts/kiln.service`):

```ini
Environment=KILN_REMOTE_URL=https://your-server.example/receive.php
Environment=KILN_REMOTE_INTERVAL=10
```

The JSON record contains `timestamp` (UTC ISO 8601), `ambient_temperature`
(°C), `humidity` (%), `kiln_temperature` (°C), and `source` (`camera`, `video`,
or `sensor-only`). The three measurements may be `null` if unavailable. For migration to
MySQL, these map naturally to `timestamp` (DATETIME/TIMESTAMP), three nullable
`DOUBLE` columns, and `source` (VARCHAR); keep a unique key on `timestamp`.

When you are ready to provide MySQL connection details, send the hostname, port,
database name, username, password, whether TLS is required, and the PHP server's
base URL.

## Run the collector

```bash
.venv/bin/python main.py
```

## Systemd

The collector service is `kiln.service`.

```bash
sudo systemctl status kiln.service
sudo systemctl restart kiln.service
```

Logs:

```bash
journalctl -u kiln.service -f
```

`kiln.service` starts `kiln-svitlobot-ping.service` with it. Add the SvitloBot
channel key to the project `.env` file:

```bash
printf 'SVITLOBOT_CHANNEL_KEY=%s\n' '<YOUR_CHANNEL_KEY>' >> .env
sudo systemctl daemon-reload
sudo systemctl restart kiln.service
```

The service then pings the channel every 70 seconds. View its logs with:

```bash
journalctl -u kiln-svitlobot-ping.service -f
```

## Sources

Use the sample video:

```bash
KILN_SOURCE=video .venv/bin/python main.py
```

Use the camera:

```bash
KILN_SOURCE=camera KILN_CAMERA_INDEX=/dev/v4l/by-id/usb-Jieli_Technology_USB_Composite_Device-video-index0 .venv/bin/python main.py
```

USB capture defaults to V4L2 + MJPG 1280x720 at 30 FPS. Override if needed:

```bash
KILN_CAMERA_BACKEND=v4l2 KILN_CAMERA_FOURCC=MJPG KILN_CAMERA_WIDTH=1280 KILN_CAMERA_HEIGHT=720 KILN_CAMERA_FPS=30 KILN_CAMERA_WARMUP_SECONDS=3 .venv/bin/python main.py
```

## Display Calibration

The red display panel is located automatically by default, so small camera
movements do not invalidate the crop. If no red panel is found in a dark scene,
the locator also looks for an aligned row of bright warm-colored digit cores,
requiring the configured digit count and excluding isolated status LEDs.
Digits are read with ssocr and Tesseract. To disable
automatic location and use manual coordinates:

```bash
KILN_AUTO_DISPLAY=0 KILN_DISPLAY_ROI=510,225,110,65 KILN_DIGITS_ROI=23,17,66,32 .venv/bin/python main.py
```

Format is `x,y,width,height`. The digits ROI is relative to the display crop.
These defaults were calibrated for the current camera position at 1280x720;
recalibrate for other positions, resolutions, or the archived sample video.

The dashboard shows the latest display crop so the ROI can be checked visually.


## Camera and Tesseract experiments

Install `ssocr` and Tesseract on the collector (Debian/Ubuntu:
`sudo apt install ssocr tesseract-ocr`). For three-digit readings, ssocr first
examines the green channel at threshold 190 and, if that produces a complete
reading, checks it against an Otsu-thresholded image. If the two complete
readings disagree, or ssocr cannot produce a complete result, the collector
uses Tesseract. A missing or failed ssocr is logged and also falls back to
Tesseract. Set `KILN_SSOCR_ENABLED=0` to disable ssocr, or set
`KILN_SSOCR_PATH` to use a non-default executable. Other digit counts use
Tesseract only. The burst still needs a strict majority before publishing.

Tesseract uses the bundled display font model, a digit
whitelist, and PSM 7, 13 and 8. Complete results are compared across modes.
Model provenance and license are in `models/tessdata/README.md`. The
input is enlarged 4x, thresholded with Otsu, and inverted to dark digits on a
white background with padding. `KILN_OCR_CHANNEL=green` is the default;
if green produces no complete result, the blue channel is tried as a fallback,
including a fixed threshold if both Otsu attempts return no complete reading.
`red`, `blue`, and `gray` are also supported. On the current bright red display,
the red channel saturates the background; green preserves more digit contrast.
The collector requires a strict majority over a burst of 12 frames. Each result
must contain all three digits, including leading zeros (`KILN_OCR_DIGITS=3`).
The supported temperature range is 0..999°C. A plausible result from one frame
is not proof of accuracy; validate at other displayed temperatures.
For the default green channel, an initial reading can be corrected when both
green at threshold 190 and blue at threshold 160 agree on a
different complete reading. These checks add OCR calls and may increase cycle
time; agreement is not proof that a reading is correct.

Capture eight frames and save each full frame, display crop, processed channel
images, raw Tesseract text, and `report.json` locally (no sensor reads or uploads):

```bash
.venv/bin/python scripts/camera_probe.py --output data/camera-experiment/new
```

The probe accepts `--camera 1` or a stable `/dev/v4l/by-id/...-video-index0`
path, plus `--width`, `--height`, `--samples`, and `--warmup`. It restores the
previous capture format on exit. Run only when the camera is free. To compare
saved frames again without opening the camera:

```bash
.venv/bin/python scripts/camera_probe.py --input data/camera-experiment --output data/camera-experiment/analysis
```

The probe scales the 720p calibration to the captured frame size, assuming the
same camera view. The collector uses ROI coordinates exactly as configured.
Camera experiment files are ignored by Git under `data/`. Changes to the unit
in `scripts/kiln.service` must be installed and systemd reloaded before they
affect the running service.

The installed service can use the camera settings drop-in without replacing its
other settings:

```bash
sudo install -m 644 scripts/camera.conf /etc/systemd/system/kiln.service.d/camera.conf
sudo systemctl daemon-reload
sudo systemctl restart kiln.service
```

Successful receiver acknowledgments are logged as `Reading uploaded` with the
actual measurements. Run the OCR checks (including all ten synthetic digit
shapes and archived display crops at shifted positions):

```bash
.venv/bin/python -m unittest discover -s tests -v
```

## Automatic OCR archive for offline debugging

The collector saves failed OCR bursts under `data/ocr-archive` by default;
bursts with a successful majority result are not archived. Each frame is saved as a lossless
color PNG crop of the display panel, retaining its border around the digits.
One full-frame lossless PNG is also saved with the first failed burst and then
with the first failed burst at least 60 seconds after the previous snapshot.
Restarting the collector starts this snapshot timer again. The archive is limited to 10 GB
(10,000,000,000 bytes): before saving a burst, the oldest complete bursts are
deleted until it fits. Other files in the archive directory count toward the
limit but are not deleted. If a burst cannot fit, it is skipped. An interrupted
write can leave an incomplete directory, which must be removed manually.

To change the directory or size limit, set these environment variables:

```ini
Environment=KILN_OCR_ARCHIVE_DIR=/path/to/kiln/data/ocr-archive
Environment=KILN_OCR_ARCHIVE_MAX_BYTES=10000000000
```

Restart the installed service after configuring its environment. Set the size
limit to 0 to disable recording. Version 2 `capture.json` records per-frame
values, crop coordinates in the source frame, local digit coordinates, the final
majority result, calibration and OCR settings. A missing display is recorded
without a crop; it does not trigger an extra full-frame snapshot.
Color crops support channel, brightness, contrast and threshold experiments;
retesting full-frame display location or surrounding lighting requires one of
the minute snapshots (`full-frame.png`). Copy useful examples before they
rotate out. Archive write failures are logged and collection continues.

Copy a burst directory from the collector machine to this machine, then run:

```bash
.venv/bin/python scripts/camera_probe.py --input data/ocr-archive/burst-EXAMPLE --output data/review
```

The probe supports both older full-frame archives and version 2 crops. It
restores the archived calibration/settings and saves channel masks, raw OCR text
and a report even when the display could not be located. Minute snapshots are
excluded from burst voting. To analyze a snapshot as a full image, copy it into
a separate input directory as `frame-snapshot.png`. Use `--current-settings`
to try settings from the current environment instead. For version 2 crops the
stored local geometry is always used; for full frames the probe then uses its
usual 720p calibration scaling. This does not open
the camera, read sensors or upload readings. Keep examples from different
lighting conditions and record the actual displayed number separately before
comparing changes; an accepted OCR result is not a ground-truth label.

## Review the OCR archive

Run the local review page on the machine containing the archive:

```bash
python3 tools/ocr_review/server.py
```

Open <http://127.0.0.1:8765/>. The page includes every recorded frame,
including records with missing crops, as well as full-frame snapshots and other
PNG files in burst directories. It shows the OCR result recorded at capture
time, or the latest result from the reprocessing command below. Confirm it, enter the actual
number, or mark the image unreadable. Full-frame snapshots have no per-frame
OCR result and can be labeled manually. Progress is stored in
`data/ocr-review/reviews.sqlite3`; use the download link to export JSON. The
default queue shows unreviewed frames with missing images or OCR results,
disagreement with the burst result or the original OCR result, and one example
from each burst without a final result. Other frames and full snapshots remain
available in the filters. These heuristics cannot detect every incorrect reading.
The archive is indexed at server startup, so restart it to include newly captured
bursts. Use `--archive`, `--database`, or `--port` to override the defaults.
Keep the archive in place during review: rotation or deletion can remove images.
These human labels are needed before measuring accuracy or building regression
tests; a confirmed OCR result alone does not change the OCR implementation.

Run the current OCR over every archive record (missing original results first):

```bash
.venv/bin/python tools/ocr_review/reprocess.py
```

Results appear on the page as they become available. Unrecognized images are
also copied to `data/ocr-review/unrecognized` for later review; they are not
labeled test cases until their actual values have been checked. The command
resumes completed work when restarted; use `--again` after OCR changes to retry
every item, or `--unrecognized` to retry only failed images. Copies of earlier
failures remain in the directory even after a successful retry. It requires
OpenCV and Tesseract like the collector.

Compare the current OCR implementation against the labeled images with:

```bash
.venv/bin/python tools/ocr_review/check_labels.py
```

This writes `data/ocr-review/check-results.json` with per-image results and
counts of correct, incorrect, unrecognized, unreadable, and unreviewed items.
If `ssocr` is installed, the same report also compares its three-digit
seven-segment readings and the collector's ssocr-then-Tesseract combination.
It reports corrected and regressed readings against the labels. The report
shows `segments.status` as `unavailable` if ssocr is not
installed; use `--ssocr /path/to/ssocr` to select an executable or
`--no-segments` to skip it explicitly. On Debian/Ubuntu ssocr is available as
the `ssocr` package.
Unreviewed and unreadable items are not treated as passing tests. The command
returns status 2 while any items remain unreviewed, and status 1 on OCR errors.
The check
requires OpenCV and Tesseract, like the collector. Stored crop geometry is used
for archived display crops; full-frame snapshots use current display detection.

To evaluate an alternative seven-segment reader without changing collector
behavior or the review database, install `ssocr` separately and run:

```bash
.venv/bin/python tools/ocr_review/check_segments.py
```

This comparison uses the same ssocr processing as the collector. It writes
`data/ocr-review/segments-results.json`; snapshots and
images without usable crop geometry are skipped. The results are not an
independent accuracy estimate: reviewed frames include correlated frames from
the same bursts, and some labels were confirmed against OCR suggestions.
Add `--compare-tesseract` to rerun the current OCR on frames recognized by
ssocr and report disagreements, corrections, and regressions. Other frames
would keep the current OCR result if ssocr were used as a first attempt.
