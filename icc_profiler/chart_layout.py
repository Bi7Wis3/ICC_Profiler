"""Lay printtarg's chart out nicely on the sheet.

printtarg packs the patches into the top-left corner of the page and fills
each strip as far down the page as it fits, so a strip ends up with e.g. 28
patches, and the patches touch each other. This module:

1. picks a page size for printtarg (a custom "WxH" size) so each strip holds
   a multiple of ChartConfig.strip_multiple patches (25 rather than 28) and
   the page is no bigger than the chart, found by asking printtarg itself
   for layouts at a low resolution (`fit_page`);
2. replaces printtarg's big row numbers next to the first strip with
   small ones (`relabel_rows`), and paints a white line of ChartConfig.patch_border_mm between neighbouring
   patches, inside each patch box of the .cht (`finish_pages`); and
3. puts the result in the middle of the real sheet, so the printable TIFF
   (and the PDF made from it) is exactly the paper size with the chart
   centered on it (`finish_pages`).

The .cht keeps describing printtarg's own page. scanin finds a chart
anywhere in a scan, so centering on a bigger sheet doesn't change what it
reads, and it only samples the middle of each box (BOX_SHRINK, 2.1 mm for
SS charts), well inside the white line.
"""
from __future__ import annotations

import re
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

# printtarg -p names (printtarg 3.1.0 usage text), in mm.
PAGE_SIZES = {
    "A4": (210.0, 297.0),
    "A4R": (297.0, 210.0),
    "A3": (297.0, 420.0),
    "A2": (420.0, 594.0),
    "LETTER": (215.9, 279.4),
    "LETTERR": (279.4, 215.9),
    "LEGAL": (215.9, 355.6),
    "4X6": (101.6, 152.4),
    "11X17": (279.4, 431.8),
}
DEFAULT_MARGIN_MM = 6.0  # printtarg -m default
ROW_LABEL_MM = 4.0  # font size of the row numbers (printtarg's are about twice that)
SEARCH_DPI = 20  # layout probes only; the layout doesn't depend on the resolution

# One probe: (page width, page height) -> (steps per strip, pages, strips per page)
Probe = Callable[[float, float], "Layout | None"]


class Layout(tuple):
    """(steps_in_pass, page_count, passes) as printtarg reported them."""

    @property
    def steps(self) -> int:
        return self[0]


def page_size_mm(spec: str) -> tuple[float, float] | None:
    spec = spec.strip()
    if spec.upper() in PAGE_SIZES:
        return PAGE_SIZES[spec.upper()]
    m = re.fullmatch(r"(\d+(?:\.\d+)?)[xX](\d+(?:\.\d+)?)", spec)
    return (float(m.group(1)), float(m.group(2))) if m else None


def margin_mm(args: list[str]) -> tuple[float, bool]:
    """printtarg page margin from its arguments: (mm, included in the TIFF)."""
    margin, in_tiff = DEFAULT_MARGIN_MM, False
    for i, a in enumerate(args):
        if a[:2] in ("-m", "-M"):
            value = a[2:] or (args[i + 1] if i + 1 < len(args) else "")
            try:
                margin, in_tiff = float(value), a[1] == "M"
            except ValueError:
                pass
    return margin, in_tiff


def read_layout(basename: Path) -> Layout | None:
    """What printtarg made of <basename>: from its .ti2 and page files."""
    ti2 = basename.with_suffix(".ti2")
    if not ti2.is_file():
        return None
    text = ti2.read_text(errors="replace")
    steps = re.search(r'^STEPS_IN_PASS\s+"(\d+)"', text, re.M)
    passes = re.search(r'^PASSES_IN_STRIPS2\s+"([^"]*)"', text, re.M)
    if not steps:
        return None
    return Layout((int(steps.group(1)), len(page_files(basename, ".tif")), passes.group(1) if passes else ""))


def page_files(basename: Path, suffix: str) -> list[Path]:
    """printtarg's output pages: <base><suffix>, or <base>_01<suffix>, ..."""
    single = basename.with_suffix(suffix)
    if single.is_file():
        return [single]
    return sorted(basename.parent.glob(f"{basename.name}_[0-9][0-9]{suffix}"))


def make_probe(basename: Path, argv_for: Callable[[str, Path, int], list[str]], run) -> tuple[Probe, Callable[[], None]]:
    """A probe that runs printtarg on a copy of <basename>.ti1 in a scratch
    folder, so the job's own chart files are only written by the final run.
    argv_for(page_spec, base, dpi) builds the printtarg command line."""
    tmp = Path(tempfile.mkdtemp(prefix="icc_layout_"))
    base = tmp / "layout"
    shutil.copyfile(basename.with_suffix(".ti1"), base.with_suffix(".ti1"))
    cache: dict[tuple[float, float], Layout | None] = {}

    def probe(w: float, h: float) -> Layout | None:
        key = (round(w, 1), round(h, 1))
        if key not in cache:
            for old in tmp.iterdir():
                if old.suffix != ".ti1":
                    old.unlink()
            try:
                run(argv_for(f"{key[0]:g}x{key[1]:g}", base, SEARCH_DPI), log_file=None, cwd=tmp)
                cache[key] = read_layout(base)
            except Exception:  # noqa: BLE001 - a page printtarg refuses is just "doesn't fit"
                cache[key] = None
        return cache[key]

    return probe, lambda: shutil.rmtree(tmp, ignore_errors=True)


def _min_fitting(lo: float, hi: float, ok: Callable[[float], bool]) -> float:
    """Smallest whole mm in [lo, hi] for which ok() holds, given ok(hi) and
    that ok() never turns false again as the value grows."""
    lo, hi = int(lo), int(hi)
    while lo < hi:
        mid = (lo + hi) // 2
        if ok(mid):
            hi = mid
        else:
            lo = mid + 1
    return float(hi)


def fit_page(sheet: tuple[float, float], current: Layout, multiple: int, probe: Probe) -> tuple[float, float] | None:
    """The smallest page (w, h), at most the sheet, on which printtarg lays
    the chart out with a multiple of `multiple` patches per strip (rounded
    down from what fits on the sheet) and the same number of pages. None if
    printtarg's layout can't be steered that way."""
    w0, h0 = sheet
    steps = current.steps
    target = steps - steps % multiple if multiple > 1 and steps > multiple else steps

    def height_ok(h: float) -> bool:
        lay = probe(w0, h)
        return lay is not None and lay.steps >= target

    h = _min_fitting(40, h0, height_ok)
    lay = probe(w0, h)
    if lay is None or lay.steps != target:
        return None

    def width_ok(w: float) -> bool:
        return probe(w, h) == lay

    w = _min_fitting(40, w0, width_ok)
    return (w, h) if probe(w, h) == lay else None


def finish_pages(basename: Path, sheet: tuple[float, float], margin: float, margin_in_tiff: bool,
                 border_mm: float, center: bool) -> None:
    """Small row numbers, white lines between patches, then each page TIFF
    centered on the sheet."""
    tifs = page_files(basename, ".tif")
    chts = page_files(basename, ".cht")
    for i, tif in enumerate(tifs):
        cht = chts[i] if i < len(chts) else None
        with Image.open(tif) as im:
            im.load()
            dpi = im.info.get("dpi", (300, 300))
            img = im.copy()
        if img.mode not in ("CMYK", "RGB", "L"):
            continue  # 16 bit or N-channel output: leave printtarg's page as it is
        white = {"CMYK": (0, 0, 0, 0), "RGB": (255, 255, 255), "L": 255}[img.mode]
        px_per_mm = dpi[0] / 25.4
        offset = 0.0 if margin_in_tiff else margin
        if cht is not None:
            relabel_rows(img, cht, offset, px_per_mm)
        if border_mm > 0 and cht is not None:
            ring = max(1, round(border_mm / 2 * px_per_mm))
            draw = ImageDraw.Draw(img)
            for x, y, bw, bh in sample_boxes(cht):
                x0 = round((x - offset) * px_per_mm)
                y0 = round((y - offset) * px_per_mm)
                x1 = round((x + bw - offset) * px_per_mm) - 1
                y1 = round((y + bh - offset) * px_per_mm) - 1
                draw.rectangle([x0, y0, x1, y1], outline=white, width=ring)
        if center:
            cw, ch = round(sheet[0] * px_per_mm), round(sheet[1] * px_per_mm)
            if cw >= img.width and ch >= img.height:
                canvas = Image.new(img.mode, (cw, ch), white)
                canvas.paste(img, ((cw - img.width) // 2, (ch - img.height) // 2))
                img = canvas
        img.save(tif, dpi=dpi, compression="tiff_lzw")


def _ink(mode: str):
    return {"CMYK": (0, 0, 0, 255), "RGB": (0, 0, 0), "L": 0}[mode]


def relabel_rows(img: Image.Image, cht: Path, offset: float, px_per_mm: float) -> None:
    """Swap printtarg's row numbers (left of the first strip, big enough to
    run under its patches) for small ones. printtarg has no font size
    option. The bottom-left corner mark sits among the old numbers, so it's
    redrawn as a mirror image of the top-left one, which they don't reach."""
    white = {"CMYK": (0, 0, 0, 0), "RGB": (255, 255, 255), "L": 255}[img.mode]
    labeled = [b for b in labeled_boxes(cht) if re.fullmatch(r"[A-Za-z]+\d+", b[0])]
    if not labeled:
        return
    left = min(b[1] for b in labeled)
    first = sorted((b for b in labeled if abs(b[1] - left) < 0.01), key=lambda b: b[2])
    if not first:
        return

    def px(mm: float) -> int:
        return round((mm - offset) * px_per_mm)

    top = first[0][2]
    bottom = first[-1][2] + first[-1][4]
    # Keep the top-left corner mark (above the numbers) to put back later.
    fid = fiducials(cht)
    mark = None
    if fid:
        (fx, fy), (_, fby) = fid[0], fid[3]
        size = 6.0  # the mark's arms are about 5 mm
        box_top = (px(fx - 1), px(fy - 1), px(fx + size), px(fy + size))
        if box_top[3] <= px(top):
            mark = img.crop(box_top).transpose(Image.Transpose.FLIP_TOP_BOTTOM)
            mark_at = (px(fx - 1), px(fby + 1) - mark.height)
    draw = ImageDraw.Draw(img)
    draw.rectangle([0, px(top), px(left) - 1, px(bottom)], fill=white)
    if mark is not None and px(fby + 1) > px(top):
        img.paste(mark, mark_at)
    font_px = max(6, round(ROW_LABEL_MM * px_per_mm))
    try:
        font = ImageFont.load_default(size=font_px)
    except Exception:  # noqa: BLE001 - no FreeType: Pillow's small bitmap font
        font = ImageFont.load_default()
    gap = round(1.0 * px_per_mm)
    for loc, x, y, w, h in first:
        row = re.sub(r"^[A-Za-z]+", "", loc)
        draw.text((px(left) - gap, px(y + h / 2)), row, fill=_ink(img.mode), font=font, anchor="rm")


def labeled_boxes(cht: Path) -> list[tuple[str, float, float, float, float]]:
    """(label, x, y, w, h) in mm of every patch box in a .cht."""
    boxes = []
    for line in cht.read_text(errors="replace").splitlines():
        parts = line.split()
        if len(parts) == 11 and parts[0] in ("X", "Y"):
            w, h, x, y = (float(v) for v in parts[5:9])
            boxes.append((parts[1], x, y, w, h))
    return boxes


def fiducials(cht: Path) -> list[tuple[float, float]] | None:
    """The four corner marks of a .cht ("F _ _ x1 y1 ... x4 y4"): top-left,
    top-right, bottom-right, bottom-left."""
    for line in cht.read_text(errors="replace").splitlines():
        parts = line.split()
        if len(parts) == 11 and parts[0] == "F":
            v = [float(p) for p in parts[3:]]
            return [(v[0], v[1]), (v[2], v[3]), (v[4], v[5]), (v[6], v[7])]
    return None


def sample_boxes(cht: Path) -> list[tuple[float, float, float, float]]:
    """(x, y, w, h) in mm of every patch box ("X"/"Y" lines) in a .cht."""
    boxes = []
    for line in cht.read_text(errors="replace").splitlines():
        parts = line.split()
        if len(parts) == 11 and parts[0] in ("X", "Y"):
            w, h, x, y = (float(v) for v in parts[5:9])
            boxes.append((x, y, w, h))
    return boxes
