# ====== Code Summary ======
# The judged queries of the fusion comparison and the corpus facade over them and the documents
# (fusion_documents.py). Every query names its gold document and its gold evidence (one slide bullet
# or one report sentence), so a hit counts only when it comes from the right file AND covers the
# evidence. Two thirds are answered by a slide (the shape where a PDF chunk was seen above the slide),
# one third by a PDF sentence (the control: long prose must still be found). Pure data, deterministic.

# ====== Standard Library Imports ======
from dataclasses import dataclass
from enum import StrEnum

# ====== Local Project Imports ======
from tests.rag_eval.fusion_documents import (
    ANNUAL,
    AUDIT,
    DECKS,
    ENERGY,
    HEATING,
    LIFTS,
    MANUAL,
    REPORTS,
    Report,
    SlideDeck,
)


class GoldKind(StrEnum):
    """Where a query's answer lives — the split the comparison reports separately."""

    SLIDE = "slide"
    PDF = "pdf"


@dataclass(frozen=True)
class JudgedQuery:
    """A query, the file that answers it and the exact passage a relevant hit must cover."""

    question: str
    filename: str
    evidence: str
    kind: GoldKind


# ====== Judged queries ======
QUERIES = (
    # 1. Answered by a slide (the shape of the observed defect).
    JudgedQuery(
        "How often are the gas boilers serviced?",
        HEATING,
        "Gas boilers are serviced every 6 months by the approved contractor",
        GoldKind.SLIDE,
    ),
    JudgedQuery(
        "By what date must the radiators on the upper floors be bled?",
        HEATING,
        "Radiators on floors 3 to 5 are bled before 15 October",
        GoldKind.SLIDE,
    ),
    JudgedQuery(
        "What temperature are offices kept at during the week?",
        HEATING,
        "Offices are held at 20 degrees on weekdays",
        GoldKind.SLIDE,
    ),
    JudgedQuery(
        "How much are rooms lowered at night?",
        HEATING,
        "Night setback lowers rooms to 16 degrees after 7 pm",
        GoldKind.SLIDE,
    ),
    JudgedQuery(
        "How quickly does an engineer arrive after a heating breakdown?",
        HEATING,
        "A heating breakdown gets an engineer on site within 4 hours",
        GoldKind.SLIDE,
    ),
    JudgedQuery(
        "What is the budget for heating maintenance?",
        HEATING,
        "The heating maintenance budget is 48,000 euros",
        GoldKind.SLIDE,
    ),
    JudgedQuery(
        "How often are the passenger lifts inspected?",
        LIFTS,
        "Each passenger lift is inspected by an accredited body every 4 months",
        GoldKind.SLIDE,
    ),
    JudgedQuery(
        "How fast is someone stuck in a lift freed?",
        LIFTS,
        "A trapped passenger is released within 30 minutes",
        GoldKind.SLIDE,
    ),
    JudgedQuery(
        "When is a lost badge deactivated?",
        LIFTS,
        "Lost badges are deactivated within 1 hour of the report",
        GoldKind.SLIDE,
    ),
    JudgedQuery(
        "Where do visitors get their pass?",
        LIFTS,
        "Visitors collect a day pass at the north lobby desk",
        GoldKind.SLIDE,
    ),
    JudgedQuery(
        "What happens when a fire door is left open?",
        LIFTS,
        "Fire doors held open for more than 2 minutes raise an alarm at security",
        GoldKind.SLIDE,
    ),
    JudgedQuery(
        "What lighting change is planned for the corridors?",
        ENERGY,
        "Corridor lighting moves to LED with presence sensors",
        GoldKind.SLIDE,
    ),
    JudgedQuery(
        "How much electricity will the roof solar panels produce?",
        ENERGY,
        "Roof panels on building A will produce about 120 MWh a year",
        GoldKind.SLIDE,
    ),
    JudgedQuery(
        "Which building is getting a heat pump?",
        ENERGY,
        "Building D replaces its oil boiler with an air-source heat pump",
        GoldKind.SLIDE,
    ),
    JudgedQuery(
        "What is the energy reduction target?",
        ENERGY,
        "Total energy use must fall by 15 percent against the 2024 baseline",
        GoldKind.SLIDE,
    ),
    JudgedQuery(
        "When does the switch-off campaign take place?",
        ENERGY,
        "A switch-off campaign runs every Friday afternoon",
        GoldKind.SLIDE,
    ),
    # 2. Answered by a PDF sentence (the control: long prose must still be found).
    JudgedQuery(
        "Which lifts were modernised this year?",
        ANNUAL,
        "Two lifts in building C were modernised with new drives and controllers in 2026.",
        GoldKind.PDF,
    ),
    JudgedQuery(
        "How long was the cleaning contract renewed for?",
        ANNUAL,
        "The cleaning contract was renewed for three years with a new supplier after an open "
        "tender.",
        GoldKind.PDF,
    ),
    JudgedQuery(
        "What recycling rate was reached?",
        ANNUAL,
        "the recycling rate reached 62 percent in 2026",
        GoldKind.PDF,
    ),
    JudgedQuery(
        "When does the heating season start and end?",
        MANUAL,
        "The heating season officially starts on 1 October and ends on 30 April.",
        GoldKind.PDF,
    ),
    JudgedQuery(
        "How often is the hot water tested for legionella?",
        MANUAL,
        "Legionella sampling is carried out every quarter on hot water outlets.",
        GoldKind.PDF,
    ),
    JudgedQuery(
        "How long are maintenance records kept?",
        MANUAL,
        "Maintenance records are kept for ten years in the facilities register.",
        GoldKind.PDF,
    ),
    JudgedQuery(
        "Why does building B lose so much heat?",
        AUDIT,
        "The audit found that building B loses most of its heat through single-glazed windows.",
        GoldKind.PDF,
    ),
    JudgedQuery(
        "When were the floor sub-meters installed?",
        AUDIT,
        "Sub-meters were installed on every floor of building A in 2025",
        GoldKind.PDF,
    ),
)


class FusionCorpus:
    """The fixed corpus of the fusion comparison: its decks, its reports and its judged queries."""

    decks: tuple[SlideDeck, ...] = DECKS
    reports: tuple[Report, ...] = REPORTS
    queries: tuple[JudgedQuery, ...] = QUERIES

    @classmethod
    def filenames(cls) -> list[str]:
        """Every document's filename, decks first."""
        return [deck.filename for deck in cls.decks] + [report.filename for report in cls.reports]

    @classmethod
    def text_of(cls, filename: str) -> str:
        """The whole visible text of one document (titles, headings, bullets, paragraphs)."""
        for deck in cls.decks:
            if deck.filename == filename:
                return "\n".join("\n".join((slide.title, *slide.bullets)) for slide in deck.slides)
        for report in cls.reports:
            if report.filename == filename:
                return "\n".join(
                    "\n".join((section.heading, *section.paragraphs)) for section in report.sections
                )
        raise KeyError(f"no document named {filename!r} in the fusion corpus")


__all__ = ["FusionCorpus", "GoldKind", "JudgedQuery"]
