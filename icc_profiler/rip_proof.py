"""RIP proof: the profile proof's colors as a Lab and an sRGB image.

The profile proof (profile_proof.py) is already converted to the printer's
device values, so it prints the same with or without a profile in the RIP.
This makes the same chart -- same layout, same patch labels, so the same
measuring order -- but with every patch stored as the color itself:

    <job>_rip_proof_lab.pdf    the patches in PDF's own CIELab color space
                               (D50): the target colors exactly
    <job>_rip_proof_srgb.pdf   the patches in sRGB (ICC profile embedded),
                               for RIPs that don't take Lab; colors outside
                               sRGB are clipped, and their target is the
                               clipped color

(the page images are kept as <job>_rip_proof_<kind>.tif for the previews.)

Print one of them through the RIP twice -- once with this job's profile as
the output profile, once without (the RIP's default) -- relative colorimetric,
measure both, and the page shows each color with and without the profile.

Files live in 08_proof/rip/; the state goes in proof.json under "rip". It
belongs to the profile proof chart it was made from (chart_id): a new
profile proof makes it outdated.
"""
from __future__ import annotations

import statistics
import zlib
from pathlib import Path

import pikepdf
from PIL import Image, ImageCms

from icc_profiler import (
    cgats,
    chart_layout,
    csv_import,
    joblock,
    profile_proof,
    spot_colors,
    stages,
    target_colors,
)
from icc_profiler.color_convert import (
    delta_e_2000,
    lab_absolute_to_relative,
    lab_d50_to_hex,
    lab_d50_to_srgb,
    lab_with_bpc,
    srgb_to_lab_d50,
)
from icc_profiler.config import JobConfig
from icc_profiler.errors import PipelineError

KINDS = {"lab": "Lab PDF", "srgb": "sRGB PDF"}
RUNS = {"with": "with the profile", "without": "without a profile"}


def rip_dir(job_dir: Path) -> Path:
    return profile_proof.proof_dir(job_dir) / "rip"


def file_path(job_dir: Path, config: JobConfig, kind: str, page: int = 0, pages: int = 1) -> Path:
    suffix = f"_{page + 1:02d}" if pages > 1 else ""
    return rip_dir(job_dir) / f"{config.job_name}_rip_proof_{kind}{suffix}.tif"


def pdf_path(job_dir: Path, config: JobConfig, kind: str) -> Path:
    return rip_dir(job_dir) / f"{config.job_name}_rip_proof_{kind}.pdf"


def write_pdf(pages: list[tuple[Image.Image, tuple[float, float]]], dest: Path, kind: str) -> None:
    """One page per image at its own size (from its dpi), the image in the
    PDF color space that says what its colors are: /Lab (D50) for "lab",
    ICC-based sRGB for "srgb". A RIP converts either to the printer's ink
    with whatever output profile it is set to -- or its default."""
    pdf = pikepdf.Pdf.new()
    if kind == "lab":
        cs = pikepdf.Array([
            pikepdf.Name.Lab,
            pikepdf.Dictionary(WhitePoint=[0.9642, 1.0, 0.8249], Range=[-128, 127, -128, 127]),
        ])
        decode = [0, 100, -128, 127, -128, 127]
    else:
        icc = pikepdf.Stream(pdf, ImageCms.ImageCmsProfile(_srgb_profile()).tobytes())
        icc.N = 3
        icc.Alternate = pikepdf.Name.DeviceRGB
        cs = pikepdf.Array([pikepdf.Name.ICCBased, icc])
        decode = None
    for img, dpi in pages:
        w, h = round(img.width * 72 / float(dpi[0]), 4), round(img.height * 72 / float(dpi[1]), 4)
        # Pillow's LAB bytes hold a/b signed; PDF's Decode wants them offset
        # by 128, which is how Pillow keeps the bands themselves.
        raw = Image.merge("RGB", img.split()).tobytes() if img.mode == "LAB" else img.tobytes()
        xobj = pikepdf.Stream(pdf, zlib.compress(raw, 6))
        xobj.Type = pikepdf.Name.XObject
        xobj.Subtype = pikepdf.Name.Image
        xobj.Width, xobj.Height = img.width, img.height
        xobj.ColorSpace = cs
        xobj.BitsPerComponent = 8
        xobj.Filter = pikepdf.Name.FlateDecode
        xobj.Interpolate = False
        if decode:
            xobj.Decode = decode
        page = pdf.add_blank_page(page_size=(w, h))
        page.Resources = pikepdf.Dictionary(XObject=pikepdf.Dictionary(Im0=xobj))
        page.Contents = pdf.make_stream(f"q {w:.4f} 0 0 {h:.4f} 0 0 cm /Im0 Do Q".encode())
    pdf.save(dest)


def files(job_dir: Path, kind: str) -> list[Path]:
    d = rip_dir(job_dir)
    return sorted(d.glob(f"*_rip_proof_{kind}*.tif")) if d.is_dir() else []


# -- color encoding ---------------------------------------------------------------


def _lab_profile():
    return ImageCms.createProfile("LAB", 5000)


def _srgb_profile():
    return ImageCms.createProfile("sRGB")


def _encode_lab(lab) -> tuple[int, int, int]:
    """Pillow's LAB pixel: L 0..255 for 0..100, a/b offset by 128 (stored
    signed in the TIFF)."""
    L, a, b = lab
    clamp = lambda v, lo, hi: max(lo, min(hi, round(v)))  # noqa: E731
    return clamp(L * 255 / 100, 0, 255), clamp(a, -128, 127) + 128, clamp(b, -128, 127) + 128


def _decode_lab(px) -> list[float]:
    return [round(px[0] * 100 / 255, 2), float(px[1] - 128), float(px[2] - 128)]


def encode_targets(targets: list[list[float]]) -> dict[str, tuple[list, list]]:
    """Each target Lab (D50) as stored in each file, and the Lab that pixel
    stands for (8 bits per channel round it a little; sRGB clips what's
    outside it): {kind: ([pixel], [Lab])}."""
    lab_px = [_encode_lab(t) for t in targets]
    srgb_px = [lab_d50_to_srgb(*t) for t in targets]
    return {
        "lab": (lab_px, [_decode_lab(p) for p in lab_px]),
        "srgb": (srgb_px, [[round(v, 2) for v in srgb_to_lab_d50(*p)] for p in srgb_px]),
    }


# -- finding the patches on the proof page -----------------------------------------


def _white(mode: str):
    return {"CMYK": (0, 0, 0, 0), "RGB": (255, 255, 255), "L": 255}[mode]


def find_patches(img: Image.Image, cht: Path) -> dict[str, tuple[int, int, int, int]]:
    """Pixel rectangle (x0, y0, x1, y1, inclusive) of each patch's solid
    color on a finished proof page, by label. The page was padded onto the
    sheet after printtarg drew it, so the offset comes from the corner
    marks; then each patch's edges are found by walking out from its center
    to where the white line around it starts."""
    fid = chart_layout.fiducials(cht)
    if not fid:
        raise PipelineError("The proof page has no corner marks to find the patches by. Make the profile proof again.")
    probe = img if img.mode == "CMYK" else Image.eval(img, lambda v: 255 - v)
    bbox = probe.getbbox()
    if not bbox:
        raise PipelineError("The proof page is empty. Make the profile proof again.")
    ppm = img.info.get("dpi", (300, 300))[0] / 25.4
    # The marks' lines have a width, so the left and right estimates differ
    # by about that much; their average is close to the true offset.
    dx = (bbox[0] - fid[0][0] * ppm + bbox[2] - fid[2][0] * ppm) / 2
    dy = (bbox[1] - fid[0][1] * ppm + bbox[3] - fid[2][1] * ppm) / 2
    pix = img.load()
    w, h = img.size
    out = {}
    for label, x, y, bw, bh in chart_layout.labeled_boxes(cht):
        cx, cy = round((x + bw / 2) * ppm + dx), round((y + bh / 2) * ppm + dy)
        if not (0 <= cx < w and 0 <= cy < h):
            raise PipelineError(f"Patch {label} is off the proof page. Make the profile proof again.")
        c = pix[cx, cy]
        x0 = cx
        while x0 > 0 and pix[x0 - 1, cy] == c:
            x0 -= 1
        x1 = cx
        while x1 < w - 1 and pix[x1 + 1, cy] == c:
            x1 += 1
        y0 = cy
        while y0 > 0 and pix[cx, y0 - 1] == c:
            y0 -= 1
        y1 = cy
        while y1 < h - 1 and pix[cx, y1 + 1] == c:
            y1 += 1
        out[label] = (x0, y0, x1, y1)
    return out


def _check_colors(img: Image.Image, rects: dict, device_by_loc: dict[str, list[float]]) -> None:
    """Each found patch must have the color the chart says it has; anything
    else means the patches were not found where they are."""
    pix = img.load()
    for label, (x0, y0, x1, y1) in rects.items():
        want = device_by_loc.get(label)
        if want is None:
            continue
        got = pix[(x0 + x1) // 2, (y0 + y1) // 2]
        got = got if isinstance(got, tuple) else (got,)
        if len(got) != len(want) or any(abs(g - v * 2.55) > 3 for g, v in zip(got, want)):
            raise PipelineError(f"Couldn't find patch {label} on the proof page. Make the profile proof again.")
    # Each must be a whole patch, not a sliver between two lines.
    sizes = sorted((x1 - x0) * (y1 - y0) for x0, y0, x1, y1 in rects.values())
    if sizes and sizes[0] < sizes[len(sizes) // 2] / 4:
        raise PipelineError("Couldn't find every patch on the proof page. Make the profile proof again.")


# -- black point compensation ------------------------------------------------------
#
# Acrobat and Photoshop turn on black point compensation by default. It maps
# black (L*0) to the darkest the printer can make and lifts everything else
# in proportion -- up to 10+ L* in the darks of a board that only reaches
# L*35. That's no profile error, but it isn't what the targets ask for; the
# result shows both, and says when the print matches BPC better.


def profile_black(job_dir: Path, config: JobConfig) -> list[float]:
    """The darkest color the profile prints (relative): where L*0 goes."""
    icc = stages.icc_path(job_dir, config)
    stages._require_file(icc, "built .icc profile")
    log = stages.logs_dir(job_dir) / "profile-proof.log"
    device = spot_colors._lookup(config, icc, ["-fb", "-ir", "-pl"], [[0.0, 0.0, 0.0]], log)
    return [round(v, 2) for v in spot_colors._lookup(config, icc, ["-ff", "-ir", "-pl"], device, log)[0]]


BPC_MARGIN = 0.3  # how much better the BPC fit must be before the page says so


# -- actions ------------------------------------------------------------------------


def make(job_dir: Path, config: JobConfig) -> int:
    """The Lab and sRGB versions of the current profile proof. Returns the
    number of colors."""
    pst = profile_proof.status(job_dir, config)
    if not pst["has_chart"]:
        raise PipelineError("Make the profile proof first; the Lab/sRGB proof is the same chart.")
    st = profile_proof._load(job_dir)
    base = profile_proof.basename(job_dir, config)
    tifs = chart_layout.page_files(base, ".tif")
    chts = chart_layout.page_files(base, ".cht")
    if not tifs or len(tifs) != len(chts):
        raise PipelineError("The profile proof's page files are missing. Make the profile proof again.")
    ti2 = cgats.read(profile_proof.ti2_path(job_dir, config))
    fields = target_colors.FIELD_NAMES.get(config.chart.colorspace, [])
    id_by_loc = {loc: sid for sid, loc in profile_proof.locs_by_id(job_dir, config).items()}
    device_by_loc = {}
    if config.chart.colorspace in ("CMYK", "RGB") and all(f in ti2.fields for f in fields):
        device_by_loc = {r["SAMPLE_LOC"].strip('"'): [float(r[f]) for f in fields] for r in ti2.rows}

    ids = list(st["patches"])
    encoded = encode_targets([st["patches"][i]["target"] for i in ids])

    with joblock.job_lock(job_dir):
        d = rip_dir(job_dir)
        d.mkdir(parents=True, exist_ok=True)
        for kind in KINDS:
            for old in files(job_dir, kind):
                old.unlink()
            pdf_path(job_dir, config, kind).unlink(missing_ok=True)
        out_pages: dict[str, list] = {kind: [] for kind in KINDS}
        for n, (tif, cht) in enumerate(zip(tifs, chts)):
            with Image.open(tif) as im:
                im.load()
                page = im.copy()
                dpi = im.info.get("dpi", (300, 300))
            if page.mode not in ("CMYK", "RGB", "L"):
                raise PipelineError(f"Can't read the proof page ({page.mode} image). Make the profile proof again.")
            page.info["dpi"] = dpi
            rects = {loc: r for loc, r in find_patches(page, cht).items() if id_by_loc.get(loc) in st["patches"]}
            if device_by_loc:
                _check_colors(page, rects, device_by_loc)
            # Text and marks: a plain conversion is fine, only the patches matter.
            rgb = page.convert("RGB")
            lab = ImageCms.applyTransform(
                rgb, ImageCms.buildTransform(_srgb_profile(), _lab_profile(), "RGB", "LAB")
            )
            for label, (x0, y0, x1, y1) in rects.items():
                sid = id_by_loc.get(label)
                i = ids.index(sid)  # (paper white isn't in rects: it's white already)
                lab_px, rgb_px = encoded["lab"][0][i], tuple(encoded["srgb"][0][i])
                lab.paste(lab_px, (x0, y0, x1 + 1, y1 + 1))
                rgb.paste(rgb_px, (x0, y0, x1 + 1, y1 + 1))
            lab.info.pop("icc_profile", None)  # CIELab TIFF: the color space says it all
            lab.save(file_path(job_dir, config, "lab", n, len(tifs)), dpi=dpi, compression="tiff_lzw")
            rgb.save(
                file_path(job_dir, config, "srgb", n, len(tifs)), dpi=dpi, compression="tiff_lzw",
                icc_profile=ImageCms.ImageCmsProfile(_srgb_profile()).tobytes(),
            )
            out_pages["lab"].append((lab, dpi))
            out_pages["srgb"].append((rgb, dpi))
        for kind, pages in out_pages.items():
            write_pdf(pages, pdf_path(job_dir, config, kind), kind)

        st["rip"] = {
            "chart_id": st.get("chart_id"),
            "targets": {kind: {sid: encoded[kind][1][i] for i, sid in enumerate(ids)} for kind in KINDS},
            "runs": {},
        }
        profile_proof._save(job_dir, st)
    return len(ids)


def save_export(job_dir: Path, config: JobConfig, run: str, kind: str, data: bytes, suffix: str) -> None:
    if run not in RUNS or kind not in KINDS:
        raise PipelineError("Choose whether this print was made with or without the profile, and which file.")
    st = profile_proof._load(job_dir)
    rip = st.get("rip")
    if not rip or rip.get("chart_id") != st.get("chart_id") or not pdf_path(job_dir, config, kind).is_file():
        raise PipelineError("Make the Lab/sRGB proof first, then upload the measurements of it.")
    suffix = ".csv" if suffix.lower() == ".txt" else suffix.lower()
    if suffix not in (".csv", ".xlsx"):
        raise PipelineError("Upload a .csv or .xlsx export from the colorimeter software.")
    with joblock.job_lock(job_dir):
        dest = rip_dir(job_dir) / f"rip_{run}_export{suffix}"
        for old in rip_dir(job_dir).glob(f"rip_{run}_export.*"):
            old.unlink()
        dest.write_bytes(data)
        rip["runs"][run] = {"kind": kind, "export": dest.name}
        profile_proof._save(job_dir, st)


def evaluate(job_dir: Path, config: JobConfig, run: str) -> dict:
    """Compare one RIP print with the colors in the file that was printed."""
    st = profile_proof._load(job_dir)
    rip = st.get("rip") or {}
    entry = rip.get("runs", {}).get(run)
    if not entry or rip.get("chart_id") != st.get("chart_id"):
        raise PipelineError(f"Upload the readings of the print {RUNS.get(run, run)} first.")
    targets = rip["targets"][entry["kind"]]
    white = profile_proof.media_white_for(job_dir, config, st)
    if not rip.get("black"):
        rip["black"] = profile_black(job_dir, config)
    black = tuple(rip["black"])
    with joblock.job_lock(job_dir):
        readings, paper = profile_proof.read_export(job_dir, config, rip_dir(job_dir) / entry["export"])
        loc_by_id = profile_proof.locs_by_id(job_dir, config)
        rows = []
        for sid, absolute in readings.items():
            p = st["patches"].get(sid)
            if p is None:
                continue
            lab = lab_absolute_to_relative(tuple(absolute), tuple(white))
            target = targets[sid]
            target_bpc = [round(v, 2) for v in lab_with_bpc(tuple(target), black)]
            rows.append({
                "id": sid,
                "loc": loc_by_id.get(sid, ""),
                "name": p["name"],
                "group": p["group"],
                "out_of_gamut": p["out_of_gamut"],
                "target": target,
                "measured": [round(v, 2) for v in lab],
                "de": round(delta_e_2000(tuple(target), lab), 2),
                "target_bpc": target_bpc,
                "de_bpc": round(delta_e_2000(tuple(target_bpc), lab), 2),
            })
        rows.sort(key=lambda r: csv_import.loc_sort_key(r["loc"]))
        entry["result"] = {"rows": rows, "paper": paper}
        profile_proof._save(job_dir, st)
    return summarize(rows)


def summarize(rows: list[dict]) -> dict:
    def stats(values):
        if not values:
            return None
        return {"count": len(values), "average": round(statistics.fmean(values), 2), "maximum": round(max(values), 2)}

    in_gamut = [r for r in rows if not r["out_of_gamut"]]
    out = {
        "in_gamut": stats([r["de"] for r in in_gamut]),
        "out_of_gamut": stats([r["de"] for r in rows if r["out_of_gamut"]]),
        "all": stats([r["de"] for r in rows]),
        "in_gamut_bpc": stats([r["de_bpc"] for r in in_gamut if "de_bpc" in r]),
    }
    # Printed with black point compensation: the darks sit where BPC puts them.
    out["looks_like_bpc"] = bool(
        out["in_gamut"] and out["in_gamut_bpc"]
        and out["in_gamut_bpc"]["average"] < out["in_gamut"]["average"] - BPC_MARGIN
    )
    return out


def status(job_dir: Path, config: JobConfig) -> dict:
    """The Lab/sRGB proof part of the profile proof section."""
    st = profile_proof._load(job_dir)
    rip = st.get("rip") or {}
    current = bool(rip) and rip.get("chart_id") == st.get("chart_id") and pdf_path(job_dir, config, "lab").is_file()
    runs = {}
    by_id: dict[str, dict] = {}
    if current:
        for run in RUNS:
            entry = rip.get("runs", {}).get(run)
            if not entry:
                continue
            result = entry.get("result")
            runs[run] = {
                "kind": entry["kind"],
                "kind_label": KINDS[entry["kind"]],
                "export": entry["export"],
                "summary": summarize(result["rows"]) if result else None,
                "paper": result.get("paper") if result else None,
            }
            for r in (result or {}).get("rows", []):
                row = by_id.setdefault(r["id"], {
                    "loc": r["loc"], "name": r["name"], "group": r["group"], "out_of_gamut": r["out_of_gamut"],
                })
                row[run] = {**r, "measured_hex": lab_d50_to_hex(*r["measured"]), "target_hex": lab_d50_to_hex(*r["target"])}
    rows = sorted(by_id.values(), key=lambda r: csv_import.loc_sort_key(r["loc"]))
    for r in rows:
        if "with" in r and "without" in r:
            r["gain"] = round(r["without"]["de"] - r["with"]["de"], 2)
    return {
        "ready": current,
        "outdated": bool(rip) and not current,
        "files": {kind: pdf_path(job_dir, config, kind).name for kind in KINDS} if current else {},
        "runs": runs,
        "rows": rows,
        "both": "with" in runs and "without" in runs and all(runs[r]["summary"] for r in RUNS),
        "black": rip.get("black"),
        # The two prints came out almost the same: the "with" setting most
        # likely didn't change what the RIP/driver did.
        "runs_alike": _runs_alike(rows),
    }


def _runs_alike(rows: list[dict]) -> float | None:
    """Average ΔE between the print with and the print without the profile."""
    pairs = [(r["with"]["measured"], r["without"]["measured"]) for r in rows if "with" in r and "without" in r]
    if not pairs:
        return None
    return round(statistics.fmean(delta_e_2000(tuple(a), tuple(b)) for a, b in pairs), 2)
