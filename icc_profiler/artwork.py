"""Print artwork with the profile: convert it to the printer's CMYK here.

Some printer drivers can't use an ICC profile (the AstroNova OPX driver only
takes its own .amp media profiles). The profile still works when the file is
converted *before* it reaches the driver and printed exactly like the chart:
the profile describes that whole path. This does the conversion the way the
profile proof does it -- relative colorimetric, no black point compensation
-- and writes a CMYK PDF built the same way as the chart's PDF.

    images (TIFF, JPEG, PNG)  LittleCMS, from the image's embedded profile
                              (sRGB when it has none)
    PDF                       Ghostscript renders every page at the chosen
                              resolution straight into the profile's CMYK
                              (RGB, Lab, ICC-based colors all converted)

CMYK in the source: by default it's converted from its embedded profile (a
PDF's plain CMYK from Ghostscript's default press CMYK). "Already made for
this printer" keeps it as it is.

Files go to 09_print/: <name>_<job>.pdf, and <name>_<job>.json with what it
was made with (which profile, settings).
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import shutil
import tempfile
from datetime import datetime
from pathlib import Path

import img2pdf
from PIL import Image, ImageCms

from icc_profiler import argyll_tools, joblock, stages
from icc_profiler.config import JobConfig
from icc_profiler.errors import PipelineError

IMAGE_SUFFIXES = {".tif", ".tiff", ".jpg", ".jpeg", ".png"}
PDF_SUFFIXES = {".pdf"}
RESOLUTIONS = (300, 600, 720, 1200)
# The printer's color space (the job's chart): Pillow mode, Ghostscript device.
OUTPUT = {"CMYK": ("CMYK", "tiff32nc"), "RGB": ("RGB", "tiff24nc"), "GRAY": ("L", "tiffgray")}
DEFAULT_DPI = 600

# Pillow can't open bigger images by default; artwork at 600 dpi on a large
# sheet is that big legitimately.
Image.MAX_IMAGE_PIXELS = 1_000_000_000


def print_dir(job_dir: Path) -> Path:
    return job_dir / "09_print"


def _fingerprint(path: Path) -> str | None:
    if not path.is_file():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def _safe_stem(filename: str) -> str:
    stem = Path(filename).stem
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._") or "artwork"
    return stem[:80]


def find_ghostscript() -> str | None:
    """gs on PATH, or the newest Ghostscript in Program Files on Windows."""
    for name in ("gswin64c", "gswin32c", "gs"):
        found = shutil.which(name)
        if found:
            return found
    candidates = []
    for root in (Path("C:/Program Files/gs"), Path("C:/Program Files (x86)/gs"), Path("/mnt/c/Program Files/gs")):
        if root.is_dir():
            candidates += list(root.glob("gs*/bin/gswin64c.exe")) + list(root.glob("gs*/bin/gswin32c.exe"))

    def version(p: Path) -> tuple:
        return tuple(int(v) for v in re.findall(r"\d+", p.parent.parent.name)) or (0,)

    return str(max(candidates, key=version)) if candidates else None


# -- images --------------------------------------------------------------------------


def _flatten(img: Image.Image) -> Image.Image:
    """8-bit RGB or CMYK, transparency on white, keeping the embedded profile."""
    icc = img.info.get("icc_profile")
    if img.mode in ("RGBA", "LA", "P", "PA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        out = Image.new("RGB", rgba.size, (255, 255, 255))
        out.paste(rgba, mask=rgba.getchannel("A"))
        img = out
    elif img.mode == "LAB":
        raise PipelineError("Lab images aren't supported; save the image as RGB (or put it in a PDF).")
    elif img.mode not in ("RGB", "CMYK"):
        img = img.convert("RGB")
    if icc:
        img.info["icc_profile"] = icc
    return img


def _icc_colorspace(data: bytes) -> str:
    return data[16:20].decode("ascii", "replace").strip()


def _output(config: JobConfig) -> tuple[str, str]:
    if config.chart.colorspace not in OUTPUT:
        raise PipelineError(f"Can't print artwork for a {config.chart.colorspace} printer.")
    return OUTPUT[config.chart.colorspace]


def _convert_image(config: JobConfig, icc: Path, source: Path, work: Path, keep_cmyk: bool, log: Path) -> tuple[list[Path], str]:
    """One TIFF in the printer's colors from an image file, and a note on what it was converted from."""
    with Image.open(source) as im:
        im.load()
        dpi = im.info.get("dpi") or (DEFAULT_DPI, DEFAULT_DPI)
        embedded = im.info.get("icc_profile")
        img = _flatten(im.copy())
    dpi = (float(dpi[0]) or DEFAULT_DPI, float(dpi[1]) or DEFAULT_DPI)
    out = work / "page_001.tif"
    out_mode = _output(config)[0]
    if img.mode == "CMYK" and keep_cmyk and out_mode == "CMYK":
        img.save(out, dpi=dpi, compression="tiff_lzw")
        return [out], "CMYK kept as it is (already made for this printer)"

    wanted = "CMYK" if img.mode == "CMYK" else "RGB"
    if embedded and _icc_colorspace(embedded) == wanted:
        src_profile = ImageCms.ImageCmsProfile(io.BytesIO(embedded))
        note = f"converted from the image's embedded {wanted} profile"
    elif img.mode == "CMYK":
        raise PipelineError(
            "This CMYK image has no color profile in it, so its colors are unknown. Embed the profile it was "
            "made for, or tick 'CMYK in the file is already made for this printer'."
        )
    else:
        src_profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB"))
        note = "converted from sRGB (the image has no profile)"
    # LittleCMS, like Ghostscript for PDFs (ArgyllCMS's cctiff can't read
    # the ICC v4 profiles many images carry). Relative colorimetric, no
    # black point compensation (flags=0): the profile's own B2A table.
    try:
        transform = ImageCms.buildTransform(
            src_profile, ImageCms.ImageCmsProfile(str(icc)), img.mode, out_mode,
            renderingIntent=ImageCms.Intent.RELATIVE_COLORIMETRIC, flags=0,
        )
        converted = ImageCms.applyTransform(img, transform)
    except ImageCms.PyCMSError as exc:
        raise PipelineError(f"Couldn't convert with these profiles: {exc}") from exc
    converted.info.pop("icc_profile", None)
    converted.save(out, dpi=dpi, compression="tiff_lzw")
    return [out], note


# -- PDF -----------------------------------------------------------------------------


def _convert_pdf(config: JobConfig, icc: Path, source: Path, work: Path, dpi: int, keep_cmyk: bool, log: Path) -> tuple[list[Path], str]:
    gs = find_ghostscript()
    if not gs:
        raise PipelineError(
            "Converting a PDF needs Ghostscript, which isn't installed. Install it from ghostscript.com "
            "(the free GPL/AGPL download), or upload the artwork as a TIFF, JPEG or PNG image."
        )
    argv = [
        gs, "-q", "-dSAFER", "-dBATCH", "-dNOPAUSE",
        f"-sDEVICE={_output(config)[1]}", f"-r{dpi}",
        f"-sOutputICCProfile={icc}",
        "-dRenderIntent=1",  # relative colorimetric, for text, graphics and images alike
        "-dBlackPtComp=0",
        "-dTextAlphaBits=4", "-dGraphicsAlphaBits=4",
        "-sCompression=lzw",
        f"-sOutputFile={work / 'page_%03d.tif'}",
    ]
    if keep_cmyk and _output(config)[0] == "CMYK":
        # Plain CMYK in the file counts as this printer's own: passed through.
        argv.insert(-1, f"-sDefaultCMYKProfile={icc}")
    argv.append(str(source))
    argyll_tools.run(argv, log_file=log, cwd=work, timeout=1800)
    pages = sorted(work.glob("page_*.tif"))
    if not pages:
        raise PipelineError("Ghostscript made no pages from this PDF.")
    note = "PDF rendered into the profile's CMYK"
    note += "; its plain CMYK kept as it is" if keep_cmyk else "; its plain CMYK converted from standard press CMYK"
    return pages, note


# -- actions -------------------------------------------------------------------------


def convert(job_dir: Path, config: JobConfig, data: bytes, filename: str, dpi: int = DEFAULT_DPI,
            keep_cmyk: bool = False) -> Path:
    """Convert an uploaded image or PDF with the job's profile; returns the PDF."""
    icc = stages.icc_path(job_dir, config)
    stages._require_file(icc, "built .icc profile (build the profile first)")
    suffix = Path(filename).suffix.lower()
    if suffix not in IMAGE_SUFFIXES | PDF_SUFFIXES:
        raise PipelineError("Upload a PDF, TIFF, JPEG or PNG file.")
    if not data:
        raise PipelineError("The uploaded file is empty.")
    if dpi not in RESOLUTIONS:
        raise PipelineError(f"Choose a resolution of {', '.join(map(str, RESOLUTIONS))} dpi.")
    out_dir = print_dir(job_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{_safe_stem(filename)}_{config.job_name}"
    log = stages.logs_dir(job_dir) / "print-artwork.log"

    with joblock.job_lock(job_dir), tempfile.TemporaryDirectory(dir=out_dir) as tmp:
        work = Path(tmp)
        source = work / f"source{suffix}"
        source.write_bytes(data)
        if suffix in PDF_SUFFIXES:
            pages, note = _convert_pdf(config, icc, source, work, dpi, keep_cmyk, log)
        else:
            try:
                pages, note = _convert_image(config, icc, source, work, keep_cmyk, log)
            except (OSError, Image.DecompressionBombError) as exc:
                raise PipelineError(f"Can't read this image: {exc}") from exc
        for page in pages:
            with Image.open(page) as im:
                if im.mode != _output(config)[0]:
                    raise PipelineError(f"The conversion gave a {im.mode} image instead of {_output(config)[0]}.")
                tagged = bool(im.info.get("icc_profile"))
                if tagged:
                    im.load()
                    clean, page_dpi = im.copy(), im.info.get("dpi", (dpi, dpi))
            if tagged:
                # Ghostscript tags its pages with the output profile; img2pdf
                # would turn that into ICC-based CMYK, which a PDF viewer
                # color-manages differently from the chart's plain CMYK.
                clean.info.pop("icc_profile", None)
                clean.save(page, dpi=page_dpi, compression="tiff_lzw")
        # Same as the chart's PDF: plain DeviceCMYK pages, no profile in them.
        pdf = out_dir / f"{stem}.pdf"
        pdf.write_bytes(img2pdf.convert(*[str(p) for p in pages]))
        with Image.open(pages[0]) as im:
            size_mm = [round(v / float(d) * 25.4, 1) for v, d in zip(im.size, im.info.get("dpi", (dpi, dpi)))]
        meta = {
            "source": filename,
            "made": datetime.now().isoformat(timespec="seconds"),
            "profile_id": _fingerprint(icc),
            "pages": len(pages),
            "size_mm": size_mm,
            "dpi": dpi if suffix in PDF_SUFFIXES else None,
            "keep_cmyk": keep_cmyk,
            "note": note,
        }
        pdf.with_suffix(".json").write_text(json.dumps(meta, indent=2))
    return pdf


def outputs(job_dir: Path, config: JobConfig) -> list[dict]:
    """The converted files, newest first, with whether they're from the current profile."""
    d = print_dir(job_dir)
    if not d.is_dir():
        return []
    current = _fingerprint(stages.icc_path(job_dir, config))
    out = []
    for pdf in sorted(d.glob("*.pdf"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            meta = json.loads(pdf.with_suffix(".json").read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            meta = {}
        out.append({
            "name": pdf.name,
            "size_kb": round(pdf.stat().st_size / 1024),
            **meta,
            "outdated": bool(meta.get("profile_id")) and meta.get("profile_id") != current,
        })
    return out


def output_path(job_dir: Path, name: str) -> Path | None:
    """A converted PDF by file name (only names that are listed)."""
    d = print_dir(job_dir)
    for pdf in d.glob("*.pdf") if d.is_dir() else []:
        if pdf.name == name:
            return pdf
    return None


def delete(job_dir: Path, name: str) -> None:
    pdf = output_path(job_dir, name)
    if pdf is None:
        raise PipelineError("That file doesn't exist.")
    pdf.unlink()
    pdf.with_suffix(".json").unlink(missing_ok=True)
