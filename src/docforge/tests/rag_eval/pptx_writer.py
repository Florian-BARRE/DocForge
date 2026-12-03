# ====== Code Summary ======
# A minimal, dependency-free PowerPoint (.pptx) writer for the fusion corpus's slide decks. A .pptx
# is a zip of OOXML parts; this writes the smallest package an Office reader opens: one slide master,
# one layout, one theme, and per slide a TITLE placeholder plus a BODY placeholder holding one
# paragraph per bullet. Shapes carry explicit positions, so nothing depends on inheritance from the
# layout. Output is byte-for-byte deterministic (fixed zip timestamps, no document properties).

# ====== Standard Library Imports ======
import io
import zipfile
from xml.sax.saxutils import escape

# ====== Local Project Imports ======
from tests.rag_eval.fusion_documents import Slide, SlideDeck

_NS = (
    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
    'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"'
)
_HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_CT = "application/vnd.openxmlformats-officedocument"
_EMPTY_TREE = (
    '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/>'
)
_COLOURS = ("dk1", "lt1", "dk2", "lt2", *(f"accent{i}" for i in range(1, 7)), "hlink", "folHlink")
_THEME = (
    f'<a:theme {_NS} name="Plain"><a:themeElements><a:clrScheme name="Plain">'
    + "".join(f'<a:{name}><a:srgbClr val="000000"/></a:{name}>' for name in _COLOURS)
    + '</a:clrScheme><a:fontScheme name="Plain">'
    + '<a:majorFont><a:latin typeface="Arial"/><a:ea typeface=""/><a:cs typeface=""/></a:majorFont>'
    + '<a:minorFont><a:latin typeface="Arial"/><a:ea typeface=""/><a:cs typeface=""/></a:minorFont>'
    + '</a:fontScheme><a:fmtScheme name="Plain">'
    + "<a:fillStyleLst>"
    + '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>' * 3
    + "</a:fillStyleLst><a:lnStyleLst>"
    + '<a:ln w="9525"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln>' * 3
    + "</a:lnStyleLst><a:effectStyleLst>"
    + "<a:effectStyle><a:effectLst/></a:effectStyle>" * 3
    + "</a:effectStyleLst><a:bgFillStyleLst>"
    + '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>' * 3
    + "</a:bgFillStyleLst></a:fmtScheme></a:themeElements></a:theme>"
)
_MASTER = (
    f"<p:sldMaster {_NS}><p:cSld><p:spTree>{_EMPTY_TREE}</p:spTree></p:cSld>"
    '<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" '
    'accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" '
    'folHlink="folHlink"/>'
    '<p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="rId1"/></p:sldLayoutIdLst></p:sldMaster>'
)
_LAYOUT = (
    f'<p:sldLayout {_NS} type="obj"><p:cSld name="Title and Content"><p:spTree>{_EMPTY_TREE}'
    "</p:spTree></p:cSld></p:sldLayout>"
)


class PptxWriter:
    """Renders one ``SlideDeck`` to the bytes of a .pptx package."""

    def render(self, deck: SlideDeck) -> bytes:
        """
        Build the package: the fixed parts, then one slide part (and its relationships) per slide.

        Args:
            deck (SlideDeck): The deck to render.

        Returns:
            bytes: A complete .pptx file.
        """
        # 1. The parts, keyed by their path inside the package, in a stable order.
        count = len(deck.slides)
        parts = {
            "[Content_Types].xml": self.__content_types(count),
            "_rels/.rels": self.__rels([("officeDocument", "ppt/presentation.xml")]),
            "ppt/presentation.xml": self.__presentation(count),
            "ppt/_rels/presentation.xml.rels": self.__rels(
                [("slideMaster", "slideMasters/slideMaster1.xml"), ("theme", "theme/theme1.xml")]
                + [("slide", f"slides/slide{index}.xml") for index in range(1, count + 1)]
            ),
            "ppt/slideMasters/slideMaster1.xml": _HEAD + _MASTER,
            "ppt/slideMasters/_rels/slideMaster1.xml.rels": self.__rels(
                [
                    ("slideLayout", "../slideLayouts/slideLayout1.xml"),
                    ("theme", "../theme/theme1.xml"),
                ]
            ),
            "ppt/slideLayouts/slideLayout1.xml": _HEAD + _LAYOUT,
            "ppt/slideLayouts/_rels/slideLayout1.xml.rels": self.__rels(
                [("slideMaster", "../slideMasters/slideMaster1.xml")]
            ),
            "ppt/theme/theme1.xml": _HEAD + _THEME,
        }
        for index, slide in enumerate(deck.slides, start=1):
            parts[f"ppt/slides/slide{index}.xml"] = self.__slide(slide)
            parts[f"ppt/slides/_rels/slide{index}.xml.rels"] = self.__rels(
                [("slideLayout", "../slideLayouts/slideLayout1.xml")]
            )
        # 2. Zip them with a fixed timestamp so the same deck always yields the same bytes.
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, xml in parts.items():
                archive.writestr(zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0)), xml)
        return buffer.getvalue()

    @staticmethod
    def __rels(targets: list[tuple[str, str]]) -> str:
        """A relationships part: one ``rId<n>`` per (relationship type, target), in order."""
        rows = "".join(
            f'<Relationship Id="rId{index}" Type="{_REL}/{kind}" Target="{target}"/>'
            for index, (kind, target) in enumerate(targets, start=1)
        )
        return (
            f"{_HEAD}<Relationships "
            f'xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{rows}'
            "</Relationships>"
        )

    @staticmethod
    def __content_types(count: int) -> str:
        """The content-type map: the defaults plus one override per non-default part."""
        overrides = [
            ("/ppt/presentation.xml", "presentationml.presentation.main+xml"),
            ("/ppt/slideMasters/slideMaster1.xml", "presentationml.slideMaster+xml"),
            ("/ppt/slideLayouts/slideLayout1.xml", "presentationml.slideLayout+xml"),
            ("/ppt/theme/theme1.xml", "theme+xml"),
        ] + [(f"/ppt/slides/slide{i}.xml", "presentationml.slide+xml") for i in range(1, count + 1)]
        rows = "".join(
            f'<Override PartName="{name}" ContentType="{_CT}.{kind}"/>' for name, kind in overrides
        )
        return (
            f'{_HEAD}<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" '
            'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            f'<Default Extension="xml" ContentType="application/xml"/>{rows}</Types>'
        )

    @staticmethod
    def __presentation(count: int) -> str:
        """The presentation part: the master, the slide list (rId3 onwards) and a 4:3 page."""
        slides = "".join(
            f'<p:sldId id="{255 + index}" r:id="rId{index + 2}"/>' for index in range(1, count + 1)
        )
        return (
            f"{_HEAD}<p:presentation {_NS}>"
            '<p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst>'
            f'<p:sldIdLst>{slides}</p:sldIdLst><p:sldSz cx="9144000" cy="6858000"/>'
            '<p:notesSz cx="6858000" cy="9144000"/></p:presentation>'
        )

    @staticmethod
    def __shape(
        shape_id: int, placeholder: str, y: int, height: int, lines: tuple[str, ...]
    ) -> str:
        """One placeholder text shape at a fixed position, one paragraph per line."""
        paragraphs = "".join(
            f'<a:p><a:r><a:rPr lang="en-US"/><a:t>{escape(line)}</a:t></a:r></a:p>'
            for line in lines
        )
        return (
            f'<p:sp><p:nvSpPr><p:cNvPr id="{shape_id}" name="Placeholder {shape_id}"/><p:cNvSpPr/>'
            f"<p:nvPr>{placeholder}</p:nvPr></p:nvSpPr><p:spPr><a:xfrm>"
            f'<a:off x="457200" y="{y}"/><a:ext cx="8229600" cy="{height}"/></a:xfrm></p:spPr>'
            f"<p:txBody><a:bodyPr/><a:lstStyle/>{paragraphs}</p:txBody></p:sp>"
        )

    def __slide(self, slide: Slide) -> str:
        """A slide part: its title placeholder above its body placeholder."""
        title = self.__shape(2, '<p:ph type="title"/>', 274638, 1143000, (slide.title,))
        body = self.__shape(3, '<p:ph idx="1"/>', 1600200, 4525963, slide.bullets)
        return (
            f"{_HEAD}<p:sld {_NS}><p:cSld><p:spTree>{_EMPTY_TREE}{title}{body}</p:spTree>"
            "</p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sld>"
        )


__all__ = ["PptxWriter"]
