# ====== Code Summary ======
# The fictitious DOCUMENTS of the fusion comparison: three slide decks and three PDF reports about the
# facilities of an invented campus. The decks carry a few short bullets per slide (a thin dense vector,
# the contextual prefix weighing more); the reports are long prose reusing the same vocabulary
# (heating, maintenance, boilers, lifts, badges, energy) without stating the facts the slides hold —
# the shape where a long off-topic PDF chunk can outrank the slide that answers. Pure data, ASCII only
# (the stdlib PDF writer uses a standard Type 1 font); every name and number is invented.

# ====== Standard Library Imports ======
from dataclasses import dataclass


@dataclass(frozen=True)
class Slide:
    """One slide: a title and its short bullets."""

    title: str
    bullets: tuple[str, ...]


@dataclass(frozen=True)
class SlideDeck:
    """One presentation, written as a .pptx file named ``filename``."""

    filename: str
    title: str
    slides: tuple[Slide, ...]


@dataclass(frozen=True)
class ReportSection:
    """One heading of a PDF report and its prose paragraphs."""

    heading: str
    paragraphs: tuple[str, ...]


@dataclass(frozen=True)
class Report:
    """One long prose report, written as a .pdf file named ``filename``."""

    filename: str
    title: str
    sections: tuple[ReportSection, ...]


# ====== Slide decks ======
HEATING = "heating_maintenance_kickoff.pptx"
LIFTS = "lifts_and_access_review.pptx"
ENERGY = "energy_savings_plan.pptx"

DECKS = (
    SlideDeck(
        HEATING,
        "Heating maintenance kick-off",
        (
            Slide("Heating maintenance kick-off", ("Facilities team, autumn season",)),
            Slide(
                "Boiler servicing",
                (
                    "Gas boilers are serviced every 6 months by the approved contractor",
                    "Service visits are booked for March and September",
                ),
            ),
            Slide(
                "Radiator bleeding",
                (
                    "Radiators on floors 3 to 5 are bled before 15 October",
                    "Report a cold radiator through the helpdesk form",
                ),
            ),
            Slide(
                "Thermostat setpoints",
                (
                    "Offices are held at 20 degrees on weekdays",
                    "Night setback lowers rooms to 16 degrees after 7 pm",
                ),
            ),
            Slide(
                "Contractor call-out",
                (
                    "A heating breakdown gets an engineer on site within 4 hours",
                    "Out-of-hours calls go to the duty manager first",
                ),
            ),
            Slide("Season budget", ("The heating maintenance budget is 48,000 euros",)),
        ),
    ),
    SlideDeck(
        LIFTS,
        "Lifts and access control review",
        (
            Slide("Lifts and access control review", ("Security and facilities, quarterly",)),
            Slide(
                "Lift inspections",
                ("Each passenger lift is inspected by an accredited body every 4 months",),
            ),
            Slide("Entrapment response", ("A trapped passenger is released within 30 minutes",)),
            Slide("Badge readers", ("Lost badges are deactivated within 1 hour of the report",)),
            Slide("Visitor access", ("Visitors collect a day pass at the north lobby desk",)),
            Slide(
                "Door alarms",
                ("Fire doors held open for more than 2 minutes raise an alarm at security",),
            ),
        ),
    ),
    SlideDeck(
        ENERGY,
        "Energy savings plan",
        (
            Slide("Energy savings plan", ("Sustainability working group",)),
            Slide("LED retrofit", ("Corridor lighting moves to LED with presence sensors",)),
            Slide("Solar panels", ("Roof panels on building A will produce about 120 MWh a year",)),
            Slide(
                "Heat pumps", ("Building D replaces its oil boiler with an air-source heat pump",)
            ),
            Slide(
                "Targets", ("Total energy use must fall by 15 percent against the 2024 baseline",)
            ),
            Slide("Staff campaign", ("A switch-off campaign runs every Friday afternoon",)),
        ),
    ),
)

# ====== PDF reports ======
ANNUAL = "annual_facilities_report.pdf"
MANUAL = "building_operations_manual.pdf"
AUDIT = "energy_audit_findings.pdf"

REPORTS = (
    Report(
        ANNUAL,
        "Annual facilities report",
        (
            ReportSection(
                "Heating and ventilation",
                (
                    "Heating maintenance remained the largest share of reactive work orders this "
                    "year. The contractor attended boiler faults in every building, and complaints "
                    "about cold offices and radiators peaked in November when the weather turned. "
                    "Most heating breakdowns were traced to worn valves and to pressure losses in "
                    "the older circuits, which the maintenance team now checks during each visit.",
                    "Ventilation units were cleaned as planned and the filters of the air handling "
                    "plant were replaced on schedule. Occupants still report that some rooms feel "
                    "stuffy in the afternoon, and the team will review the airflow settings with "
                    "the contractor before the next heating season begins.",
                ),
            ),
            ReportSection(
                "Lifts and vertical transport",
                (
                    "Lift availability stayed high across the campus despite an ageing fleet. Two "
                    "lifts in building C were modernised with new drives and controllers in 2026. "
                    "Inspections, call-outs and passenger complaints are logged in the maintenance "
                    "register, and the access control team shares badge reader faults with the "
                    "same contractor when a lift lobby is affected.",
                ),
            ),
            ReportSection(
                "Cleaning and waste",
                (
                    "The cleaning contract was renewed for three years with a new supplier after an "
                    "open tender. Waste sorting improved steadily and the recycling rate reached 62 "
                    "percent in 2026, helped by new bins on every floor and a short staff campaign "
                    "about separating paper, plastics and food waste in the kitchens.",
                ),
            ),
        ),
    ),
    Report(
        MANUAL,
        "Building operations manual",
        (
            ReportSection(
                "Heating plant operation",
                (
                    "The heating season officially starts on 1 October and ends on 30 April. Before "
                    "the start of the season the maintenance team checks every boiler, every "
                    "circulation pump and the pressure of each heating circuit, then records the "
                    "readings. Thermostats and radiator valves are tested room by room so that "
                    "offices reach a comfortable temperature on the first cold morning.",
                ),
            ),
            ReportSection(
                "Water quality",
                (
                    "Legionella sampling is carried out every quarter on hot water outlets. Outlets "
                    "that are rarely used are flushed weekly by the cleaning team, and any positive "
                    "sample triggers a disinfection of the affected circuit by the contractor.",
                ),
            ),
            ReportSection(
                "Maintenance records",
                (
                    "Maintenance records are kept for ten years in the facilities register. Every "
                    "work order, inspection report and contractor certificate is filed against the "
                    "asset it concerns, so that boilers, lifts, fire doors and badge readers each "
                    "have a complete maintenance history that an auditor can review.",
                ),
            ),
        ),
    ),
    Report(
        AUDIT,
        "Energy audit findings",
        (
            ReportSection(
                "Heating losses",
                (
                    "The audit found that building B loses most of its heat through single-glazed "
                    "windows. Heating demand per square metre there is far above the campus "
                    "average, and the boiler runs for long periods even in mild weather. Better "
                    "maintenance of the heating plant alone would not close this gap.",
                ),
            ),
            ReportSection(
                "Metering and lighting",
                (
                    "Sub-meters were installed on every floor of building A in 2025, which made the "
                    "lighting and heating consumption of each floor visible for the first time. "
                    "Lighting in corridors and stairwells stays on through the night, and the "
                    "auditors recommend sensors and a review of the energy savings targets.",
                ),
            ),
        ),
    ),
)


__all__ = [
    "AUDIT",
    "ANNUAL",
    "DECKS",
    "ENERGY",
    "HEATING",
    "LIFTS",
    "MANUAL",
    "REPORTS",
    "Report",
    "ReportSection",
    "Slide",
    "SlideDeck",
]
