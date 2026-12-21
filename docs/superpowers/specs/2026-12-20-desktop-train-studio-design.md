# Desktop Train Studio Design

Date: 2026-12-20

## Goal

Build a local desktop training studio for SwingCapture. On this Windows PC, the user opens a browser page, imports MP4 videos, waits while the computer extracts pose skeletons, labels where each swing is, trains a new TFLite classifier, and writes that model back into the Flutter app assets.

The studio is a new local web app. It does not add a training tab to the existing mobile Capture / History / Settings app.

## Confirmed decisions

- Form: local web studio, served on this computer.
- Annotation: keep automatic candidate clips, and also allow timeline ranges on the full video.
- Default video folder: `D:\Photos\Swing-Capture`, plus manual import of other files.
- Model update: train TFLite and overwrite `assets/models/`.
- Approach: new studio UI and local server; reuse existing pose extraction, candidate slicing, and TFLite training scripts.

## Out of scope

- Flutter Windows / macOS / Linux desktop app.
- Phone-side labeling or on-device training.
- Coach LLM training, quality scores, or issue tags.
- Moving, renaming, or rewriting original videos.
- Replacing the existing CLI review pages (`launch_swing_review.py`, `index.html`, `review_recheck.html`). Those stay available.

## Architecture

One command starts the studio:

```text
python scripts/launch_train_studio.py --open-browser
```

Default URL: `http://127.0.0.1:8765`. If that port is already taken, the launcher starts on the next free port and prints the actual URL.

The browser talks only to the local Flask server. The server:

1. Scans the default folder and accepts extra imports.
2. Queues pose extraction for videos that do not already have pose outputs.
3. Builds or refreshes the review workspace from pose JSON and feature CSV.
4. Saves candidate labels and timeline swing ranges.
5. Converts confirmed labels into TFLite training windows.
6. Runs TFLite training, backs up current assets, and copies the new model into `assets/models/`.

Existing scripts remain the source of truth for:

- Pose extraction: `scripts/extract_pose_from_video.py`
- Candidate windows: `scripts/prepare_swing_review.py`
- Window features: `extract_window_features()` in `scripts/train_swing_csv_classifier.py`
- TFLite export: `scripts/train_swing_tflite_classifier.py`

The studio may call those scripts as libraries or subprocesses. It must not invent a second pose format or a second feature vector.

## Data locations

Original videos stay in place. The studio only reads them.

| Path | Role |
| --- | --- |
| `D:\Photos\Swing-Capture` | Default import folder |
| `artifacts/pose/` | `<source_id>.pose.json` and `<source_id>.features.csv` |
| `artifacts/review/train_studio/` | Studio workspace, manifest, labels, timeline ranges |
| `artifacts/models/swing_tflite/<timestamp>/` | One training run |
| `artifacts/models/backup/<timestamp>/` | Copy of `assets/models/` taken before overwrite |
| `assets/models/` | Model files bundled with the Flutter app |

`artifacts/` is already gitignored. `assets/models/` is tracked, so a successful train changes the repo working tree.

If two files have the same stem, pose outputs would collide. The studio keys each video by a stable `source_id` derived from the absolute path, and writes pose files as `<source_id>.pose.json` / `<source_id>.features.csv`. Display name stays the original filename.

Duplicate detection: same file size and same SHA-256 of the first 1 MiB plus last 1 MiB. Duplicates stay listed, marked as duplicates, and only the first copy is queued unless the user explicitly includes the other copy.

## Video library

On startup, and when the user clicks refresh, scan `D:\Photos\Swing-Capture` for `*.mp4` (case-insensitive), non-recursive.

Manual import accepts one or more MP4 files from any folder. Imported files are referenced by absolute path. They are not copied into the default folder.

Each library row shows:

- filename
- duration if known
- status: `pending`, `extracting`, `ready`, `failed`, `duplicate`
- progress percent while extracting
- candidate count and labeled count when ready

The ~5.6 GB file `20261220_111927.mp4` is a normal library item. It is queued like any other video. The page stays usable while it extracts.

## Pose extraction

Reuse MediaPipe extraction from `extract_pose_from_video.py` with the current defaults: model complexity 1, sample every frame, smooth window 5.

Outputs per video:

- `artifacts/pose/<source_id>.pose.json`
- `artifacts/pose/<source_id>.features.csv`

Do not write overlay MP4s by default. The studio draws the skeleton in the browser from `pose.json`.

If both pose files already exist and the source video path, size, and mtime match the stored fingerprint, skip extraction.

Extraction is serial: one video at a time. The current job writes progress that the page polls. Closing the browser does not cancel the queue. Restarting the studio resumes unfinished videos and reuses finished outputs.

A failed video records the error text, stays out of training, and can be retried.

## Review workspace

After a video has pose outputs, generate candidate windows with the existing peak finder in `prepare_swing_review.py`:

- pre-roll 1200 ms
- post-roll 1200 ms
- peak threshold 1.8
- cooldown 700 ms
- candidate limit grows with duration: at least 24, about one per 3 seconds, capped at 400, so a long video can keep multiple swings
- if no peak, keep top 8 windows

Each candidate stores `source_id`, `candidate_id`, `window_start_ms`, `window_end_ms`, and a CSV path. The studio plays the original video and seeks to the candidate window. It does not cut a second MP4 clip, so the 5.6 GB file is not duplicated. Candidate CSV slices are still written, because training reads those rows.

Positive label name: `baseball_swing`. Negative label name: `other`. Skip label name: `skip`.

## Studio UI

Single page, three columns.

**Left: library.** Refresh, manual import, status, duplicate badge. Selecting a row loads that video in the center.

**Center: full video.** HTML video of the original file, canvas overlay of the upper-body skeleton from `pose.json` (`nose`, shoulders, elbows, wrists, hips). Timeline under the video shows:

- light blocks: automatic candidate windows
- dark blocks: user swing ranges

Marking a swing range:

- Pause at swing start, press start, play to swing end, press end.
- Or drag a range on the timeline.
- A video may contain many ranges.
- A range can be deleted.

**Right: candidates for the current video.** Each candidate can be labeled `baseball_swing`, `other`, or `skip`. Unlabeled candidates stay unlabeled.

**Top bar.** Extraction progress, labeled positive count, labeled negative count, train button, train status.

Keyboard:

- `D`: current candidate = `baseball_swing`
- `A`: current candidate = `other`
- `S`: current candidate = `skip`
- Left / Right: previous / next candidate
- `[` / `]`: previous / next video
- `I`: set swing-range start at current time
- `O`: set swing-range end at current time and save the range

`I` / `O` are separate from candidate labels so the two annotation modes do not share keys.

Labels and ranges autosave to the studio workspace after every change.

A video has a `timeline_complete` checkbox. Checking it means the user has watched the timeline and marked every swing they care about.

## Training samples

Training uses only human-confirmed labels.

Candidate samples:

- `baseball_swing` → positive
- `other` → negative
- `skip` or empty → ignored

Timeline samples:

- Each saved swing range becomes one positive window.
- Feature rows are the `features.csv` rows whose `timestamp_ms` falls inside `[start_ms, end_ms]`.
- The window is aggregated with the existing `extract_window_features()`.
- If a range overlaps an automatic candidate by at least 50% of the candidate duration, that candidate is prelabeled `baseball_swing` with `labelSource=timeline_overlap`. The user can change it. A remaining prelabel is used in training, because the timeline mark is the human confirmation.

When `timeline_complete` is true, every still-unlabeled automatic candidate on that video whose window does not overlap any saved swing range is labeled `other` with `labelSource=timeline_complete`.

Windows without feature rows are excluded.

Dedup: on the same video, if two training windows overlap by at least 70% of the shorter window, keep one. Prefer a timeline window over an automatic candidate. If both are the same kind, keep the earlier start.

Train button stays disabled unless all of these are true:

- at least 20 usable samples
- at least one `baseball_swing`
- at least one `other`
- every counted sample already has feature rows
- no training job is already running

Training may start while other library videos are still extracting. Unfinished videos simply contribute no samples yet.

The top bar shows the exact reason when the button is disabled.

## Training and asset write-back

Pose extraction and TFLite training use separate Python environments, matching the current repo docs: MediaPipe lives in the pose environment, TensorFlow lives in the TFLite environment. The studio launcher finds `.venv-pose` for extraction and `.venv-tf` for training. If `.venv-tf` is missing, extraction and labeling still work, and the train button explains that the TFLite environment is missing.

Training command is the existing TFLite trainer, pointed at a studio-generated review dir and labels file that already contain both candidate windows and timeline windows.

Outputs of one run:

- `swing_classifier.tflite`
- `swing_classifier_labels.json`
- `swing_classifier_report.json`

Write-back sequence:

1. Train into `artifacts/models/swing_tflite/<timestamp>/`.
2. If training fails, stop. Do not touch `assets/models/`.
3. Copy current `assets/models/swing_classifier.tflite`, `swing_classifier_labels.json`, and `swing_classifier_report.json` to `artifacts/models/backup/<timestamp>/`.
4. If backup fails, stop. Do not overwrite assets.
5. Copy the three new files onto `assets/models/`.
6. Show success, the report accuracy / F1, and the instruction to reinstall the app with `flutter run`.

The studio does not run `flutter run` itself.

Restore: the studio page lists backups and can copy one backup set back onto `assets/models/`.

## App model cache

Current `SwingTfliteInferenceService` loads `<app-documents>/models/swing_classifier.tflite` if that file exists, and only copies from assets when the documents file is missing. After the first inference, a rebuilt app can keep using the old cached model.

Change the loader so the bundled asset replaces the documents cache when the asset bytes differ from the cached file. Compare file length first, then SHA-256 if lengths match. If they differ, overwrite both the cached `.tflite` and labels JSON from assets, then open the interpreter from the refreshed files.

History detail inference stays on the same button. No new phone UI is required.

## Error handling

- Unreadable import: keep the row, status `failed`, show the error, continue with other videos.
- Pose extraction crash: status `failed`, retry allowed, excluded from training.
- Missing default folder: studio still starts, library is empty, page asks the user to import files or restore the folder.
- Autosave failure: keep the last successful labels on disk, show a save error, do not pretend the latest click was stored.
- Train already running: ignore a second start and show the existing job.
- Train failure: keep logs, leave `assets/models/` unchanged.
- Backup failure: leave `assets/models/` unchanged.
- Asset copy failure after backup: restore from the backup just taken, then show the error.

## Testing

Python tests, no real 5.6 GB extract required:

- Library scan lists MP4s from a temp folder and ignores non-MP4 files.
- Duplicate detection flags two identical temp files.
- Timeline range becomes a positive window with the correct CSV slice.
- Overlap prelabel marks the matching candidate `baseball_swing`.
- `timeline_complete` labels remaining non-overlapping candidates `other`.
- Dedup keeps one of two heavily overlapping windows.
- Train gate rejects fewer than 20 samples and single-class sets.
- Write-back copies assets only after a fake successful train, and restores backup if the copy step fails.

Flutter tests:

- If documents cache matches assets, keep the cache.
- If assets differ, replace the cache from assets.

Manual acceptance on this PC:

1. Start the studio and see the videos in `D:\Photos\Swing-Capture`.
2. Manually import one extra MP4.
3. Extract pose for at least one short `swing_*.mp4` and see the skeleton overlay.
4. Label one candidate `baseball_swing` or `other`, and mark one timeline swing range.
5. After enough labeled samples exist, train and confirm `assets/models/` changed and a backup exists.
6. Reinstall the Android app and confirm inference uses the new bundled model.

If the current labeled set is still under 20 samples, steps 5 and 6 wait until labeling reaches the gate. The studio itself is still accepted if steps 1–4 pass and the train button correctly stays disabled with the sample-count reason.

## Files

Create:

- `scripts/launch_train_studio.py`
- `scripts/serve_train_studio.py`
- `scripts/train_studio_library.py`
- `scripts/train_studio_samples.py`
- `scripts/templates/train_studio.html`
- `scripts/templates/train_studio.js`
- `scripts/templates/train_studio.css`
- `tests/python/test_train_studio_library.py`
- `tests/python/test_train_studio_samples.py`
- `test/swing_tflite_model_cache_test.dart`

Modify:

- `scripts/train_swing_tflite_classifier.py` so it can train from the studio review dir, including timeline windows already materialized as candidates.
- `lib/features/history/domain/services/swing_tflite_inference_service.dart` for cache refresh.
- `README.md` and `docs/README_模型训练.md` with the studio start command.

Keep unchanged unless a reuse bug blocks the studio:

- `scripts/extract_pose_from_video.py`
- `scripts/prepare_swing_review.py`
- existing review HTML templates
- Capture / History / Settings navigation
