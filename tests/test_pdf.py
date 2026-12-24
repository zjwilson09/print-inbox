"""Limits, trimming and PWG Raster."""

import io
import struct

import pypdfium2 as pdfium
import pytest

from custom_components.print_inbox import pdf

LETTER = (8.5, 11)


def make_pdf(*sizes):
    """Return a PDF with blank pages of the given sizes in points."""
    document = pdfium.PdfDocument.new()
    for size in sizes:
        document.new_page(*size)
    document.save(out := io.BytesIO())
    return out.getvalue()


def decode(raster):
    """Decode PWG Raster into [(width, height, pixels)]."""
    assert raster[:4] == b"RaS2"
    position, pages = 4, []
    while position < len(raster):
        width, height = struct.unpack_from(">II", raster, position + 372)
        position += 1796
        pixels = bytearray()
        while len(pixels) < width * height:
            repeat, row = raster[position] + 1, bytearray()
            position += 1
            while len(row) < width:
                code = raster[position]
                if code < 128:
                    row += raster[position + 1 : position + 2] * (code + 1)
                    position += 2
                else:
                    row += raster[position + 1 : position + 258 - code]
                    position += 258 - code
            assert len(row) == width
            pixels += row * repeat
        assert len(pixels) == width * height
        pages.append((width, height, bytes(pixels)))
    return pages


@pytest.mark.parametrize("dpi", [300, 600])
def test_raster_matches_the_rendered_page(dpi):
    data = pdf.test_page()
    raster, count = pdf.prepare(data, None, 20, LETTER, dpi)
    assert struct.unpack_from(">II", raster, 4 + 276) == (dpi, dpi)
    assert struct.unpack_from(">II", raster, 4 + 352) == (612, 792)
    ((width, height, pixels),) = decode(raster)
    assert (count, width, height) == (1, 17 * dpi // 2, 11 * dpi)
    expected = pdfium.PdfDocument(data)[0].render(scale=dpi / 72 - 1e-9, grayscale=True)
    assert expected.stride == width
    assert pixels == bytes(expected.buffer)
    assert 0 in pixels


@pytest.mark.parametrize(
    "size", [(14400, 14400), (792, 612), (595, 842), (100, 100), (1, 14400)]
)
def test_every_page_size_becomes_one_sheet(size):
    raster, _ = pdf.prepare(make_pdf(size), None, 20, LETTER, 300)
    assert [page[:2] for page in decode(raster)] == [(2550, 3300)]


def test_packing_worst_cases():
    row = bytes(range(256)) * 2 + b"\x05" * 300 + b"\x01\x01\x02" + b"\x09" * 129
    header = pdf._page_header(len(row), 1, 300, 1)
    packed = b"RaS2" + header + b"\x00" + pdf._pack(row)
    assert decode(packed) == [(len(row), 1, row)]


def test_page_range_trims_the_pdf():
    data = make_pdf(*[(100 + i, 200) for i in range(5)])
    output, count = pdf.prepare(data, [(2, 3), (5, 5)], 3, None)
    trimmed = pdfium.PdfDocument(output)
    assert count == 3
    assert [trimmed.get_page_size(i)[0] for i in range(3)] == [101, 102, 104]


def test_pdf_without_a_range_is_untouched():
    data = make_pdf((100, 100))
    assert pdf.prepare(data, None, 20, None) == (data, 1)


@pytest.mark.parametrize(
    ("data", "ranges", "message"),
    [
        (b"MZ not a pdf", None, "not a PDF"),
        (b"%PDF-1.4 garbage", None, "damaged"),
        (make_pdf(*[(9, 9)] * 3), None, "over the limit"),
        (make_pdf((9, 9)), [(1, 1)] * 3, "over the limit"),
        (make_pdf((9, 9)), [(2, 2)], "does not fit"),
        (make_pdf((9, 9)), [(0, 1)], "does not fit"),
        (make_pdf((9, 9), (9, 9)), [(2, 1)], "does not fit"),
    ],
)
def test_refused_documents(data, ranges, message):
    with pytest.raises(ValueError, match=message):
        pdf.prepare(data, ranges, 2, LETTER, 300)


def test_raster_size_is_capped(monkeypatch):
    monkeypatch.setattr(pdf, "MAX_RASTER_BYTES", 5000)
    with pytest.raises(ValueError, match="too detailed"):
        pdf.prepare(pdf.test_page(), None, 20, LETTER, 300)
