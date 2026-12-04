# ICC Profiler

Build custom ICC printer profiles by printing a generated test chart, measuring
the printed output, and feeding the result through [ArgyllCMS](https://argyllcms.com).
This project is orchestration/glue only — all color science is delegated to
ArgyllCMS's own command-line tools (`targen`, `printtarg`, `scanin`, `colprof`,
`profcheck`); nothing here reimplements profiling math.

A local web UI (and an equivalent CLI) walks you through: generating a patch
chart (optionally including specific colors you care about as real measured
patches), printing it, measuring the print, and building + verifying the
resulting `.icc` profile.

![Main page](docs/images/mainpage.png)

## Two measurement methods

| | **Scanner** | **Colorimeter CSV import** |
|---|---|---|
| Hardware | A flatbed/consumer scanner you likely already own | A real colorimeter/spectrophotometer not natively driven by ArgyllCMS (e.g. CHNSpec DS-173, 3nh PS110) |
| Extra prerequisite | A physical IT8.7 reference target + its vendor CGATS reference data | None |
| Effort per profile | One scan of the chart + one scan of the IT8 target | Measuring every chart patch individually by hand |
| Accuracy | Capped by scanner characterization quality | Meaningfully higher — real colorimetric measurement |

Pick per job. Both produce the same `.ti3` measurement format and feed the
same `colprof`/`profcheck` steps.

> **Colorimeter users: set the device to D50 / 2°.** ICC profiles and
> ArgyllCMS expect L\*a\*b\* relative to the D50 illuminant and the 2°
> standard observer. Handheld colorimeters such as the 3nh PS110 and
> CHNSpec DS-173 often default to **D65 / 10°**. Readings taken that way
> shift every color in the profile, and `verify` cannot notice, because it
> checks the profile against those same readings. Set the instrument to
> D50 / 2° before measuring, then confirm that on the job page (or set
> `measurement.colorimeter_csv.lab_reference` to `"D50_2"`).
> `import-measurements` refuses to run until you do. D65 / 2° readings are
> also accepted (`"D65_2"`) and converted to D50 with the Bradford chromatic
> adaptation. A 10° observer can't be converted without spectral data, so
> re-measure in that case.

Example colorimeter: the [3nh PS110](https://www.3nh.com) handheld
spectrocolorimeter (D/8, SCI, CIE LAB, USB/Bluetooth, ships with the SQCX PC
app) — measure each patch with its own app/software, export the readings as
CSV, then upload that CSV per the colorimeter-CSV workflow below. Any
device that can export a CSV of per-patch readings works the same way; this
project talks to it only through that CSV, not through any vendor API.

## Install

### ArgyllCMS

- **WSL / Ubuntu**: `sudo apt update && sudo apt install argyll` (pulls in
  `argyll-ref` for reference/chart-template data). Optionally
  `sudo apt install argyll-doc` for local HTML docs — read
  `doc/scanin.html` and `doc/Scenarios.html` before a real profiling run; a
  few exact flags in this project are marked unverified (see Limitations).
- **Native Windows**: download the official build from
  [argyllcms.com](https://argyllcms.com), extract it (e.g. to `C:\Argyll\`),
  and either add `C:\Argyll\bin` to PATH or set `"argyll": {"bin_dir": "C:\\Argyll\\bin"}`
  in your job config.

Run `python -m icc_profiler doctor` (or the "doctor" check before your first
job) to confirm all required tools resolve.

### This project

```
python -m venv .venv
source .venv/bin/activate   # or .venv\Scripts\activate on native Windows
pip install -r requirements.txt
```

## Usage

### CLI

```
python -m icc_profiler init-job --config configs/example_job_scanner.json
python -m icc_profiler run --job example_scanner_job
python -m icc_profiler status --job example_scanner_job
```

`run` executes every remaining stage and stops cleanly (exit 0, not an error)
whenever it's waiting on a human step — printing the chart, scanning it,
or measuring patches with a colorimeter. Re-run `run` once that's done to
continue.

`run --force` re-runs every stage *after* the chart (re-reading or
re-importing the measurements, rebuilding and re-verifying the profile). It
keeps the chart, because regenerating it reshuffles which color is printed
under each label and invalidates anything already printed and measured.
`run --regenerate-chart` starts over from a new chart.

Paths in a job's `config.json` may be relative to the job folder (e.g.
`02_measurements/export.csv`); the web UI stores them that way so a job
keeps working if the project folder moves or runs under native Windows
instead of WSL.

### Web UI

```
uvicorn icc_profiler.webapp.app:app --reload
```

Or, to skip activating the venv yourself: `./start_profiler.sh` (runs the
same command via the project's `.venv`; any extra arguments are passed
through to uvicorn, e.g. `./start_profiler.sh --port 8080`).
On native Windows, double-click `start_profiler.bat` (or run it from a
terminal with the same extra arguments). The first run creates a separate
`.venv-win` venv and installs the requirements, so it never clashes with the
WSL `.venv`.

Open `http://localhost:8008` (the start scripts use port 8008; plain
`uvicorn` without `--port` uses 8000). Create a job, pick a measurement method, add
any custom target colors, generate the chart, print it, upload your
scan(s)/CSV export, run the remaining stages, and view the results.

Stages run in the background: the job page shows what's running and
updates itself when it finishes, so a long `colprof` run no longer leaves
the browser spinning. Only one stage runs per job at a time (a second click,
or the CLI on the same job, is refused until the first finishes).

The server only answers to `localhost` / `127.0.0.1` and rejects form posts
sent from other websites. To open the UI from another machine, start it
with `--host 0.0.0.0` and list the names you'll use, e.g.
`ICC_PROFILER_ALLOWED_HOSTS="localhost,192.168.1.20" ./start_profiler.sh --host 0.0.0.0`.

## Portable version (USB drive, Windows and Linux)

To run the profiler on PCs that have nothing installed, for example off a
USB stick, build the portable version:

```
python scripts/build_portable.py                  # Windows + Linux
python scripts/build_portable.py --only windows   # or one platform
python scripts/build_portable.py --app-only       # refresh just the app code after a change
```

This writes `dist/ICC_Profiler_Portable/` and a zip of it (about 180 MB for
both platforms). Copy the folder to the USB drive. It holds a private Python
3.14 and ArgyllCMS 3.5.0 for each platform, the app, and **one shared
`jobs` folder**, so a job started on Windows can be finished on Linux and
the other way round.

**The source and the portable version share their jobs.** Once
`dist/ICC_Profiler_Portable/` exists, `start_profiler.bat` /
`start_profiler.sh` (and the CLI) keep their jobs in its `jobs` folder (and
IT8 files in its `shared` folder) instead of the project's own `jobs/`. A
job made either way is in the portable folder, so copying that whole folder
to the stick takes every job along. The first build copies the jobs that
were in the project's `jobs/` into it; a job already in the portable folder
is never overwritten. Rebuilding replaces only the program files and
launchers: `jobs`, `shared` and any other files you keep in the folder
(exported PDFs, profiles, measurement files) stay. After changing the code,
`--app-only` updates the portable copy in seconds; the zip holds only the
program, with empty `jobs` and `shared` folders.

The portable version is a **desktop app**: it opens in a window of its own,
with no browser tab, no console and no server to start or stop.

- **Windows:** double-click `ICC Profiler.exe`.
- **Linux (x86_64, glibc 2.28+):** double-click `ICC Profiler.desktop` (the
  file manager may ask you to trust it / allow launching first) or run
  `bash Start_Linux.sh`. `bash Start_Linux.sh --install-menu` adds it to
  the applications menu, with its icon.
- Close the window to stop it. A stage that is still running (a long
  `colprof`) finishes and is saved first. Starting it again while it runs
  opens a second window.
- Command line: `icc_profiler.bat doctor` / `bash icc_profiler.sh doctor`.

How it works (`icc_profiler/desktop.py`): the same pages are served by an
engine inside the app's own process, on `127.0.0.1` only (port 18008, or
any free port if that one is taken), and shown in a chromeless app window
of a browser engine the PC already has: Microsoft Edge on every Windows
10/11, Chrome/Chromium/Edge/Brave/Vivaldi on Linux. The window uses a
private profile, so your normal browser is not touched; a Linux PC without
any of those opens the default browser instead. Every page sends a
heartbeat; when the last window is gone the app quits. `Start_Windows.bat`
does the same with a console that shows what happens (for troubleshooting);
`--browser` on either start script opens a normal browser tab instead. The
log is `%LOCALAPPDATA%\ICC_Profiler\desktop.log` (Windows) or
`~/.local/state/ICC_Profiler/desktop.log` (Linux). From the source
checkout, `python -m icc_profiler.desktop` starts the same app.

`ICC Profiler.exe` is a tiny launcher (`scripts/launcher/launcher.c`). The
build compiles it when MinGW-w64 is installed
(`sudo apt install gcc-mingw-w64-x86-64`), otherwise it uses the copy in
`scripts/launcher/`.

Linux details the launcher handles itself:
- FAT32/exFAT sticks are often mounted without permission to run programs.
  The first start then copies Python and ArgyllCMS to
  `~/.cache/icc_profiler_portable`; the jobs stay on the stick.
- If the stick is read-only (an Ubuntu live session mounts its own boot
  stick that way), jobs go to `~/ICC_Profiler/jobs` instead and the
  terminal (or a desktop notification) says so.
- ArgyllCMS needs the X11 libraries. When the bundle is built on Linux,
  copies of them are included and used only on PCs that lack them.

The build runs on Linux/WSL or Windows. Downloads are cached in
`build/cache` and checked against pinned SHA256 sums; to upgrade Python or
ArgyllCMS, change the constants at the top of the script.

ArgyllCMS is AGPL v3; the bundle includes its `License.txt` and a pointer to
its source code at argyllcms.com.

## Chart layout

printtarg packs the patches into the top-left corner of the page, lets a
strip run as far down as it fits (e.g. 28 patches) and draws the patches
touching. The profiler re-lays every chart (main chart, check chart, spot
proof) so that:

- each strip holds a **multiple of 5** patches (25 instead of 28), which
  makes counting along a strip easy (`chart.strip_multiple`, 0 = off);
- there's a **1 mm white line** between neighbouring patches
  (`chart.patch_border_mm`). It's painted inside each patch box, and with a
  minimum patch size the boxes grow by the same amount, so the colored part
  still has the minimum size;
- the chart sits in the **middle of the sheet**: the printable TIFF/PDF is
  exactly the paper size (`chart.center_on_page`). Print it at 100 % (no
  "fit to page").

All three are under Edit settings. scanin still reads these charts: it finds
the chart anywhere on a scan and samples only the middle of each patch.
Changing any of them means regenerating and reprinting the chart.

## Keeping results consistent

Each stage consumes the previous stage's output, so whenever a stage runs,
or one of its inputs changes, every later stage goes back to "pending":

- Re-running `generate-chart`, changing chart settings, or adding/removing a
  custom color resets the chart and everything after it.
- Uploading a new IT8 scan or reference data resets `build-scanner-profile`
  onwards; a new chart scan or CSV resets `read-chart` / `import-measurements`
  onwards; changing profile settings resets `build-profile` onwards.

Measurements are also tied to the exact chart they were taken from.
Regenerating the chart reshuffles which color sits under each printed label
(A1, A2, ...), so a CSV, scan, or guided-scan readings made for an older
print are refused instead of silently producing a wrong profile. (For a
CSV or scan path typed into `config.json` by hand for the CLI, the file
just has to be newer than the chart.) Old jobs whose `state.json` shows a
stage "done" before an earlier stage re-ran have those stages shown as out
of date.

## CMYK ink limits

For CMYK jobs, set a total ink limit (e.g. 300%) under Edit settings
(`chart.ink_limit`). It goes to `targen -l`, so the chart never asks for
more ink than the paper takes, and to `colprof -l`, so the profile respects
it too. An optional black limit (`output.black_ink_limit`) goes to
`colprof -L`. Changing the ink limit means regenerating and reprinting the
chart. (ArgyllCMS 3.1.0's `targen` hangs for minutes with exactly `-l300`,
so 300% is passed as 299.9%.)

## CSV exports

The CSV import accepts UTF-8 (with or without BOM), UTF-16 and Windows-1252
files, `,` / `;` / tab separators, and decimal commas (`52,3`) in `;`- or
tab-separated files. Column headers are matched case-insensitively.
Readings are checked before they reach `colprof`: L\* must be 0–100 and
a\*/b\* within ±150, and the error names the line and patch.

## Tests

```
pip install -r requirements-dev.txt
pytest                 # everything (Argyll tests skip if ArgyllCMS isn't installed)
pytest -m argyll       # just the end-to-end runs against a real ArgyllCMS
ruff check .
```

The unit tests use a fake ArgyllCMS, so they run anywhere in about two seconds.

## A note on `output.quality`

`colprof`'s quality setting (`low`/`medium`/`high`/`ultra`) has a real
performance cliff: `high`/`ultra` were observed taking several minutes even
on a 15-21 patch synthetic test during development, apparently much worse
on data with many duplicate/near-duplicate points (e.g. a small or
degenerate patch set). `medium` is colprof's own documented default and
was fast in the same tests — the example configs and the web UI's job
creation form both default to it. Reach for `high`/`ultra` deliberately for
a final production profile once your patch set is large and realistic, not
as a default for every run.

The scanner correction profile built in `build-scanner-profile` has its own
setting (`measurement.scanner.profile_quality`, default `medium`, under Edit
settings for scanner jobs), since a shaper+matrix input profile gains little
from `high`/`ultra`.

### SQCX (3nh PS110) and other software that can't rename readings

The colorimeter upload also takes `.xlsx` exports. Set **"Readings are
matched to patches: by measuring order"** on the job page and measure the
chart down each printed column: A1, A2, … to the end of column A, then
B1, … Rows named `Standard…` are skipped, only the chosen SCI/SCE mode is
used, and an Ill/Obs column that doesn't match the job's setting is refused.

## The workflow on the job page

The job page lists the whole flow, top to bottom:

1. **Colors you care about** (optional): custom target colors (device
   values, printed on the chart as extra patches) and spot colors (Pantone
   or any L\*a\*b\* color). Add them first: target colors go on the chart,
   spot colors go on the profile proof and get recipes once the profile
   exists.
2. **Generate the charts**: `generate-chart` makes the main chart *and*
   (colorimeter jobs) the check chart, so both are printed in one go
   ("Download both charts (one PDF)"). The check chart size is under Edit
   settings (`chart.check_patch_count`; 0 = none).
3. **Print and measure** both, and upload both exports.
4. `import-measurements`, `build-profile`, `verify`.
5. **Check the profile** with the check chart readings.
6. **Profile proof**: known colors printed *through* the profile.
7. **Spot color recipes**.

## Check chart (real accuracy test)

Colorimeter jobs only. `generate-chart` makes it together with the main
chart (or make a new one on its own on the job page, or with
`python -m icc_profiler check-chart --job NAME`).
Its patches are random points that fall between the main chart's patches,
and its strips are labelled P, Q, … so the two sheets can't be mixed up.
Print it the same way, measure it with the same settings, upload the export
and click "Check the profile" (or `check-profile --job NAME --export FILE`).
The result is the profile's error on colors it has never seen. As a rough
guide, an average ΔE under 2 is very good and 2–3 is good. Files go to
`06_check/` and never touch the main pipeline.
If the bad patches sit together in one or two printed strips, the result
says so, names the ink that looks missing and gives the average without
those strips. That is a printing fault (blocked nozzles, a printhead
section), not a profile fault: clean the head, print the same check chart
again, measure it and upload the new export.

## Profile proof (printed through the profile)

The check chart tests how well the profile *describes* the printer: its
patches are plain device values. The profile proof tests what you get when
you *use* it. Colorimeter jobs, once the profile is built: "Make profile
proof" on the job page. The targets are the 24 ColorChecker colors, 16
extra neutrals, saturated, pastel and dark colors, 20 colors from inside the
printer's own gamut, and your spot colors. Each is converted to device values
the way a RIP or Photoshop does it (the profile's B2A table, relative
colorimetric, `xicclu -fb`), printed with no color management (strips L, M,
…), measured, and compared with the color that was asked for (ΔE2000).
Colors the printer can't reach (the closest printable color is more than 1
ΔE away) are listed as out of gamut and kept out of the main average.
The colorimeter reads absolute color, but the proof is rendered relative
colorimetric (the paper is white), so readings are converted to
paper-relative first (Bradford, from the profile's media white, as
ArgyllCMS does). The page also compares the proof's paper with the
profile's paper and warns when they differ by more than 2 ΔE. The
result also gives the print's distance from what the profile expected for
the values sent, and warns when errors cluster in one printed strip. Files
go to `08_proof/`.

### With and without the profile in the RIP (Lab / sRGB proof)

The profile proof is already converted to CMYK, so it prints the same
whether the RIP has a profile set or not. "Make Lab/sRGB proof" makes the
same chart (same layout and labels, so the same measuring order) with the
colors themselves in it: a PDF in PDF's own Lab color space (D50) with the
exact targets, and an sRGB PDF (sRGB profile embedded) for RIPs that don't take Lab; colors outside
sRGB are clipped and judged against the clipped color. Print one of them
through the RIP twice, once with the job's profile as output profile and
once without (the RIP's default), both relative colorimetric, measure both
and upload each export. The page shows the scores side by side and, per
color, how much closer the profile gets. Files go to `08_proof/rip/`.

## Print with the profile (convert artwork)

Some printer drivers can't use an ICC profile: the AstroNova OPX driver
only takes its own `.amp` media profiles and ignores an ICC set in Windows.
The profile still works when the file is converted before it reaches the
driver and printed exactly like the chart (same program, same driver
media profile, quality and color settings): the profile describes that
whole path. "Print with the profile" on the job page (or
`python -m icc_profiler print-artwork --job NAME --input FILE [--dpi 600]
[--keep-cmyk]`) converts a PDF, TIFF, JPEG or PNG to a PDF in the
printer's own colors, relative colorimetric with no black point
compensation, like the profile proof:

- images with LittleCMS, from their embedded profile (sRGB without one);
- PDFs with Ghostscript (needs Ghostscript installed), rendered at the
  chosen resolution; RGB, Lab and ICC-based colors from their own profile,
  plain CMYK from Ghostscript's default press CMYK, or kept as it is with
  "already made for this printer".

The result has plain DeviceCMYK pages with no profile in them, exactly like
the chart's PDF. Files go to `09_print/`.

## Spot colors (Pantone and other named colors)

Colorimeter jobs: "Spot colors" on the job page. Colors can be added before
the chart is printed; their recipes are looked up as soon as the profile is
built. Add colors by uploading a colorimeter export of your swatch book
(with the names listed in measuring order if the software calls them
Sample1, Sample2, …) or by typing `name; L; a; b` in D50/2°. Each color gets
a CMYK recipe looked up backwards in the profile (`xicclu -fif`, relative
colorimetric, respecting the ink limits) and an expected ΔE2000; above 1 the
color is outside the printer's gamut and the recipe is the closest it can
print. Then make a proof sheet (strips S, T, …), print and measure it, and
"Correct the recipes that missed" adds each color's measured error to its
next lookup. Recipes download as CSV. Files go to `07_spot/`.

The recipes only help where the spot color is typed in as CMYK. To make
the profile itself accurate around these colors (for anything printed
through the driver, RIP or Photoshop), "Add these readings to the profile"
appends the proof readings to the chart's as extra patches
(`04_measurements/<job>_extra.ti3`), rebuilds the profile from both
(`<job>_plus.ti3`; the chart's own `.ti3` is unchanged) and keeps the
previous `.icc` as `<job>.before-<time>.icc`. Only use a proof printed
exactly like the chart, with color management off. "Take them out and
rebuild" renames the extra file and rebuilds from the chart alone.

## Limitations (read before trusting a profile)

- **Scanner path**: a flatbed/consumer scanner is not a colorimetric
  instrument. Its own color response must be corrected using the physical
  IT8 reference scan, and that scan plus the test-chart scan **must use
  identical scanner settings** (resolution, color mode, no auto-levels/
  auto-color, ideally the same session). Drift between the two degrades
  everything downstream. Even corrected, expect a lower accuracy ceiling
  than a real spectrophotometer.
- **Colorimeter CSV path**: meaningfully more accurate, and skips the IT8
  target entirely, but is NOT driven automatically by ArgyllCMS (checked
  directly against argyllcms.com's instrument list) — every patch is
  measured and named by hand, matched against the strip/row label
  ArgyllCMS actually prints next to each patch (e.g. "A14" — confirmed
  visually against real chart output), not any internal patch name. A
  mis-typed/misordered patch name will be caught at import (every printed
  label must have a matching, uniquely-named reading) but a *wrong* reading
  under a *correct* name will not be.
- Custom target colors are genuinely measured as chart patches (not just
  checked afterward), but aren't exempt from either method's accuracy
  ceiling.
- `verify` (`profcheck`) checks fit against the profile's own training
  data, not independent accuracy. For that, use the check chart (below).
- The full command pipeline (`targen` → `printtarg` → `scanin` →
  `colprof` → `profcheck`, both measurement paths) was validated end to
  end against a real installed ArgyllCMS 3.1.0 using synthetic data —
  see comments in `icc_profiler/stages.py` for specifics confirmed along
  the way (e.g. `targen`'s real `-d` device-class codes, `printtarg`
  needing `-s`/`-t<dpi>` to produce a usable `.cht`/TIFF at all, `scanin`'s
  `-O` output-redirect only working in some modes, and the real
  `profcheck` summary-line format). What that synthetic testing could
  *not* validate is real-world accuracy or behavior with an actual
  printer/scanner/colorimeter — the first real run should still be treated
  as a shakedown.
- The colorimeter CSV column layout (`measurement.colorimeter_csv.column_map`)
  is a guess until checked against a real export file from your device.
