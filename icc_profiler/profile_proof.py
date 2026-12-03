"""Profile proof: print known colors *through* the profile and measure them.

The check chart tests how well the profile describes the printer: its
patches are printed as plain device values and compared with what the
profile predicts. This tests what using the profile gives. A set of target
colors (L*a*b*, D50) is converted to device values the way a RIP or
Photoshop would do it -- the profile's output (B2A) table, relative
colorimetric -- printed without color management, measured, and compared
with the colors that were asked for.

The targets are the 24 colors of the classic ColorChecker plus a few extra
neutrals, saturated and pastel colors, 20 colors from inside the printer's
own gamut (GAMUT_SAMPLES), and the job's spot colors. Colors the
printer can't reach are marked "out of gamut" (the closest printable color
is more than OUT_OF_GAMUT_DE away) and kept out of the main average.

The targets and the profile's expectations are relative colorimetric: the
paper counts as perfect white. The colorimeter measures absolute color, so
the readings are converted to paper-relative (Bradford, from the profile's
media white) before they are compared. Comparing them directly would add the
paper's own color (a board at L*93, b*-5, say) to every patch.

Colorimeter jobs only. Everything lives in 08_proof/:
    <job>_profile_proof.ti1/.ti2/.cht/.tif   the chart
    proof_export.<csv|xlsx>                  the colorimeter export of it
    proof.json                               the targets, which profile and
                                             chart they belong to, the result
"""
from __future__ import annotations

import hashlib
import json
import statistics
from pathlib import Path

from icc_profiler import cgats, check_chart, csv_import, joblock, spot_colors, stages, target_colors
from icc_profiler.color_convert import delta_e_2000, lab_absolute_to_relative, lab_d50_to_hex
from icc_profiler.config import JobConfig
from icc_profiler.errors import PipelineError

# Strip letters of the proof chart, different from the main chart (A...),
# the check chart (P...) and the spot proof (S...).
STRIP_PATTERN = "L-O, L-O"  # L..O, then LL, LM, ... (printtarg fails when a range runs out)
OUT_OF_GAMUT_DE = spot_colors.OUT_OF_GAMUT_DE
_STATE_FILENAME = "proof.json"

# ColorChecker Classic, L*a*b* D50 (X-Rite, charts made from November 2014).
COLORCHECKER = [
    ("Dark skin", (37.54, 14.37, 14.92)),
    ("Light skin", (64.66, 19.27, 17.50)),
    ("Blue sky", (49.32, -3.82, -22.54)),
    ("Foliage", (43.46, -12.74, 22.72)),
    ("Blue flower", (54.94, 9.61, -24.79)),
    ("Bluish green", (70.48, -32.26, -0.37)),
    ("Orange", (62.73, 35.83, 56.50)),
    ("Purplish blue", (39.43, 10.75, -45.17)),
    ("Moderate red", (50.57, 48.64, 16.67)),
    ("Purple", (30.10, 22.54, -20.87)),
    ("Yellow green", (71.77, -24.13, 58.19)),
    ("Orange yellow", (71.51, 18.24, 67.37)),
    ("Blue", (28.37, 15.42, -49.80)),
    ("Green", (54.38, -39.72, 32.27)),
    ("Red", (42.43, 51.05, 28.62)),
    ("Yellow", (81.80, 2.67, 80.41)),
    ("Magenta", (50.63, 51.28, -14.12)),
    ("Cyan", (49.57, -29.71, -28.32)),
    ("White 9.5", (95.19, -1.03, 2.93)),
    ("Neutral 8", (81.29, -0.57, 0.44)),
    ("Neutral 6.5", (66.89, -0.75, -0.06)),
    ("Neutral 5", (50.76, -0.13, 0.14)),
    ("Neutral 3.5", (35.63, -0.46, -0.48)),
    ("Black 2", (20.64, 0.07, -0.46)),
]
EXTRA = [
    ("Neutral L90", (90.0, 0.0, 0.0)),
    ("Neutral L28", (28.0, 0.0, 0.0)),
    ("Neutral L15", (15.0, 0.0, 0.0)),
    ("Process cyan", (55.0, -37.0, -50.0)),
    ("Process magenta", (48.0, 74.0, -3.0)),
    ("Process yellow", (89.0, -5.0, 93.0)),
    ("Strong red", (47.0, 68.0, 48.0)),
    ("Strong green", (50.0, -65.0, 27.0)),
    ("Strong blue", (24.0, 22.0, -60.0)),
    ("Pastel pink", (85.0, 12.0, 4.0)),
    ("Pastel peach", (85.0, 8.0, 18.0)),
    ("Pastel mint", (85.0, -14.0, 6.0)),
    ("Pastel sky", (85.0, -4.0, -14.0)),
    ("Dark blue", (25.0, 8.0, -28.0)),
    ("Dark green", (25.0, -14.0, 10.0)),
    ("Dark brown", (25.0, 10.0, 14.0)),
]
REFERENCE_COLORS = COLORCHECKER + EXTRA

# Ink mixes (percent) whose color the profile itself gives as a target: these
# are inside every printer's gamut, so the in-gamut score never rests on a
# handful of colors (a board that can't print dark or saturated colors puts
# much of the reference set out of gamut).
GAMUT_SAMPLES = {
    4: [
        (20, 0, 0, 0), (0, 20, 0, 0), (0, 0, 20, 0), (50, 0, 0, 0), (0, 50, 0, 0), (0, 0, 50, 0),
        (50, 50, 0, 0), (0, 50, 50, 0), (50, 0, 50, 0), (30, 30, 30, 0), (60, 40, 40, 10),
        (20, 40, 60, 0), (60, 20, 10, 0), (10, 60, 30, 0), (40, 10, 70, 0), (70, 50, 0, 10),
        (0, 30, 70, 10), (30, 70, 20, 10), (15, 10, 10, 0), (40, 30, 30, 20),
    ],
    3: [
        (80, 80, 80), (50, 50, 50), (80, 40, 40), (40, 80, 40), (40, 40, 80), (80, 80, 40),
        (40, 80, 80), (80, 40, 80), (90, 70, 60), (60, 70, 90), (70, 90, 60), (30, 30, 30),
    ],
    1: [(10,), (25,), (40,), (55,), (70,), (85,)],
}


# -- storage --------------------------------------------------------------------


def proof_dir(job_dir: Path) -> Path:
    return job_dir / "08_proof"


def basename(job_dir: Path, config: JobConfig) -> Path:
    return proof_dir(job_dir) / f"{config.job_name}_profile_proof"


def ti2_path(job_dir: Path, config: JobConfig) -> Path:
    return basename(job_dir, config).with_suffix(".ti2")


def chart_tiffs(job_dir: Path) -> list[Path]:
    d = proof_dir(job_dir)
    return sorted(d.glob("*.tif*")) if d.is_dir() else []


def _fingerprint(path: Path) -> str | None:
    if not path.is_file():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def _load(job_dir: Path) -> dict:
    try:
        return json.loads((proof_dir(job_dir) / _STATE_FILENAME).read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _save(job_dir: Path, data: dict) -> None:
    path = proof_dir(job_dir) / _STATE_FILENAME
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2))


def media_white(config: JobConfig, icc: Path, log: Path) -> list[float]:
    """The paper as the profile knows it: absolute L*a*b* of no ink."""
    fields = target_colors.FIELD_NAMES.get(config.chart.colorspace, [])
    paper = [1.0] * len(fields) if config.chart.colorspace == "RGB" else [0.0] * len(fields)
    return spot_colors._lookup(config, icc, ["-ff", "-ia", "-pl"], [paper], log)[0]


def _require_colorimeter(config: JobConfig) -> None:
    if config.measurement.method != "colorimeter_csv":
        raise PipelineError("The profile proof is only available for colorimeter jobs.")


def gamut_samples(config: JobConfig) -> list[tuple[float, ...]]:
    fields = target_colors.FIELD_NAMES.get(config.chart.colorspace, [])
    return GAMUT_SAMPLES.get(len(fields), [])


def targets(job_dir: Path, config: JobConfig, sample_labs: list[list[float]] | None = None) -> list[tuple[str, str, tuple[float, float, float]]]:
    """(name, group, Lab D50) of every color on the proof. The in-gamut
    samples' Lab comes from the profile (sample_labs); without it they're
    only counted, with a placeholder color."""
    out = [(name, "reference", lab) for name, lab in REFERENCE_COLORS]
    samples = gamut_samples(config)
    for i, dev in enumerate(samples):
        lab = tuple(sample_labs[i]) if sample_labs else (50.0, 0.0, 0.0)
        out.append((f"In gamut {'/'.join(f'{v:g}' for v in dev)}", "in-gamut", lab))
    for c in spot_colors.load(job_dir)["colors"]:
        out.append((c["name"], "spot", tuple(c["target_lab"])))
    return out


# -- actions ----------------------------------------------------------------------


def generate(job_dir: Path, config: JobConfig) -> int:
    """Convert the target colors through the profile and make the chart.
    Returns the number of colors on it."""
    _require_colorimeter(config)
    if not spot_colors.profile_ready(job_dir, config):
        raise PipelineError("Build the profile first; the proof prints colors through it.")
    if config.chart.colorspace not in stages._DEVCLASS_BY_COLORSPACE:
        raise PipelineError(f"No targen device-class mapping for colorspace {config.chart.colorspace!r}")
    icc = stages.icc_path(job_dir, config)
    log = stages.logs_dir(job_dir) / "profile-proof.log"

    with joblock.job_lock(job_dir):
        samples = [[v / 100 for v in dev] for dev in gamut_samples(config)]
        sample_labs = spot_colors._lookup(config, icc, ["-ff", "-ir", "-pl"], samples, log)
        colors = targets(job_dir, config, sample_labs)
        labs = [list(lab) for _, _, lab in colors]
        # What a RIP does with the profile: the output (B2A) table, relative
        # colorimetric. Then where the profile expects that to print, and the
        # closest color the printer can reach at all (inverse of the
        # accurate forward table), which tells whether a target is in gamut.
        device = spot_colors._lookup(config, icc, ["-fb", "-ir", "-pl"], labs, log)
        expected = spot_colors._lookup(config, icc, ["-ff", "-ir", "-pl"], device, log)
        best_device = spot_colors._lookup(config, icc, ["-fif", "-ir", "-pl", *spot_colors._ink_args(config)], labs, log)
        best = spot_colors._lookup(config, icc, ["-ff", "-ir", "-pl"], best_device, log)

        d = proof_dir(job_dir)
        d.mkdir(parents=True, exist_ok=True)
        base = basename(job_dir, config)
        for old in chart_tiffs(job_dir):
            old.unlink(missing_ok=True)
        old_state = _load(job_dir)
        if old_state.get("export"):
            old_export = d / old_state["export"]
            if old_export.is_file():
                old_export.rename(d / f"{old_export.stem}.old-{old_state.get('chart_id', 'x')}{old_export.suffix}")

        patches, info = [], {}
        for i, ((name, group, lab), dev, exp, bst) in enumerate(zip(colors, device, expected, best), start=1):
            pid = f"proof{i:03d}"
            percent = [round(min(max(v, 0.0), 1.0) * 100, 2) for v in dev]
            patches.append({"name": pid, "device_value": percent})
            best_de = delta_e_2000(tuple(lab), tuple(bst))
            info[target_colors.sample_id_for(pid)] = {
                "name": name,
                "group": group,
                "target": [round(v, 2) for v in lab],
                "device": [round(v, 1) for v in percent],
                "expected": [round(v, 2) for v in exp],
                "best_de": round(best_de, 2),
                "out_of_gamut": best_de > OUT_OF_GAMUT_DE,
            }
        spot_colors.write_patch_chart(config, base, patches, STRIP_PATTERN, log)
        _save(job_dir, {
            "chart_id": _fingerprint(ti2_path(job_dir, config)),
            "profile_id": _fingerprint(icc),
            "media_white": [round(v, 3) for v in media_white(config, icc, log)],
            "patches": info,
        })
    return len(patches)


def save_export(job_dir: Path, config: JobConfig, data: bytes, suffix: str) -> None:
    _require_colorimeter(config)
    st = _load(job_dir)
    if not st.get("chart_id") or st["chart_id"] != _fingerprint(ti2_path(job_dir, config)):
        raise PipelineError("Make the profile proof first, then upload the measurements of it.")
    suffix = ".csv" if suffix.lower() == ".txt" else suffix.lower()
    if suffix not in (".csv", ".xlsx"):
        raise PipelineError("Upload a .csv or .xlsx export from the colorimeter software.")
    with joblock.job_lock(job_dir):
        dest = proof_dir(job_dir) / f"proof_export{suffix}"
        dest.write_bytes(data)
        st.update(export=dest.name, export_chart_id=st["chart_id"])
        st.pop("result", None)
        _save(job_dir, st)


def evaluate(job_dir: Path, config: JobConfig) -> dict:
    """Compare the measured proof with the target colors."""
    _require_colorimeter(config)
    st = _load(job_dir)
    chart_id = _fingerprint(ti2_path(job_dir, config))
    if not chart_id or chart_id != st.get("chart_id"):
        raise PipelineError("Make the profile proof first.")
    if not st.get("export") or st.get("export_chart_id") != chart_id:
        raise PipelineError("Upload the colorimeter export of the profile proof first.")
    m = config.measurement.colorimeter_csv
    if not m.lab_reference:
        raise PipelineError("Set the illuminant/observer your colorimeter measured in on the job page first.")

    white = media_white_for(job_dir, config, st)

    with joblock.job_lock(job_dir):
        readings, paper = read_export(job_dir, config, proof_dir(job_dir) / st["export"])
        loc_by_id = locs_by_id(job_dir, config)
        rows = []
        for sid, absolute in readings.items():
            p = st["patches"].get(sid)
            if p is None:
                continue
            lab = lab_absolute_to_relative(tuple(absolute), tuple(white))
            rows.append({
                **p,
                "loc": loc_by_id.get(sid, ""),
                "measured": [round(v, 2) for v in lab],
                "measured_absolute": [round(v, 2) for v in absolute],
                "de": round(delta_e_2000(tuple(p["target"]), tuple(lab)), 2),
                "de_expected": round(delta_e_2000(tuple(p["expected"]), tuple(lab)), 2),
            })
        rows.sort(key=lambda r: csv_import.loc_sort_key(r["loc"]))
        st["result"] = {"rows": rows, "paper": paper, "profile_id": st.get("profile_id"), "relative": True}
        _save(job_dir, st)
    return summarize(rows)


def media_white_for(job_dir: Path, config: JobConfig, st: dict) -> list[float]:
    """The profile's paper, stored with the proof (looked up for proofs made
    before it was stored)."""
    white = st.get("media_white")
    if not white:
        icc = stages.icc_path(job_dir, config)
        stages._require_file(icc, "built .icc profile")
        white = [round(v, 3) for v in media_white(config, icc, stages.logs_dir(job_dir) / "profile-proof.log")]
        st["media_white"] = white
    return white


def locs_by_id(job_dir: Path, config: JobConfig) -> dict[str, str]:
    return {r["SAMPLE_ID"]: r["SAMPLE_LOC"].strip('"') for r in cgats.read(ti2_path(job_dir, config)).rows}


def read_export(job_dir: Path, config: JobConfig, export: Path) -> tuple[dict[str, list[float]], list[float] | None]:
    """Absolute L*a*b* (D50) per sample id of a colorimeter export of the
    proof chart, and the paper white reading (the patch with no target)."""
    m = config.measurement.colorimeter_csv
    if not m.lab_reference:
        raise PipelineError("Set the illuminant/observer your colorimeter measured in on the job page first.")
    table = csv_import.merge(
        ti2_path(job_dir, config),
        export,
        m.column_map,
        lab_reference=m.lab_reference,
        match_by=m.match_by,
        specular=m.specular,
        ignore_prefixes=m.ignore_name_prefixes,
    )
    patches = _load(job_dir).get("patches", {})
    readings, paper = {}, None
    for r in table.rows:
        lab = [float(r["LAB_L"]), float(r["LAB_A"]), float(r["LAB_B"])]
        if r["SAMPLE_ID"] in patches:
            readings[r["SAMPLE_ID"]] = lab
        else:
            paper = [round(v, 2) for v in lab]
    return readings, paper


def summarize(rows: list[dict]) -> dict:
    def stats(values: list[float]) -> dict | None:
        if not values:
            return None
        return {
            "count": len(values),
            "average": round(statistics.fmean(values), 2),
            "maximum": round(max(values), 2),
        }

    in_gamut = [r for r in rows if not r["out_of_gamut"]]
    out = [r for r in rows if r["out_of_gamut"]]
    warning = check_chart.strip_warnings_from([(r["loc"], r["de_expected"], r["expected"], r["measured"]) for r in rows])
    return {
        "in_gamut": stats([r["de"] for r in in_gamut]),
        "out_of_gamut": stats([r["de"] for r in out]),
        "out_of_gamut_vs_best": stats([max(r["de"] - r["best_de"], 0.0) for r in out]),
        "printer": stats([r["de_expected"] for r in rows]),
        "worst": sorted(in_gamut, key=lambda r: -r["de"])[:5],
        "strip_warning": warning,
        "strip_warning_text": check_chart.strip_warning_text(warning).replace(
            "print this same check chart again", "print this same proof again"
        ),
    }


def status(job_dir: Path, config: JobConfig) -> dict:
    """Everything the job page needs for the profile proof section."""
    st = _load(job_dir)
    chart_id = _fingerprint(ti2_path(job_dir, config))
    has_chart = bool(chart_id) and chart_id == st.get("chart_id")
    export_ok = has_chart and bool(st.get("export")) and st.get("export_chart_id") == chart_id
    result = st.get("result") if export_ok else None
    icc_id = _fingerprint(stages.icc_path(job_dir, config))
    summary = None
    if result:
        rows = []
        for r in result["rows"]:
            rows.append({
                **r,
                "target_hex": lab_d50_to_hex(*r["target"]),
                "measured_hex": lab_d50_to_hex(*r["measured"]),
            })
        paper = result.get("paper")
        white = st.get("media_white")
        summary = {
            **summarize(result["rows"]),
            "rows": rows,
            "paper": paper,
            "media_white": white,
            # The proof's paper differs from the one the profile was made on.
            "paper_de": round(delta_e_2000(tuple(paper), tuple(white)), 2) if paper and white else None,
            # Results from before readings were made paper-relative are wrong.
            "needs_compare": not result.get("relative"),
        }
    locs = []
    if has_chart:
        locs = sorted((r["SAMPLE_LOC"] for r in cgats.read(ti2_path(job_dir, config)).rows), key=csv_import.loc_sort_key)
    return {
        "has_chart": has_chart,
        "patch_count": len(locs),
        "first_loc": locs[0] if locs else None,
        "last_loc": locs[-1] if locs else None,
        "pages": [p.name for p in chart_tiffs(job_dir)] if has_chart else [],
        "export": st.get("export") if export_ok else None,
        "result": summary,
        # Made with an older profile: it shows how that one printed.
        "outdated": has_chart and st.get("profile_id") != icc_id,
        "target_count": len(targets(job_dir, config)),
        "spot_count": len(spot_colors.load(job_dir)["colors"]),
        "profile_ready": spot_colors.profile_ready(job_dir, config),
    }

