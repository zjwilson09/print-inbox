"""Check, trim and rasterize PDFs. Blocking: run in the executor."""

from contextlib import closing
from io import BytesIO
from itertools import groupby
import re
import struct

import pypdfium2 as pdfium

MAX_RASTER_BYTES = 200 * 1024 * 1024  # protects small machines from huge scans
_RUN = re.compile(rb"(.)\1\1+", re.DOTALL)


def prepare(
    data: bytes,
    ranges: list[tuple[int, int]] | None,
    max_pages: int,
    raster_inches: tuple[float, float] | None = None,
    dpi: int | None = None,
) -> tuple[bytes, int]:
    """Return (document, page count): a PDF, or PWG Raster if a paper size is given.

    Raises ValueError with a message for the user.
    """
    if b"%PDF-" not in data[:1024]:
        raise ValueError("The attachment is not a PDF")
    try:
        with closing(pdfium.PdfDocument(data)) as pdf:
            pages = _select(len(pdf), ranges, max_pages)
            if raster_inches:
                pdf.init_forms()  # so filled-in form fields are printed
                raster = bytearray(b"RaS2")
                for i in pages:
                    raster += _raster_page(pdf[i], raster_inches, dpi, len(pages))
                    if len(raster) > MAX_RASTER_BYTES:
                        raise ValueError(
                            "The pages are too detailed to print together. "
                            "Send fewer pages at a time"
                        )
                return bytes(raster), len(pages)
            if ranges is None:
                return data, len(pages)
            with closing(pdfium.PdfDocument.new()) as trimmed:
                trimmed.import_pages(pdf, pages)
                trimmed.save(out := BytesIO())
                return out.getvalue(), len(pages)
    except pdfium.PdfiumError as err:
        raise ValueError("The PDF is damaged or password-protected") from err


def _select(
    count: int, ranges: list[tuple[int, int]] | None, max_pages: int
) -> list[int]:
    """Return zero-based page indexes, checking limits before building the list."""
    if ranges is None:
        ranges = [(1, count)]
    if any(not 1 <= first <= last <= count for first, last in ranges):
        raise ValueError(f"That page range does not fit a PDF with {count} page(s)")
    if (total := sum(last - first + 1 for first, last in ranges)) > max_pages:
        raise ValueError(f"{total} pages is over the limit ({max_pages} left)")
    return [i for first, last in ranges for i in range(first - 1, last)]


def _raster_page(
    page: pdfium.PdfPage, inches: tuple[float, float], dpi: int, total: int
) -> bytes:
    """Render one page centered on the paper: shrink to fit, never enlarge."""
    width, height = (round(side * dpi) for side in inches)
    page_width, page_height = page.get_size()
    landscape = page_width > page_height
    if landscape:
        page_width, page_height = page_height, page_width
    # Bounds the bitmap to the paper, however large the PDF says its page is
    scale = min(dpi / 72, width / page_width, height / page_height)
    scale *= 1 - 1e-9  # render() rounds up, so avoid 5100.0000001 becoming 5101
    bitmap = page.render(scale=scale, rotation=90 if landscape else 0, grayscale=True)
    pixels, stride = bytes(bitmap.buffer), bitmap.stride
    columns, lines = min(bitmap.width, width), min(bitmap.height, height)
    page.close()

    left, top = (width - columns) // 2, (height - lines) // 2
    before, after = b"\xff" * left, b"\xff" * (width - columns - left)
    blank = b"\xff" * width
    rows = [blank] * top
    rows += [
        before + pixels[y * stride : y * stride + columns] + after for y in range(lines)
    ]
    rows += [blank] * (height - top - lines)

    out = bytearray(_page_header(width, height, dpi, total))
    for row, same in groupby(rows):
        packed, repeat = _pack(row), len(list(same))
        while repeat > 0:
            out.append(min(repeat, 256) - 1)
            out += packed
            repeat -= 256
    return bytes(out)


def _pack(row: bytes) -> bytes:
    """PackBits variant of PWG 5102.4: 0-127 repeats a pixel, 129-255 copies pixels."""
    out, position = bytearray(), 0

    def copy(pixels: bytes) -> None:
        for i in range(0, len(pixels), 128):
            chunk = pixels[i : i + 128]
            out.append(257 - len(chunk) if len(chunk) > 1 else 0)
            out.extend(chunk)

    for run in _RUN.finditer(row):
        copy(row[position : run.start()])
        length, position = run.end() - run.start(), run.end()
        while length > 0:
            out.extend((min(length, 128) - 1, run[1][0]))
            length -= 128
    copy(row[position:])
    return bytes(out)


def _page_header(width: int, height: int, dpi: int, total: int) -> bytes:
    """Build the 1796-byte page header of PWG 5102.4 (8-bit sGray, one-sided)."""
    header = bytearray(1796)
    header[0:9] = b"PwgRaster"
    fields = {
        276: dpi,  # HWResolution x, y
        280: dpi,
        340: 1,  # NumCopies
        352: round(width * 72 / dpi),  # PageSize in points
        356: round(height * 72 / dpi),
        372: width,
        376: height,
        384: 8,  # BitsPerColor
        388: 8,  # BitsPerPixel
        392: width,  # BytesPerLine
        400: 18,  # ColorSpace: sGray
        420: 1,  # NumColors
        452: total,  # TotalPageCount
        456: 1,  # CrossFeedTransform
        460: 1,  # FeedTransform
        480: 0xFFFFFF,  # AlternatePrimary
    }
    for offset, value in fields.items():
        struct.pack_into(">I", header, offset, value)
    return bytes(header)


def test_page() -> bytes:
    """Return a one-page Letter PDF."""
    content = (
        b"36 36 540 720 re S BT /F 28 Tf 72 680 Td (Print Inbox test page) Tj "
        b"/F 14 Tf 0 -36 Td (If you can read this, printing works.) Tj ET"
    )
    objects = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R"
        b"/Resources<</Font<</F 5 0 R>>>>>>",
        b"<</Length %d>>stream\n%s\nendstream" % (len(content), content),
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
    ]
    out, xref = bytearray(b"%PDF-1.4\n"), b"0000000000 65535 f \n"
    for number, body in enumerate(objects, 1):
        xref += b"%010d 00000 n \n" % len(out)
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    start = len(out)
    out += b"xref\n0 6\n%strailer\n<</Size 6/Root 1 0 R>>\n" % xref
    out += b"startxref\n%d\n%%%%EOF\n" % start
    return bytes(out)
