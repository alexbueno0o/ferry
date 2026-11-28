"""Two made-up databases for the demo and the tests.

`legacy` looks like an application that grew in Access for twenty years: PascalCase names with a
few typos, flags stored as -1 and 0, dates kept as text, text read twice as UTF-8, a column with
a space in its name, a relation that was never enforced (with orphans to prove it) and two tables
that point at each other. `model` is the new schema a team designed to replace it.
"""

from __future__ import annotations

import random
from datetime import date, datetime, timedelta
from pathlib import Path

import sqlalchemy as sa

FIRST = ["Northwind", "Aurora", "Kestrel", "Halvard", "Sable", "Orion", "Tamarind", "Lumen", "Meridian", "Corvid", "Atlas", "Juniper"]
LAST = ["Shipping", "Freight", "Lines", "Logistics", "Maritime", "Cargo", "Trading", "Carriers"]
PORTS = [
    ("Valencia", "ESVLC", "Spain"),
    ("Rotterdam", "NLRTM", "Netherlands"),
    ("Hamburg", "DEHAM", "Germany"),
    ("Antwerp", "BEANR", "Belgium"),
    ("Genoa", "ITGOA", "Italy"),
    ("Piraeus", "GRPIR", "Greece"),
    ("Le Havre", "FRLEH", "France"),
    ("Algeciras", "ESALG", "Spain"),
    ("Felixstowe", "GBFXT", "United Kingdom"),
    ("Gdańsk", "PLGDN", "Poland"),
    ("Santos", "BRSSZ", "Brazil"),
    ("Singapore", "SGSIN", "Singapore"),
    ("Shanghai", "CNSHA", "China"),
    ("Busan", "KRPUS", "South Korea"),
    ("Los Angeles", "USLAX", "United States"),
    ("Montréal", "CAMTR", "Canada"),
    ("Tanger Med", "MAPTM", "Morocco"),
    ("Durban", "ZADUR", "South Africa"),
]
GOODS = [
    "Ceramic tiles",
    "Citrus fruit",
    "Auto parts",
    "Olive oil",
    "Textiles",
    "Machinery",
    "Wine",
    "Furniture",
    "Steel coils",
    "Café beans",
]

LEGACY = """
CREATE TABLE Customers (
  IDCustomers INTEGER NOT NULL PRIMARY KEY,
  IDCustomers_Desc VARCHAR(80),
  Country VARCHAR(40),
  VIPClient SMALLINT NOT NULL DEFAULT 0,
  IDPorts_Home INTEGER REFERENCES Ports (IDPorts),
  CreationDate VARCHAR(20)
);
CREATE UNIQUE INDEX Customers_Name ON Customers (IDCustomers_Desc);
CREATE TABLE Ports (
  IDPorts INTEGER NOT NULL PRIMARY KEY,
  IDPorts_Desc VARCHAR(60) NOT NULL,
  UNLocode VARCHAR(5) NOT NULL,
  Country VARCHAR(40),
  IDCustomers_Owner INTEGER REFERENCES Customers (IDCustomers)
);
CREATE UNIQUE INDEX Ports_Code ON Ports (UNLocode);
CREATE TABLE Vessels (
  IDVessels INTEGER NOT NULL PRIMARY KEY,
  IDVessels_Desc VARCHAR(60) NOT NULL,
  IMO VARCHAR(10),
  IDCustomers INTEGER NOT NULL REFERENCES Customers (IDCustomers),
  Built DATE,
  GrossTonnage FLOAT
);
CREATE TABLE Voyages (
  IDVoyages INTEGER NOT NULL PRIMARY KEY,
  IDVessels INTEGER NOT NULL REFERENCES Vessels (IDVessels),
  IDPorts_From INTEGER NOT NULL REFERENCES Ports (IDPorts),
  IDPorts_To INTEGER NOT NULL REFERENCES Ports (IDPorts),
  Departure TIMESTAMP,
  Arrival TIMESTAMP,
  Notes TEXT
);
CREATE INDEX Voyages_Departure ON Voyages (Departure);
CREATE TABLE Cargo (
  IDCargo INTEGER NOT NULL PRIMARY KEY,
  IDVoyages INTEGER NOT NULL REFERENCES Voyages (IDVoyages),
  "Container Code" VARCHAR(11),
  IDCargo_Desc VARCHAR(60),
  WeightKg NUMERIC(12, 2),
  Hazardous SMALLINT NOT NULL DEFAULT 0,
  IMport_Date VARCHAR(10)
);
CREATE TABLE Invoices (
  IDInvoices INTEGER NOT NULL PRIMARY KEY,
  IDCustomers INTEGER REFERENCES Customers (IDCustomers),
  Amount NUMERIC(12, 2),
  "Date" VARCHAR(10),
  Paid SMALLINT NOT NULL DEFAULT 0
);
"""

MODEL = """
CREATE TABLE customers (
  id INTEGER NOT NULL PRIMARY KEY,
  name VARCHAR(120) NOT NULL,
  country VARCHAR(60),
  is_vip BOOLEAN NOT NULL DEFAULT FALSE,
  home_port_id INTEGER REFERENCES ports (id),
  created_on DATE
);
CREATE TABLE ports (
  id INTEGER NOT NULL PRIMARY KEY,
  name VARCHAR(80) NOT NULL,
  unlocode VARCHAR(5) NOT NULL UNIQUE,
  country VARCHAR(60),
  owner_id INTEGER REFERENCES customers (id)
);
CREATE TABLE vessels (
  id INTEGER NOT NULL PRIMARY KEY,
  name VARCHAR(80) NOT NULL,
  imo_number VARCHAR(10),
  customer_id INTEGER NOT NULL REFERENCES customers (id),
  built_on DATE,
  gross_tonnage NUMERIC(10, 1)
);
CREATE TABLE voyages (
  id INTEGER NOT NULL PRIMARY KEY,
  vessel_id INTEGER NOT NULL REFERENCES vessels (id),
  origin_port_id INTEGER NOT NULL REFERENCES ports (id),
  destination_port_id INTEGER NOT NULL REFERENCES ports (id),
  departs_at TIMESTAMP,
  arrives_at TIMESTAMP,
  notes TEXT
);
CREATE TABLE cargo_items (
  id INTEGER NOT NULL PRIMARY KEY,
  voyage_id INTEGER NOT NULL REFERENCES voyages (id),
  container_code VARCHAR(11),
  description VARCHAR(80),
  weight_kg NUMERIC(12, 2),
  is_hazardous BOOLEAN NOT NULL DEFAULT FALSE,
  imported_on DATE
);
CREATE TABLE invoices (
  id INTEGER NOT NULL PRIMARY KEY,
  customer_id INTEGER REFERENCES customers (id),
  amount NUMERIC(12, 2) NOT NULL,
  issued_on DATE,
  is_paid BOOLEAN NOT NULL DEFAULT FALSE,
  currency VARCHAR(3) NOT NULL
);
"""


CYCLE = "home_port_id INTEGER REFERENCES ports (id)"


PREFIXES = ["MV", "MSC", "CMA", "Ever"]
SUFFIXES = ["Star", "Spirit", "Bay", "Wave", "Crest"]


def run_script(path: Path, script: str) -> sa.Engine:
    if path.exists():
        path.unlink()
    return install(f"sqlite:///{path}", script)


def install(address: str, script: str) -> sa.Engine:
    """Runs a sample script on any engine, replacing what was there. Only SQLite accepts the
    reference to a table created later, so elsewhere the cycle is closed with ALTER TABLE;
    SQL Server gets its own words for yes/no, timestamps and long text."""
    engine = sa.create_engine(address)
    if engine.dialect.name != "sqlite":
        script = (
            script.replace(CYCLE, "home_port_id INTEGER")
            + ";ALTER TABLE customers ADD CONSTRAINT fk_home_port FOREIGN KEY (home_port_id) REFERENCES ports (id)"
        )
    if engine.dialect.name == "mssql":
        for standard, local in (("BOOLEAN NOT NULL DEFAULT FALSE", "BIT NOT NULL DEFAULT 0"), ("TIMESTAMP", "DATETIME2")):
            script = script.replace(standard, local)
        script = script.replace(" TEXT", " NVARCHAR(MAX)")
    existing = sa.MetaData()
    existing.reflect(engine)
    existing.drop_all(engine)
    with engine.begin() as conn:
        for statement in filter(str.strip, script.split(";")):
            conn.exec_driver_sql(statement)
    return engine


def legacy(path: Path, scale: int = 1, seed: int = 2026) -> Path:
    rng = random.Random(seed)
    engine = run_script(path, LEGACY)
    customers = [
        {
            "IDCustomers": n,
            "IDCustomers_Desc": None if n % 37 == 0 else f"{rng.choice(FIRST)} {rng.choice(LAST)} {n}",
            "Country": rng.choice(PORTS)[2],
            "VIPClient": -1 if rng.random() < 0.15 else 0,
            "IDPorts_Home": rng.randint(1, len(PORTS)),
            "CreationDate": (date(2004, 1, 1) + timedelta(days=rng.randint(0, 7000))).strftime("%d/%m/%Y"),
        }
        for n in range(1, 120 * scale + 1)
    ]
    ports = [
        {
            "IDPorts": n,
            "IDPorts_Desc": name,
            "UNLocode": code,
            "Country": country,
            "IDCustomers_Owner": rng.choice([None, rng.randint(1, len(customers))]),
        }
        for n, (name, code, country) in enumerate(PORTS, start=1)
    ]
    vessels = [
        {
            "IDVessels": n,
            "IDVessels_Desc": f"{rng.choice(PREFIXES)} {rng.choice(FIRST)} {rng.choice(SUFFIXES)}",
            "IMO": f"IMO{9000000 + n * 37}",
            "IDCustomers": rng.randint(1, len(customers)),
            "Built": date(1995 + rng.randint(0, 28), rng.randint(1, 12), 1),
            "GrossTonnage": round(rng.uniform(8000, 220000), 1),
        }
        for n in range(1, 80 * scale + 1)
    ]
    voyages, cargo = [], []
    start = datetime(2024, 1, 1, 6)
    for n in range(1, 1500 * scale + 1):
        a, b = rng.sample(range(1, len(PORTS) + 1), 2)
        leave = start + timedelta(hours=rng.randint(0, 24 * 680))
        note = rng.choice([None, "Delayed by weather.", "Crew change in port.", "CafÃ© beans on deck, keep dry.", "Inspection passed."])
        voyages.append(
            {
                "IDVoyages": n,
                "IDVessels": rng.randint(1, len(vessels)),
                "IDPorts_From": a,
                "IDPorts_To": b,
                "Departure": leave,
                "Arrival": leave + timedelta(hours=rng.randint(30, 900)),
                "Notes": note,
            }
        )
    for n in range(1, 9000 * scale + 1):
        cargo.append(
            {
                "IDCargo": n,
                "IDVoyages": rng.randint(1, len(voyages)),
                "Container Code": f"{rng.choice(['MSCU', 'MAEU', 'CMAU', 'HLXU'])}{rng.randint(1000000, 9999999)}"
                + (" " if n % 211 == 0 else ""),
                "IDCargo_Desc": rng.choice(GOODS),
                "WeightKg": round(rng.uniform(800, 28000), 2),
                "Hazardous": -1 if rng.random() < 0.07 else 0,
                "IMport_Date": (date(2024, 1, 1) + timedelta(days=rng.randint(0, 700))).isoformat() if n % 97 else "unknown",
            }
        )
    invoices = [
        {
            "IDInvoices": n,
            "IDCustomers": rng.randint(1, len(customers) + (8 if n % 50 == 0 else 0)),
            "Amount": round(rng.uniform(300, 95000), 2),
            "Date": (date(2024, 1, 1) + timedelta(days=rng.randint(0, 700))).strftime("%d/%m/%Y"),
            "Paid": -1 if rng.random() < 0.8 else 0,
        }
        for n in range(1, 1200 * scale + 1)
    ]
    meta = sa.MetaData()
    meta.reflect(engine)
    with engine.begin() as conn:
        for name, rows in (
            ("Ports", ports),
            ("Customers", customers),
            ("Vessels", vessels),
            ("Voyages", voyages),
            ("Cargo", cargo),
            ("Invoices", invoices),
        ):
            conn.execute(meta.tables[name].insert(), rows)
    engine.dispose()
    return path


def model(path: Path) -> Path:
    run_script(path, MODEL).dispose()
    return path
