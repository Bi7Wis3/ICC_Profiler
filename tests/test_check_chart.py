"""Strip warning: check chart errors that cluster in one printed strip."""
from pathlib import Path

from icc_profiler import check_chart

STRIPS = "PQRST"
PER_STRIP = 6


def _write(tmp_path: Path, bad_strips: dict[str, tuple[float, float, float]]) -> tuple[str, Path, Path]:
    """A 5-strip check chart. Patches in bad_strips are measured with the
    given (dL, da, db) shift; the rest are close to the prediction."""
    ti2 = ["CTI2", "", 'DESCRIPTOR "test"', "NUMBER_OF_FIELDS 2",
           "BEGIN_DATA_FORMAT", "SAMPLE_ID SAMPLE_LOC", "END_DATA_FORMAT",
           f"NUMBER_OF_SETS {len(STRIPS) * PER_STRIP}", "BEGIN_DATA"]
    ti3 = ["CTI3", "", 'DESCRIPTOR "test"', "NUMBER_OF_FIELDS 1",
           "BEGIN_DATA_FORMAT", "SAMPLE_ID", "END_DATA_FORMAT",
           f"NUMBER_OF_SETS {len(STRIPS) * PER_STRIP}", "BEGIN_DATA"]
    report = [f"No of test patches = {len(STRIPS) * PER_STRIP}"]
    n = 0
    for s in STRIPS:
        for i in range(1, PER_STRIP + 1):
            n += 1
            ti2.append(f'{n} "{s}{i}"')
            ti3.append(str(n))
            dL, da, db = bad_strips.get(s, (0.5, 0.3, -0.4))
            pred = (50.0, 0.0, 10.0)
            meas = (pred[0] + dL, pred[1] + da, pred[2] + db)
            de = (dL * dL + da * da + db * db) ** 0.5
            report.append(f"[{de:.6f}] {n}: 0.1 0.2 0.3 0.4 -> {pred[0]} {pred[1]} {pred[2]} "
                          f"should be {meas[0]} {meas[1]} {meas[2]}")
    ti2.append("END_DATA")
    ti3.append("END_DATA")
    report.append("Profile check complete, errors: max. = 20, avg. = 5, RMS = 7")
    (tmp_path / "c.ti2").write_text("\n".join(ti2) + "\n")
    (tmp_path / "c.ti3").write_text("\n".join(ti3) + "\n")
    return "\n".join(report) + "\n", tmp_path / "c.ti3", tmp_path / "c.ti2"


def test_two_adjacent_strips_without_yellow_are_both_flagged(tmp_path):
    report, ti3, ti2 = _write(tmp_path, {"P": (-1.0, 5.0, -12.0), "Q": (-0.5, 6.0, -16.0)})
    w = check_chart.strip_warnings(report, ti3, ti2)
    assert w is not None
    assert [f["strip"] for f in w["strips"]] == ["P", "Q"]
    assert all(f["missing_ink"] == "yellow" and f["bad_patches"] == PER_STRIP for f in w["strips"])
    assert w["average_de_without"] < 1
    text = check_chart.strip_warning_text(w)
    assert "strip P" in text and "yellow" in text and "Without strips P and Q" in text


def test_spread_out_errors_are_not_flagged(tmp_path):
    report, ti3, ti2 = _write(tmp_path, {})
    assert check_chart.strip_warnings(report, ti3, ti2) is None
    assert check_chart.strip_warning_text(None) == ""


def test_missing_files_give_no_warning(tmp_path):
    assert check_chart.strip_warnings("[1.0] 1: 0 -> 1 2 3 should be 1 2 3", tmp_path / "x.ti3", tmp_path / "x.ti2") is None
