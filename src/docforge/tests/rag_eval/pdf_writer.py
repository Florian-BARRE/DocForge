# ====== Code Summary ======
# A minimal, dependency-free PDF writer for the fusion corpus's reports. It lays a title, headings
# and wrapped prose paragraphs on A4 pages in the standard Helvetica fonts (no embedding, so the
# file is a few kilobytes) and emits real text objects, which is what a PDF parser extracts. Enough
# for a fictitious report a text-layer parser reads; not a general PDF library. Output is
# byte-for-byte deterministic (no dates, no ids).

# ====== Standard Library Imports ======
import textwrap

# ====== Local Project Imports ======
from tests.rag_eval.fusion_documents import Report

# A4 in points, a one-inch margin, and the three text styles: (font resource, size, leading).
_PAGE_WIDTH, _PAGE_HEIGHT = 595, 842
_MARGIN = 72
_TITLE = ("F2", 18, 28)
_HEADING = ("F2", 13, 22)
_BODY = ("F1", 11, 15)
# Helvetica 11 pt averages ~5.5 pt per character: 85 characters fill the 451 pt text width.
_WRAP = 85


class PdfWriter:
    """Renders one ``Report`` to the bytes of a text-layer PDF."""

    def render(self, report: Report) -> bytes:
        """
        Lay out the report and serialise it.

        Args:
            report (Report): The report to render (ASCII text only).

        Returns:
            bytes: A complete PDF file.

        Raises:
            ValueError: A text holds a non-ASCII character the standard font encoding cannot carry.
        """
        # 1. The report as styled lines, in reading order.
        lines: list[tuple[tuple[str, int, int], str]] = [(_TITLE, report.title)]
        for section in report.sections:
            lines.append((_HEADING, section.heading))
            for paragraph in section.paragraphs:
                lines.extend((_BODY, line) for line in textwrap.wrap(paragraph, _WRAP))
        # 2. Paged content streams, then the object graph around them.
        return self.__serialise(self.__paginate(lines))

    @staticmethod
    def __escape(text: str) -> str:
        """Escape a text for a PDF literal string, refusing what the font encoding cannot show."""
        if not text.isascii():
            raise ValueError(f"the PDF writer only carries ASCII text: {text!r}")
        return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    def __paginate(self, lines: list[tuple[tuple[str, int, int], str]]) -> list[str]:
        """Place the lines top-down, opening a new page when the bottom margin is reached."""
        pages: list[list[str]] = [[]]
        y = _PAGE_HEIGHT - _MARGIN
        for (font, size, leading), text in lines:
            if y - leading < _MARGIN:
                pages.append([])
                y = _PAGE_HEIGHT - _MARGIN
            y -= leading
            pages[-1].append(f"BT /{font} {size} Tf {_MARGIN} {y} Td ({self.__escape(text)}) Tj ET")
        return ["\n".join(page) for page in pages]

    @staticmethod
    def __serialise(contents: list[str]) -> bytes:
        """Write the catalog, the page tree, two fonts and one page + stream per content."""
        # 1. Objects 1-4 are fixed; each page then takes two numbers (page, content stream).
        page_ids = [5 + 2 * index for index in range(len(contents))]
        kids = " ".join(f"{page_id} 0 R" for page_id in page_ids)
        objects = [
            "<< /Type /Catalog /Pages 2 0 R >>",
            f"<< /Type /Pages /Kids [{kids}] /Count {len(contents)} >>",
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>",
        ]
        for page_id, content in zip(page_ids, contents, strict=True):
            objects.append(
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {_PAGE_WIDTH} {_PAGE_HEIGHT}] "
                f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents {page_id + 1} 0 R >>"
            )
            objects.append(f"<< /Length {len(content)} >>\nstream\n{content}\nendstream")
        # 2. The body, with each object's byte offset recorded for the cross-reference table.
        out = bytearray(b"%PDF-1.4\n")
        offsets = []
        for number, body in enumerate(objects, start=1):
            offsets.append(len(out))
            out += f"{number} 0 obj\n{body}\nendobj\n".encode("latin-1")
        xref_at = len(out)
        out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("latin-1")
        out += "".join(f"{offset:010d} 00000 n \n" for offset in offsets).encode("latin-1")
        out += (
            f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_at}\n%%EOF\n"
        ).encode("latin-1")
        return bytes(out)


__all__ = ["PdfWriter"]
