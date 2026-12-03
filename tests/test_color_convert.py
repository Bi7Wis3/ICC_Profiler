import pytest

from icc_profiler import color_convert as cc
from icc_profiler.color_convert import delta_e_2000


# Reference pairs from Sharma, Wu & Dalal (2005), "The CIEDE2000 color-difference formula".
@pytest.mark.parametrize(
    "lab1, lab2, expected",
    [
        ((50.0, 2.6772, -79.7751), (50.0, 0.0, -82.7485), 2.0425),
        ((50.0, 2.5, 0.0), (50.0, 0.0, -2.5), 4.3065),
        ((50.0, 2.5, 0.0), (73.0, 25.0, -18.0), 27.1492),
        ((2.0776, 0.0795, -1.1350), (0.9033, -0.0636, -0.5514), 0.9082),
    ],
)
def test_delta_e_2000_reference_values(lab1, lab2, expected):
    assert cc.delta_e_2000(lab1, lab2) == pytest.approx(expected, abs=1e-4)


def test_d50_white_renders_as_srgb_white():
    assert cc.lab_d50_to_hex(100, 0, 0) == "#ffffff"


def test_d50_swatches_use_chromatic_adaptation():
    # Without adaptation, D50 white rendered with a D65 white point comes out
    # visibly yellow-tinted rather than neutral.
    assert cc.lab_to_hex(100, 0, 0) == "#ffffff"
    assert cc.lab_d50_to_hex(50, 0, 0) == cc.lab_to_hex(50, 0, 0)


def test_lab_d65_to_d50_keeps_neutrals_neutral():
    L, a, b = cc.lab_d65_to_d50(60, 0, 0)
    assert (L, a, b) == pytest.approx((60, 0, 0), abs=0.05)


def test_lab_xyz_round_trip():
    lab = (42.0, 18.0, -33.0)
    assert cc.xyz_to_lab(*cc.lab_to_xyz(*lab, cc.D50_WHITE), white=cc.D50_WHITE) == pytest.approx(lab, abs=1e-6)


def test_absolute_to_relative_matches_argyll():
    """xicclu -ff -ia / -ir on a real board profile: paper L*93.2 a*0.84 b*-5.26."""
    from icc_profiler.color_convert import lab_absolute_to_relative

    white = (93.231939, 0.837066, -5.262090)
    rel = lab_absolute_to_relative((70.138329, 30.154554, 20.642356), white)
    assert rel == pytest.approx((75.543337, 31.929376, 25.710285), abs=0.01)
    assert lab_absolute_to_relative(white, white) == pytest.approx((100.0, 0.0, 0.0), abs=0.01)


def test_relative_round_trip():
    from icc_profiler.color_convert import lab_absolute_to_relative, lab_relative_to_absolute

    white = (93.23, 0.84, -5.26)
    lab = (55.0, 40.0, -20.0)
    assert lab_absolute_to_relative(lab_relative_to_absolute(lab, white), white) == pytest.approx(lab, abs=0.001)


def test_srgb_round_trip_and_white():
    from icc_profiler.color_convert import lab_d50_to_srgb, srgb_to_lab_d50

    assert srgb_to_lab_d50(255, 255, 255) == pytest.approx((100.0, 0.0, 0.0), abs=0.05)
    lab = (54.94, 9.61, -24.79)  # ColorChecker blue flower: inside sRGB
    assert delta_e_2000(srgb_to_lab_d50(*lab_d50_to_srgb(*lab)), lab) < 0.5


def test_rip_proof_encoding():
    from icc_profiler import rip_proof

    enc = rip_proof.encode_targets([[50.0, 20.0, -30.0], [55.0, -37.0, -50.0]])
    assert enc["lab"][1][0] == [50.2, 20.0, -30.0]  # 8-bit L rounds a little
    assert enc["srgb"][1][1][1] > -37.0  # process cyan is outside sRGB: clipped, and judged as clipped


def test_black_point_compensation():
    from icc_profiler.color_convert import lab_with_bpc

    black = (34.28, 2.08, 1.84)  # the Astronova board's darkest
    assert lab_with_bpc((0.0, 0.0, 0.0), black) == pytest.approx(black, abs=0.01)
    assert lab_with_bpc((100.0, 0.0, 0.0), black) == pytest.approx((100.0, 0.0, 0.0), abs=0.01)
    # Measured on that board through Acrobat: ColorChecker Neutral 3.5 printed at L*47.3.
    assert lab_with_bpc((35.7, 0.0, 0.0), black)[0] == pytest.approx(47.3, abs=0.3)
