"""Ferry: moves databases between engines, built on Keel."""

from pathlib import Path

from keel import App, Menu, Role

from ferry.demo import PEOPLE
from ferry.demo import load as demo
from ferry.pages import router
from ferry.tables import ALL

__version__ = "1.0.0"

HERE = Path(__file__).parent
LOGO = (
    '<rect width="32" height="32" rx="8" class="logo-bg"/>'
    '<path d="M13 8.5h6.5v4.5H13z" class="logo-layer logo-layer-2"/>'
    '<path d="M6 14.5h20l-3.2 6H9.2z" class="logo-layer"/>'
    '<path d="M5.5 25c2 0 2-1.5 4-1.5s2 1.5 4 1.5 2-1.5 4-1.5 2 1.5 4 1.5 2-1.5 4-1.5" class="logo-wave"/>'
)
NAMES = [t.name for t in ALL]

app = App(
    "ferry",
    "Ferry",
    ALL,
    description="Captures, checks and moves databases from one engine to another, Access included",
    roles=(
        Role("Migration lead", {n: "CRUDEA" for n in NAMES}, "Connects databases and runs migrations"),
        Role(
            "Analyst",
            {
                "fy_databases": "RA",
                "fy_captures": "RE",
                "fy_tables": "RUE",
                "fy_columns": "RUE",
                "fy_relations": "RUE",
                "fy_indexes": "RE",
                "fy_audits": "CRE",
                "fy_findings": "RUE",
                "fy_plans": "CRUEA",
                "fy_plan_tables": "RUE",
                "fy_plan_columns": "RUE",
                "fy_runs": "RE",
                "fy_run_tables": "RE",
                "fy_run_events": "RE",
            },
            "Captures, checks and prepares plans; does not run them",
        ),
        Role("Viewer", {n: "RE" for n in NAMES}, "Reads everything, changes nothing"),
    ),
    menus=(
        Menu("Migrate", (("Overview", "/ferry"), "fy_databases", "fy_plans", "fy_runs")),
        Menu("Catalog", ("fy_tables", "fy_columns", "fy_relations", "fy_indexes", "fy_captures")),
        Menu("Health", ("fy_audits", "fy_findings", ("Requirements", "/ferry/doctor"))),
    ),
    router=router,
    templates=str(HERE / "templates"),
    static=str(HERE / "static"),
    demo=demo,
    home="/ferry",
    accent="#2f7fd8",
    logo=LOGO,
    stylesheet="ferry.css",
    screens={
        "/ferry": ("Overview", "fy_databases"),
        "/ferry/plans/new": ("New plan", "fy_plans:C"),
        "/ferry/doctor": ("Requirements", "fy_databases"),
    },
    accounts=tuple(
        (email, name, note)
        for (email, name, _s, _r), note in zip(
            PEOPLE,
            (
                "Superuser: sees and does everything",
                "Migration lead: connects databases and runs migrations",
                "Analyst: captures, checks and maps, but does not run",
                "Viewer: reads everything, changes nothing",
            ),
            strict=True,
        )
    ),
)
