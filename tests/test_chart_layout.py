from pathlib import Path

from PIL import Image

from icc_profiler import chart_layout
from icc_profiler.chart_layout import Layout


def test_page_sizes():
    assert chart_layout.page_size_mm("A3") == (297.0, 420.0)
    assert chart_layout.page_size_mm("letterR") == (279.4, 215.9)
    assert chart_layout.page_size_mm("200x300.5") == (200.0, 300.5)
    assert chart_layout.page_size_mm("huge") is None


def test_margin_from_args():
    assert chart_layout.margin_mm([]) == (6.0, False)
    assert chart_layout.margin_mm(["-m10"]) == (10.0, False)
    assert chart_layout.margin_mm(["-M", "4"]) == (4.0, True)


def fake_probe(calls):
    """A printtarg stand-in: 15mm rows below a 20mm header, 15mm strips
    after a 30mm left part, 254 patches, one page while they fit."""

    def probe(w, h):
        calls.append((w, h))
        steps = int((h - 20) // 15)
        strips_fit = int((w - 30) // 15)
        if steps < 1 or strips_fit < 1:
            return None
        strips = -(-254 // steps)
        pages = -(-strips // strips_fit)
        return Layout((steps, pages, str(min(strips, strips_fit))))

    return probe


def test_fit_page_rounds_strips_down_and_shrinks_to_the_chart():
    calls = []
    probe = fake_probe(calls)
    current = probe(297, 420)
    assert current.steps == 26
    w, h = chart_layout.fit_page((297, 420), current, 5, probe)
    assert probe(w, h).steps == 25 and probe(w, h)[1] == 1
    assert h == 20 + 25 * 15  # the smallest page that still holds 25
    assert probe(w - 1, h) != probe(w, h)
    assert len(calls) < 40


def test_fit_page_without_rounding_keeps_the_strip_length():
    probe = fake_probe([])
    current = probe(297, 420)
    w, h = chart_layout.fit_page((297, 420), current, 0, probe)
    assert probe(w, h).steps == 26


def test_finish_pages_paints_lines_and_centers(tmp_path: Path):
    base = tmp_path / "chart"
    dpi = 50
    # A 100x60mm printtarg page (margin in the TIFF) with two touching boxes.
    Image.new("CMYK", (round(100 / 25.4 * dpi), round(60 / 25.4 * dpi)), (255, 0, 0, 0)).save(
        base.with_suffix(".tif"), dpi=(dpi, dpi)
    )
    base.with_suffix(".cht").write_text(
        "BOXES 2\n"
        "  X A1 A1 _ _ 20 20 10 10 0 0\n"
        "  X A2 A2 _ _ 20 20 10 30 0 0\n"
    )
    chart_layout.finish_pages(base, (210, 297), 6.0, True, 1.0, True)
    with Image.open(base.with_suffix(".tif")) as im:
        assert im.size == (round(210 / 25.4 * dpi), round(297 / 25.4 * dpi))
        ox = (im.width - round(100 / 25.4 * dpi)) // 2
        oy = (im.height - round(60 / 25.4 * dpi)) // 2
        px = lambda x_mm, y_mm: im.getpixel((ox + round(x_mm / 25.4 * dpi), oy + round(y_mm / 25.4 * dpi)))  # noqa: E731
        assert px(20, 30) == (0, 0, 0, 0)  # the seam between A1 and A2 is white
        assert px(20, 20) == (255, 0, 0, 0)  # the middle of A1 isn't
        assert im.getpixel((0, 0)) == (0, 0, 0, 0)  # paper around the chart
