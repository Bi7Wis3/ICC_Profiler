import pytest

from icc_profiler import cgats, csv_import, profile_proof, spot_colors
from icc_profiler.color_convert import lab_relative_to_absolute
from icc_profiler.errors import PipelineError

from .test_spot_colors import profiled_job  # noqa: F401 - fixture


def _readings(job_dir, config, shift=(0.0, 0.0, 0.0)):
    """Proof readings: where the toy profile says each patch prints, plus shift."""
    st = profile_proof._load(job_dir)
    lines = ["Name,L*,a*,b*"]
    rows = cgats.read(profile_proof.ti2_path(job_dir, config)).rows
    for row in sorted(rows, key=lambda r: csv_import.loc_sort_key(r["SAMPLE_LOC"])):
        p = st["patches"].get(row["SAMPLE_ID"])
        white = tuple(st["media_white"])
        rel = (100.0, 0.0, 0.0) if p is None else tuple(e + s for e, s in zip(p["expected"], shift))
        lab = lab_relative_to_absolute(rel, white)
        lines.append(f"{row['SAMPLE_LOC']},{lab[0]:.2f},{lab[1]:.2f},{lab[2]:.2f}")
    return "\n".join(lines).encode()


def _map_onto_fake_chart(job_dir, config):
    """The fake printtarg writes a fixed .ti2; put our patches on its sample ids."""
    st = profile_proof._load(job_dir)
    ids = [r["SAMPLE_ID"] for r in cgats.read(profile_proof.ti2_path(job_dir, config)).rows]
    patches = list(st["patches"].values())
    st["patches"] = dict(zip(ids[1:], patches))  # the first one plays paper white
    profile_proof._save(job_dir, st)
    return min(len(ids) - 1, len(patches))


def test_proof_needs_a_profile(colorimeter_job):
    job_dir, config = colorimeter_job
    with pytest.raises(PipelineError, match="Build the profile"):
        profile_proof.generate(job_dir, config)
    assert profile_proof.status(job_dir, config)["profile_ready"] is False


def test_proof_round_trip(profiled_job, fake_argyll):  # noqa: F811
    job_dir, config = profiled_job
    spot_colors.add_colors(job_dir, config, [("Brand red", (50, 40, 30))], "typed")
    count = profile_proof.generate(job_dir, config)
    assert count == len(profile_proof.REFERENCE_COLORS) + len(profile_proof.gamut_samples(config)) + 1
    assert any("-xL-O" in a for call in fake_argyll.calls if "printtarg" in call[0] for a in call)
    assert any("-fb" in call for call in fake_argyll.calls)  # converted the way a RIP does
    info = profile_proof._load(job_dir)["patches"]
    assert any(p["name"] == "Brand red" and p["group"] == "spot" for p in info.values())
    # The toy profile can't print negative a*/b*: such targets are out of gamut.
    sky = next(p for p in info.values() if p["name"] == "Blue sky")
    assert sky["out_of_gamut"]

    with pytest.raises(PipelineError, match="Upload"):
        profile_proof.evaluate(job_dir, config)
    measured = _map_onto_fake_chart(job_dir, config)
    profile_proof.save_export(job_dir, config, _readings(job_dir, config, (2.0, 0.0, 0.0)), ".csv")
    summary = profile_proof.evaluate(job_dir, config)
    rows = profile_proof.status(job_dir, config)["result"]["rows"]
    assert len(rows) == measured
    assert summary["printer"]["average"] == pytest.approx(2.0, rel=0.5)  # the 2 L* shift, nothing more
    st = profile_proof.status(job_dir, config)
    assert st["result"]["paper"] == pytest.approx(st["result"]["media_white"], abs=0.02)
    assert st["result"]["paper_de"] < 0.1
    assert not st["result"]["needs_compare"] and st["result"]["media_white"] is not None
    assert "measured_absolute" in st["result"]["rows"][0]
    assert not st["outdated"]
