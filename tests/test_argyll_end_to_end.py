"""End-to-end colorimeter run against a real ArgyllCMS install.

Skipped when targen isn't on PATH. Readings are synthesized from the
chart's own XYZ estimates, so this checks that every command line and
file format is accepted by the real tools, not profile accuracy.
Run just these with: pytest -m argyll
"""
import re
import shutil

import pytest
from PIL import Image

from icc_profiler import (
    cgats,
    chart_layout,
    check_chart,
    cht_geometry,
    csv_import,
    profile_proof,
    rip_proof,
    spot_colors,
    stages,
    state,
)
from icc_profiler.color_convert import D50_WHITE, lab_d50_to_srgb, lab_relative_to_absolute, xyz_to_lab

from .conftest import make_config

pytestmark = [
    pytest.mark.argyll,
    pytest.mark.skipif(shutil.which("targen") is None, reason="ArgyllCMS not installed"),
]


@pytest.mark.parametrize("colorspace", ["RGB", "CMYK"])
def test_colorimeter_pipeline_with_real_argyll(jobs_root, colorspace):
    config = make_config(f"e2e_{colorspace.lower()}", colorspace=colorspace)
    config.chart.patch_count = 40
    config.output.quality = "low"
    if colorspace == "CMYK":
        config.chart.ink_limit = 300
        config.output.black_ink_limit = 90
    config.measurement.colorimeter_csv.lab_reference = "D50_2"
    job_dir = stages.init_job(jobs_root, config)

    result = stages.run_all(job_dir, config)
    assert result["stopped_at"] == "import-measurements"

    table = cgats.read(stages.ti2_path(job_dir, config))
    lines = ["Name;L*;a*;b*"]
    for row in table.rows:
        L, a, b = xyz_to_lab(float(row["XYZ_X"]), float(row["XYZ_Y"]), float(row["XYZ_Z"]), white=D50_WHITE)
        lines.append(f"{row['SAMPLE_LOC']};{L:.2f};{a:.2f};{b:.2f}".replace(".", ","))
    csv_path = stages.measurements_in_dir(job_dir) / "export.csv"
    csv_path.write_bytes(b"\xef\xbb\xbf" + "\r\n".join(lines).encode())
    stages.bind_input(job_dir, config, "colorimeter_csv")
    config.measurement.colorimeter_csv.csv_file = str(csv_path)

    result = stages.run_all(job_dir, config)
    assert result["stopped_at"] is None, result
    assert stages.icc_path(job_dir, config).stat().st_size > 1000
    report = (stages.profile_dir(job_dir) / f"{config.job_name}_verify.txt").read_text()
    assert "Profile check complete" in report
    st = stages.load_state(job_dir, config)
    assert all(state.is_done(st, s) for s in stages.order_for(config))

    # Check chart: different patches, read back in measuring order.
    config.chart.min_patch_size_mm = 10
    check_chart.generate(job_dir, config, patch_count=30)
    info = check_chart.status(job_dir, config)
    assert info["has_chart"] and info["pages"]
    assert info["first_loc"].startswith("P")  # can't be mixed up with the main chart's A, B, ...
    check_rows = cgats.read(check_chart.ti2_path(job_dir, config)).rows
    by_loc = {r["SAMPLE_LOC"]: r for r in check_rows}
    lines = ["Name,L*,a*,b*"]
    for i, loc in enumerate(sorted(by_loc, key=csv_import.loc_sort_key), start=1):
        row = by_loc[loc]
        L, a, b = xyz_to_lab(float(row["XYZ_X"]), float(row["XYZ_Y"]), float(row["XYZ_Z"]), white=D50_WHITE)
        lines.append(f"Sample{i},{L:.2f},{a:.2f},{b:.2f}")
    config.measurement.colorimeter_csv.match_by = "order"
    check_chart.save_export(job_dir, config, "\n".join(lines).encode(), ".csv")
    result = check_chart.run(job_dir, config)
    assert result["patch_count"] == len(check_rows) and float(result["average_de"]) < 10
    assert check_chart.status(job_dir, config)["result"]["outdated"] is False


    # Spot colors: recipes from the real profile, and a printable proof sheet.
    spot_colors.add_colors(job_dir, config, spot_colors.parse_typed("Mid gray; 60; 0; 0\nToo bright; 60; 0; 110"), "typed")
    colors = {c["name"]: c for c in spot_colors.status(job_dir, config)["colors"]}
    assert len(colors["Mid gray"]["device"]) == len(colorspace)
    assert colors["Too bright"]["out_of_gamut"]
    spot_colors.make_proof(job_dir, config)
    proof = spot_colors.status(job_dir, config)["proof"]
    assert proof["ready"] and proof["pages"] and all(label.startswith("S") for label in proof["labels"])

    # Feed the proof readings back into the profile: real colprof must accept
    # the extra SPOT patches and the recipes must be looked up again.
    data = spot_colors.load(job_dir)
    by_id = {r["SAMPLE_ID"]: r for r in cgats.read(spot_colors.proof_ti2_path(job_dir, config)).rows}
    lab_by_name = {c["name"]: c["expected_lab"] for c in data["colors"]}
    lines = ["Name,L*,a*,b*"]
    for i, (sid, row) in enumerate(sorted(by_id.items(), key=lambda kv: csv_import.loc_sort_key(kv[1]["SAMPLE_LOC"])), 1):
        name = data["proof"]["names"].get(sid)
        L, a, b = lab_by_name[name] if name else (95.0, 0.0, -2.0)
        lines.append(f"Sample{i},{L - 3:.2f},{a:.2f},{b:.2f}")
    spot_colors.save_proof_export(job_dir, config, "\n".join(lines).encode(), ".csv")
    assert spot_colors.read_proof(job_dir, config) == 2
    assert spot_colors.add_proof_to_profile(job_dir, config) == 2
    stages.build_profile(job_dir, config)
    assert (stages.ti3_dir(job_dir) / f"{config.job_name}_plus.icc").is_file()
    spot_colors.recompute(job_dir, config)
    assert not spot_colors.status(job_dir, config)["outdated"]

    # Profile proof: targets converted through the real profile's B2A table,
    # read back as if each printed exactly where the profile expects.
    count = profile_proof.generate(job_dir, config)
    assert count == len(profile_proof.REFERENCE_COLORS) + len(profile_proof.gamut_samples(config)) + 2  # + 2 spot colors
    st = profile_proof._load(job_dir)
    lines = ["Name,L*,a*,b*"]
    rows = cgats.read(profile_proof.ti2_path(job_dir, config)).rows
    for i, row in enumerate(sorted(rows, key=lambda r: csv_import.loc_sort_key(r["SAMPLE_LOC"])), 1):
        p = st["patches"].get(row["SAMPLE_ID"])
        L, a, b = lab_relative_to_absolute(tuple(p["expected"]) if p else (100.0, 0.0, 0.0), tuple(st["media_white"]))
        lines.append(f"Sample{i},{L:.2f},{a:.2f},{b:.2f}")
    profile_proof.save_export(job_dir, config, "\n".join(lines).encode(), ".csv")
    summary = profile_proof.evaluate(job_dir, config)
    assert summary["printer"]["average"] < 0.1  # read back exactly as expected
    assert summary["in_gamut"] or summary["out_of_gamut"]
    assert all(r["loc"][0] in "LMNO" for r in profile_proof.status(job_dir, config)["result"]["rows"])

    # Lab/sRGB proof: the same chart with the colors themselves in it. Each
    # patch must hold its own color, found on the real printtarg page.
    assert rip_proof.make(job_dir, config) == count
    st = profile_proof._load(job_dir)
    loc_to_id = {loc: sid for sid, loc in profile_proof.locs_by_id(job_dir, config).items()}
    page = profile_proof.chart_tiffs(job_dir)[0]
    with Image.open(page) as im:
        rects = rip_proof.find_patches(im.copy(), page.with_suffix(".cht"))
    with Image.open(rip_proof.files(job_dir, "lab")[0]) as lab_img, Image.open(rip_proof.files(job_dir, "srgb")[0]) as rgb_img:
        assert lab_img.mode == "LAB" and rgb_img.info.get("icc_profile")
        for loc, (x0, y0, x1, y1) in rects.items():
            sid = loc_to_id[loc]
            if sid not in st["patches"]:
                continue
            centre = ((x0 + x1) // 2, (y0 + y1) // 2)
            assert rip_proof._decode_lab(lab_img.getpixel(centre)) == st["rip"]["targets"]["lab"][sid]
            assert list(rgb_img.getpixel(centre)) == list(lab_d50_to_srgb(*st["patches"][sid]["target"]))
    import pikepdf

    for kind, space in (("lab", "/Lab"), ("srgb", "/ICCBased")):
        with pikepdf.open(rip_proof.pdf_path(job_dir, config, kind)) as pdf:
            image = pdf.pages[0].Resources.XObject.Im0
            assert str(image.ColorSpace[0]) == space and int(image.Width) == lab_img.width
    profile_proof.save_export(job_dir, config, "\n".join(lines).encode(), ".csv")  # still the CMYK proof's
    rip_proof.save_export(job_dir, config, "with", "lab", "\n".join(lines).encode(), ".csv")
    summary = rip_proof.evaluate(job_dir, config, "with")
    assert summary["all"]["count"] == count and summary["in_gamut_bpc"]
    assert not summary["looks_like_bpc"]  # read back as the profile expects: no BPC
    # Print with the profile: artwork converted the way the profile proof is.
    import io as _io

    from icc_profiler import artwork
    from icc_profiler.color_convert import srgb_to_lab_d50

    rgb = (0, 160, 220)
    buf = _io.BytesIO()
    Image.new("RGB", (60, 40), rgb).save(buf, "PNG", dpi=(300, 300))
    sources = [("swatch.png", buf.getvalue(), 600)]
    if artwork.find_ghostscript():
        import img2pdf

        sources.append(("swatch_pdf.pdf", img2pdf.convert(buf.getvalue()), 300))
    want = spot_colors._lookup(config, stages.icc_path(job_dir, config), ["-fb", "-ir", "-pl"],
                               [list(srgb_to_lab_d50(*rgb))], job_dir / "lookup.log")[0]
    for name, data, dpi in sources:
        pdf = artwork.convert(job_dir, config, data, name, dpi)
        with pikepdf.open(pdf) as doc:
            xobjects = doc.pages[0].Resources.XObject
            image = xobjects[next(iter(xobjects.keys()))]
            # Plain device colors like the chart, no profile in the PDF.
            assert str(image.ColorSpace) == ("/DeviceCMYK" if config.chart.colorspace == "CMYK" else "/DeviceRGB")
            if config.chart.colorspace == "CMYK":
                got = pikepdf.PdfImage(image).as_pil_image().getpixel((20, 20))
                assert all(abs(g - w * 255) <= 4 for g, w in zip(got, want)), (name, got, want)
    assert len(artwork.outputs(job_dir, config)) == len(sources)
    rs = rip_proof.status(job_dir, config)
    assert rs["ready"] and "with" in rs["runs"] and not rs["both"]


def test_regenerated_chart_leaves_no_old_pages(jobs_root):
    """A 2-page chart regenerated as 1 page must not keep the old pages
    (they'd be printed with the new chart), and the patch size must come
    from the new layout, not a leftover .cht."""
    config = make_config("e2e_pages", colorspace="CMYK")
    config.chart.patch_count = 240
    config.chart.page_size = "A4"
    config.chart.min_patch_size_mm = 14
    config.chart.raster_dpi = 100
    job_dir = stages.init_job(jobs_root, config)
    stages.generate_chart(job_dir, config)
    chart_dir = stages.chart_basename(job_dir, config).parent
    assert sorted(p.name for p in chart_dir.glob("*.tif")) == ["e2e_pages_01.tif", "e2e_pages_02.tif"]

    config.chart.page_size = "A3"
    config.chart.min_patch_size_mm = 12
    stages.generate_chart(job_dir, config)
    assert [p.name for p in chart_dir.glob("*.tif")] == ["e2e_pages.tif"]
    assert not list(chart_dir.glob("*_0[0-9].cht"))
    # The box holds the 12mm colored part plus the white line between patches.
    box = min(cht_geometry.read_patch_size_mm(stages.cht_path(job_dir, config)))
    assert box == pytest.approx(12 + config.chart.patch_border_mm, abs=0.01)


def test_chart_is_centered_with_round_strips_and_white_lines(jobs_root):
    """The real chart from the T6 job's settings: 25 patches per strip (not
    printtarg's 28), the page exactly A3 with the chart in the middle, and a
    white line between neighbouring patches."""
    from PIL import Image

    config = make_config("e2e_layout", colorspace="CMYK")
    config.chart.patch_count = 250
    config.chart.page_size = "A3"
    config.chart.min_patch_size_mm = 14
    config.chart.raster_dpi = 50
    job_dir = stages.init_job(jobs_root, config)
    stages.generate_chart(job_dir, config)
    base = stages.chart_basename(job_dir, config)
    layout = chart_layout.read_layout(base)
    assert layout.steps == 25 and layout[1] == 1

    with Image.open(base.with_suffix(".tif")) as im:
        assert im.size == (round(297 / 25.4 * 50), round(420 / 25.4 * 50))
        img = im.convert("L")
    bbox = Image.eval(img, lambda v: 255 - v).point(lambda v: 255 if v > 8 else 0).getbbox()
    left, top, right, bottom = bbox[0], bbox[1], img.width - bbox[2], img.height - bbox[3]
    assert abs(left - right) <= 6 and abs(top - bottom) <= 6  # centered, within 3 mm (printtarg's labels)
    assert left > 20  # and no longer stuck in the corner

    # Between two neighbouring patches of one strip there's paper white:
    # map the .cht (printtarg's own, smaller page) onto the centered sheet.
    paper = re.search(r'PAPER_SIZE "([0-9.]+)x([0-9.]+)"', base.with_suffix(".ti2").read_text())
    pw, ph = (round(float(v) / 25.4 * 50) for v in paper.groups())
    ox, oy = (img.width - pw) // 2, (img.height - ph) // 2
    first, second = sorted(chart_layout.sample_boxes(stages.cht_path(job_dir, config)), key=lambda b: (b[0], b[1]))[:2]
    assert first[0] == second[0]  # same strip, one under the other
    seam_y = oy + round(second[1] / 25.4 * 50)
    mid_x = ox + round((first[0] + first[2] / 2) / 25.4 * 50)
    assert img.getpixel((mid_x, seam_y)) > 250
