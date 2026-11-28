"""Ferry's screens: overview, database explorer, capture, health report, plan workspace and live runs."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import sqlalchemy as sa
from fastapi import APIRouter, Depends
from fastapi.responses import Response
from keel.errors import Forbidden, Invalid, NotFound
from keel.web import trail
from keel.web.kernel import Web, form_of, signed_in
from starlette.background import BackgroundTask
from starlette.datastructures import FormData

from ferry import doctor, files, health, package, planning, runs, store
from ferry.config import Config
from ferry.diagram import layout
from ferry.engine import catalog
from ferry.engine.connect import ENGINES, first_line, open_engine
from ferry.engine.mapping import risk
from ferry.engine.order import load_order
from ferry.engine.schema import DIALECTS, script

router = APIRouter(prefix="/ferry")
FLOW = ("Connect", "Capture", "Check", "Map", "Order", "Move")
TABS = {"tables": "1 · Tables", "columns": "2 · Columns", "order": "3 · Order", "run": "4 · Run"}


def one(web: Web, table: str, record_id: int) -> Any:
    return web.repo.require(table, record_id)


def rows(web: Web, query: sa.Select) -> list[Any]:
    return list(web.conn.execute(query).all())


def can_run(web: Web, table: str, code: str) -> bool:
    return web.access.can_action(table, code)


# Overview


@router.get("")
def overview(web: Web = Depends(signed_in)) -> Response:
    web.need("fy_databases")
    t = web.registry.tables
    repo = web.repo
    databases = rows(web, repo.select("fy_databases").order_by(t["fy_databases"].c.name))
    plans = rows(web, repo.select("fy_plans").order_by(t["fy_plans"].c.id.desc()))
    recent = rows(web, repo.select("fy_runs").order_by(t["fy_runs"].c.id.desc()).limit(6)) if web.access.can("fy_runs", "R") else []
    names = repo.labels("fy_databases", [d.id for d in databases])
    plan_names = repo.labels("fy_plans", [r.plan_id for r in recent])
    step = 0 if not databases else 1 if not any(d.captured_at for d in databases) else 3 if not plans else 5 if not recent else 6
    return web.render(
        "ferry/overview.html",
        trail=trail.app_home(web, "ferry"),
        databases=databases,
        plans=plans,
        recent=recent,
        names=names,
        plan_names=plan_names,
        flow=FLOW,
        step=step,
        engines=ENGINES,
    )


# Databases


@router.get("/databases/{database_id:int}")
def explore(database_id: int, web: Web = Depends(signed_in)) -> Response:
    db = one(web, "fy_databases", database_id)
    t = web.registry.tables
    tables = store.snapshot(web.conn, web.registry, database_id)
    ids = store.table_ids(web.conn, web.registry, database_id)
    last = health.latest(web.conn, web.registry, database_id)
    issues: dict[str, dict[str, int]] = {}
    if last is not None:
        f = t["fy_findings"]
        for r in web.conn.execute(
            sa.select(f.c.table_name, f.c.severity, sa.func.count())
            .where(f.c.audit_id == last.id, f.c.accepted == sa.false())
            .group_by(f.c.table_name, f.c.severity)
        ):
            issues.setdefault(r[0], {})[r[1]] = r[2]
    captures = rows(
        web,
        web.repo.select("fy_captures").where(t["fy_captures"].c.database_id == database_id).order_by(t["fy_captures"].c.id.desc()).limit(1),
    )
    order = load_order([x.name for x in tables], ((x.name, fk.parent) for x in tables for fk in x.foreign_keys))
    return web.render(
        "ferry/database.html",
        trail=trail.view(web, "fy_databases", "Explorer", f"/ferry/databases/{database_id}", db),
        db=db,
        tables=tables,
        ids=ids,
        last=last,
        issues=issues,
        capture=captures[0] if captures else None,
        diagram=layout(tables, order) if 0 < len(tables) <= 80 else None,
        cycles=order.cycles,
        engines=ENGINES,
        can_capture=can_run(web, "fy_databases", "capture"),
        can_audit=web.access.can("fy_audits", "C"),
    )


@router.get("/databases/{database_id:int}/capture")
def capture_page(database_id: int, web: Web = Depends(signed_in)) -> Response:
    db = one(web, "fy_databases", database_id)
    if not can_run(web, "fy_databases", "capture"):
        raise Forbidden("You cannot capture databases.")
    known = set(store.table_ids(web.conn, web.registry, database_id))
    names, problem = [], ""
    try:
        engine = open_engine(
            store.target_of(
                web.conn.execute(
                    sa.select(web.registry.table("fy_databases")).where(web.registry.table("fy_databases").c.id == database_id)
                ).one()
            ),
            read_only=True,
        )
        try:
            names = catalog.table_names(engine)
        finally:
            engine.dispose()
    except Exception as exc:
        problem = first_line(exc)
    path = trail.view(web, "fy_databases", "Capture", f"/ferry/databases/{database_id}/capture", db)
    return web.render("ferry/capture.html", trail=path, db=db, names=names, known=known, problem=problem)


@router.post("/databases/{database_id:int}/capture")
def capture(database_id: int, web: Web = Depends(signed_in), form: FormData = Depends(form_of)) -> Response:
    one(web, "fy_databases", database_id)
    if not can_run(web, "fy_databases", "capture"):
        raise Forbidden("You cannot capture databases.")
    chosen = [str(x) for x in form.getlist("table")]
    every = form.get("every") == "1"
    if not chosen and not every:
        return web.redirect(f"/ferry/databases/{database_id}/capture", "Choose at least one table.")
    try:
        summary = store.capture(web.conn, web.registry, database_id, web.user.id, None if every else chosen)
    except Exception as exc:
        return web.redirect(f"/ferry/databases/{database_id}/capture", f"The capture failed: {first_line(exc)}")
    web.repo.audit("capture", "fy_databases", database_id, {k: [None, v] for k, v in summary.items()})
    message = (
        f"{summary['tables']} tables, {summary['columns']} columns and {summary['relations']} relations read in {summary['seconds']} s"
    )
    return web.redirect(
        f"/ferry/databases/{database_id}",
        message + (f"; {summary['added']} new, {summary['changed']} changed." if summary["added"] or summary["changed"] else "."),
    )


@router.get("/databases/{database_id:int}/audit")
def audit_page(database_id: int, web: Web = Depends(signed_in)) -> Response:
    db = one(web, "fy_databases", database_id)
    web.need("fy_audits", "C")
    path = trail.view(web, "fy_databases", "Health check", f"/ferry/databases/{database_id}/audit", db)
    return web.render("ferry/audit_new.html", trail=path, db=db, engines=ENGINES)


@router.post("/databases/{database_id:int}/audit")
def audit(database_id: int, web: Web = Depends(signed_in), form: FormData = Depends(form_of)) -> Response:
    one(web, "fy_databases", database_id)
    web.need("fy_audits", "C")
    try:
        audit_id = health.run(web.conn, web.registry, database_id, web.user.id, form.get("data") == "1", str(form.get("target", "")))
    except ValueError as exc:
        return web.redirect(f"/ferry/databases/{database_id}", str(exc))
    except sa.exc.DBAPIError as exc:
        return web.redirect(f"/ferry/databases/{database_id}/audit", f"The database could not be read: {first_line(exc)}")
    return web.redirect(f"/ferry/audits/{audit_id}")


@router.get("/audits/{audit_id:int}")
def audit_report(audit_id: int, web: Web = Depends(signed_in), severity: str = "", category: str = "", accepted: int = 0) -> Response:
    report = one(web, "fy_audits", audit_id)
    db = one(web, "fy_databases", report["database_id"]) if web.access.can("fy_databases", "R") else None
    f = web.registry.table("fy_findings")
    query = web.repo.select("fy_findings").where(f.c.audit_id == audit_id)
    if severity:
        query = query.where(f.c.severity == severity)
    if category:
        query = query.where(f.c.category == category)
    if not accepted:
        query = query.where(f.c.accepted == sa.false())
    found = rows(web, query.order_by(f.c.id))
    grouped: dict[str, list[Any]] = {}
    for item in found:
        grouped.setdefault(item.table_name or "", []).append(item)
    categories = sorted({r[0] for r in web.conn.execute(sa.select(f.c.category).where(f.c.audit_id == audit_id).distinct())})
    accepted_count = web.conn.execute(
        sa.select(sa.func.count()).select_from(f).where(f.c.audit_id == audit_id, f.c.accepted == sa.true())
    ).scalar_one()
    return web.render(
        "ferry/audit.html",
        trail=trail.for_record(web, web.registry.spec("fy_audits"), report),
        report=report,
        db=db,
        grouped=grouped,
        total=len(found),
        severity=severity,
        category=category,
        categories=categories,
        accepted=accepted,
        accepted_count=accepted_count,
        can_accept=web.access.can("fy_findings", "U"),
    )


@router.post("/findings/{finding_id:int}/accept")
def accept(finding_id: int, web: Web = Depends(signed_in)) -> Response:
    finding = one(web, "fy_findings", finding_id)
    web.repo.update("fy_findings", finding_id, {"accepted": not finding["accepted"]})
    return web.render("ferry/_finding.html", item=web.repo.require("fy_findings", finding_id), can_accept=True)


# Plans


def new_plan_trail(web: Web) -> list[trail.Crumb]:
    return [*trail.for_list(web, web.registry.spec("fy_plans"), {})[0], trail.Crumb("New", "/ferry/plans/new", "new")]


@router.get("/plans/new")
def plan_new(web: Web = Depends(signed_in)) -> Response:
    web.need("fy_plans", "C")
    databases = rows(web, web.repo.select("fy_databases").order_by(web.registry.table("fy_databases").c.name))
    return web.render("ferry/plan_new.html", trail=new_plan_trail(web), databases=databases, values={}, errors={}, engines=ENGINES)


@router.post("/plans/new")
def plan_create(web: Web = Depends(signed_in), form: FormData = Depends(form_of)) -> Response:
    web.need("fy_plans", "C")
    values = {k: form.get(k) for k in ("name", "source_id", "target_id", "mode", "notes")}
    try:
        with web.conn.begin_nested():
            plan_id = web.repo.create("fy_plans", values)
            plan = web.repo.require("fy_plans", plan_id)
            for side in ("source_id", "target_id"):
                db = web.repo.require("fy_databases", plan[side])
                if db["captured_at"] is None and (side == "source_id" or plan["mode"] == "existing"):
                    raise Invalid({side: f"Capture the structure of {db['name']} first."})
            result = planning.populate(web.conn, web.registry, plan_id, web.user.id)
    except Invalid as exc:
        databases = rows(web, web.repo.select("fy_databases").order_by(web.registry.table("fy_databases").c.name))
        return web.render(
            "ferry/plan_new.html",
            status=422,
            trail=new_plan_trail(web),
            databases=databases,
            values=values,
            errors=exc.errors,
            engines=ENGINES,
        )
    return web.redirect(
        f"/ferry/plans/{plan_id}", f"{result['matched']} of {result['tables']} tables matched. Review them, then the columns."
    )


def workspace(web: Web, plan_id: int, tab: str, selected: int = 0) -> dict[str, Any]:
    plan = one(web, "fy_plans", plan_id)
    t = web.registry.tables
    pts = rows(
        web, web.repo.select("fy_plan_tables").where(t["fy_plan_tables"].c.plan_id == plan_id).order_by(t["fy_plan_tables"].c.position)
    )
    tables = web.repo.labels("fy_tables", [x.source_table_id for x in pts] + [x.target_table_id for x in pts], depth=0)
    source = web.repo.require("fy_databases", plan["source_id"])
    target = web.repo.require("fy_databases", plan["target_id"])
    checks = planning.checks(web.conn, web.registry, plan_id)
    by_table: dict[str, list[planning.Check]] = {}
    for c in checks:
        by_table.setdefault(c.table, []).append(c)
    targets = []
    if plan["mode"] == "existing":
        tt = t["fy_tables"]
        targets = rows(
            web, sa.select(tt.c.id, tt.c.name).where(tt.c.database_id == plan["target_id"], tt.c.archived == sa.false()).order_by(tt.c.name)
        )
    fed = {x.target_table_id for x in pts if x.action == "copy"}
    context: dict[str, Any] = {
        "plan": plan,
        "pts": pts,
        "tables": tables,
        "source": source,
        "target": target,
        "checks": checks,
        "by_table": by_table,
        "targets": targets,
        "unfed": [x for x in targets if x.id not in fed],
        "tab": tab,
        "trail": trail.view(web, "fy_plans", TABS[tab], f"/ferry/plans/{plan_id}?tab={tab}", plan),
        "engines": ENGINES,
        "errors": sum(1 for c in checks if c.level == "error"),
        "warnings": sum(1 for c in checks if c.level == "warning"),
        "editable": web.access.can("fy_plan_tables", "U") and plan["status"] != "running",
    }
    if tab == "columns":
        copied = [x for x in pts if x.action == "copy"] or pts
        current = next((x for x in copied if x.id == selected), copied[0] if copied else None)
        context.update(copied=copied, current=current, **(columns_context(web, plan, current) if current else {"lines": []}))
    if tab == "order":
        built = planning.build(web.conn, web.registry, plan_id, strict=False)
        order = load_order([x.name for x in built.target], ((x.name, fk.parent) for x in built.target for fk in x.foreign_keys))
        context.update(levels=order.levels, cycles=order.cycles)
    if tab == "run":
        r = t["fy_runs"]
        context.update(
            history=rows(web, web.repo.select("fy_runs").where(r.c.plan_id == plan_id).order_by(r.c.id.desc()).limit(10))
            if web.access.can("fy_runs", "R")
            else [],
            can_start=web.access.can("fy_runs", "C"),
            dialects=[e for e in ENGINES if e in DIALECTS],
        )
    return context


def columns_context(web: Web, plan: dict[str, Any], pt: Any) -> dict[str, Any]:
    t = web.registry.tables
    c, pc = t["fy_columns"], t["fy_plan_columns"]
    source_cols = (
        rows(web, sa.select(c).where(c.c.table_id == pt.source_table_id, c.c.archived == sa.false()).order_by(c.c.position))
        if pt.source_table_id
        else []
    )
    target_cols = (
        {x.id: x for x in rows(web, sa.select(c).where(c.c.table_id == pt.target_table_id, c.c.archived == sa.false()))}
        if pt.target_table_id
        else {}
    )
    by_id = {x.id: x for x in source_cols}
    lines = []
    for m in rows(web, sa.select(pc).where(pc.c.plan_table_id == pt.id).order_by(pc.c.id)):
        src = by_id.get(m.source_column_id)
        tgt = target_cols.get(m.target_column_id)
        lines.append({"map": m, "source": src, "target": tgt, "risk": line_risk(src, tgt, m)})
    if plan["mode"] == "existing" and target_cols:
        order = {x.id: x.position for x in target_cols.values()}
        lines.sort(key=lambda line: order.get(line["map"].target_column_id, 999))
    return {"lines": lines, "source_cols": source_cols}


def line_risk(src: Any, tgt: Any, m: Any) -> Any:
    from ferry.engine.model import Column

    def col(x: Any) -> Column | None:
        if x is None:
            return None
        return Column(
            x.name,
            x.data_type,
            x.native_type or "",
            x.length,
            x.precision,
            x.scale,
            bool(x.nullable),
            bool(x.primary_key),
            bool(x.autoincrement),
            x.default_value,
        )

    if m.action == "skip":
        if tgt is not None and not tgt.nullable and not tgt.default_value and not tgt.autoincrement:
            return risk(None, col(tgt))  # type: ignore[arg-type]
        return None
    target = col(tgt) or col(src)
    return risk(col(src) if m.action == "copy" else None, target, m.constant if m.action == "constant" else None)  # type: ignore[arg-type]


@router.get("/plans/{plan_id:int}")
def plan_page(plan_id: int, web: Web = Depends(signed_in), tab: str = "tables", table: int = 0) -> Response:
    tab = tab if tab in TABS else "tables"
    return web.render("ferry/plan.html", **workspace(web, plan_id, tab, table))


def editable_plan(web: Web, plan_id: int) -> dict[str, Any]:
    plan = one(web, "fy_plans", plan_id)
    if plan["status"] == "running":
        raise Forbidden("The plan is running. Wait until it finishes.")
    return plan


@router.post("/plans/{plan_id:int}/tables/{pt_id:int}")
def plan_table_save(plan_id: int, pt_id: int, web: Web = Depends(signed_in), form: FormData = Depends(form_of)) -> Response:
    editable_plan(web, plan_id)
    pt = one(web, "fy_plan_tables", pt_id)
    if pt["plan_id"] != plan_id:
        raise NotFound("This table is not in the plan.")
    data: dict[str, Any] = {k: form.get(k) for k in ("action", "target_name", "target_table_id", "comment") if k in form}
    for flag in ("clear_target", "reviewed"):
        if f"has_{flag}" in form:
            data[flag] = flag in form
    try:
        with web.conn.begin_nested():
            web.repo.update("fy_plan_tables", pt_id, data)
            if "target_table_id" in data and str(data["target_table_id"] or "") != str(pt["target_table_id"] or ""):
                planning.remap(web.conn, web.registry, pt_id, web.user.id)
                web.repo.update("fy_plan_tables", pt_id, {"reviewed": False})
            if "action" in data and data["action"] != pt["action"]:
                planning.reorder(web.conn, web.registry, plan_id)
    except Invalid as exc:
        return Response(next(iter(exc.errors.values())), status_code=422)
    return web.redirect(f"/ferry/plans/{plan_id}?tab=tables")


@router.post("/plans/{plan_id:int}/columns/{pc_id:int}")
def plan_column_save(plan_id: int, pc_id: int, web: Web = Depends(signed_in), form: FormData = Depends(form_of)) -> Response:
    plan = editable_plan(web, plan_id)
    pc = one(web, "fy_plan_columns", pc_id)
    pt = one(web, "fy_plan_tables", pc["plan_table_id"])
    if pt["plan_id"] != plan_id:
        raise NotFound("This column is not in the plan.")
    data = {k: form.get(k) for k in ("source_column_id", "action", "constant", "target_name") if k in form}
    if data.get("source_column_id") and data.get("action") in (None, "skip", "constant") and "action" not in form:
        data["action"] = "copy"
    try:
        with web.conn.begin_nested():
            web.repo.update("fy_plan_columns", pc_id, data)
    except Invalid as exc:
        return Response(next(iter(exc.errors.values())), status_code=422)
    pts = web.registry.table("fy_plan_tables")
    current = web.conn.execute(sa.select(pts).where(pts.c.id == pt["id"])).one()
    ctx = columns_context(web, plan, current)
    line = next(x for x in ctx["lines"] if x["map"].id == pc_id)
    return web.render("ferry/_column.html", line=line, plan=plan, source_cols=ctx["source_cols"], editable=True)


@router.post("/plans/{plan_id:int}/order")
def plan_order(plan_id: int, web: Web = Depends(signed_in), form: FormData = Depends(form_of)) -> Response:
    editable_plan(web, plan_id)
    web.need("fy_plan_tables", "U")
    if form.get("recalculate"):
        cycles = planning.reorder(web.conn, web.registry, plan_id)
        return web.redirect(
            f"/ferry/plans/{plan_id}?tab=order", "Order recalculated from the relations." + (" Some tables form cycles." if cycles else "")
        )
    pts = web.registry.table("fy_plan_tables")
    moving = int(str(form.get("table", "0")))
    step = -1 if form.get("direction") == "up" else 1
    sequence = list(web.conn.execute(sa.select(pts.c.id).where(pts.c.plan_id == plan_id).order_by(pts.c.position, pts.c.id)).scalars())
    if moving in sequence:
        i = sequence.index(moving)
        j = min(max(i + step, 0), len(sequence) - 1)
        sequence[i], sequence[j] = sequence[j], sequence[i]
        for position, pt_id in enumerate(sequence):
            web.conn.execute(pts.update().where(pts.c.id == pt_id).values(position=position))
        web.repo.audit("reorder", "fy_plans", plan_id, None)
    return web.redirect(f"/ferry/plans/{plan_id}?tab=order")


@router.get("/plans/{plan_id:int}/script.sql")
def plan_script(plan_id: int, web: Web = Depends(signed_in), engine: str = "") -> Response:
    plan = one(web, "fy_plans", plan_id)
    web.need("fy_plans", "E")
    built = planning.build(web.conn, web.registry, plan_id, strict=False)
    dialect = engine if engine in DIALECTS else built.target_engine
    if dialect not in DIALECTS:
        raise NotFound("There is no SQL script for this engine.")
    name = plan["name"].replace(" ", "_")
    return Response(
        script(built, dialect),
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}.{dialect}.sql"'},
    )


@router.get("/plans/{plan_id:int}/package.zip")
def plan_package(plan_id: int, web: Web = Depends(signed_in)) -> Response:
    plan = one(web, "fy_plans", plan_id)
    web.need("fy_plans", "E")
    try:
        built = planning.build(web.conn, web.registry, plan_id)
    except ValueError as exc:
        return web.redirect(f"/ferry/plans/{plan_id}?tab=run", str(exc))
    web.repo.audit("package", "fy_plans", plan_id, None)
    name = plan["name"].replace(" ", "_")
    return Response(
        package.build(built), media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="{name}.zip"'}
    )


@router.post("/plans/{plan_id:int}/run")
def plan_run(plan_id: int, web: Web = Depends(signed_in)) -> Response:
    plan = editable_plan(web, plan_id)
    web.need("fy_runs", "C")
    if any(c.level == "error" for c in planning.checks(web.conn, web.registry, plan_id)):
        return web.redirect(f"/ferry/plans/{plan_id}?tab=run", "Fix the errors of the plan before running it.")
    built = planning.build(web.conn, web.registry, plan_id)
    t = web.registry.tables
    source = store.target_of(web.conn.execute(sa.select(t["fy_databases"]).where(t["fy_databases"].c.id == plan["source_id"])).one())
    target = store.target_of(web.conn.execute(sa.select(t["fy_databases"]).where(t["fy_databases"].c.id == plan["target_id"])).one())
    info = runs.context(web.user, web.ip, web.request.headers.get("user-agent", ""), built)
    run_id = runs.create(web.conn, web.registry, plan_id, built, web.user.id, info)
    web.repo.audit("run", "fy_plans", plan_id, {"run": [None, run_id]})
    response = web.redirect(f"/ferry/runs/{run_id}", "The run started. You can leave this page; it keeps going.")
    response.background = BackgroundTask(runs.start, web.kernel.engine, web.registry, run_id, plan_id, built, source, target, web.user.id)
    return response


# Runs


def run_context(web: Web, run_id: int) -> dict[str, Any]:
    run = one(web, "fy_runs", run_id)
    t = web.registry.tables
    status = runs.settle(web.conn, web.registry, web.conn.execute(sa.select(t["fy_runs"]).where(t["fy_runs"].c.id == run_id)).one())
    tables = rows(web, sa.select(t["fy_run_tables"]).where(t["fy_run_tables"].c.run_id == run_id).order_by(t["fy_run_tables"].c.position))
    events = t["fy_run_events"]
    log = list(reversed(rows(web, sa.select(events).where(events.c.run_id == run_id).order_by(events.c.id.desc()).limit(40))))
    rows_total = sum(x.rows_source or 0 for x in tables)
    rows_done = sum(x.rows_read or 0 for x in tables)
    return {
        "run": {**run, "status": status},
        "trail": trail.for_record(web, web.registry.spec("fy_runs"), run),
        "tables": tables,
        "log": log,
        "plan": web.repo.require("fy_plans", run["plan_id"]),
        "rows_total": rows_total,
        "rows_done": rows_done,
        "live": status == "running",
        "can_stop": web.access.can("fy_runs", "C") and status == "running",
    }


@router.get("/runs/{run_id:int}")
def run_page(run_id: int, web: Web = Depends(signed_in)) -> Response:
    return web.render("ferry/run.html", **run_context(web, run_id))


@router.get("/runs/{run_id:int}/live")
def run_live(run_id: int, web: Web = Depends(signed_in)) -> Response:
    return web.render("ferry/_run.html", **run_context(web, run_id))


@router.post("/runs/{run_id:int}/stop")
def run_stop(run_id: int, web: Web = Depends(signed_in)) -> Response:
    one(web, "fy_runs", run_id)
    web.need("fy_runs", "C")
    r = web.registry.table("fy_runs")
    web.conn.execute(r.update().where(r.c.id == run_id).values(stop_requested=True))
    runs.stop(run_id)
    web.repo.audit("stop", "fy_runs", run_id, None)
    return web.redirect(f"/ferry/runs/{run_id}", "Stopping after the current batch.")


@router.get("/runs/{run_id:int}/log.txt")
def run_log(run_id: int, web: Web = Depends(signed_in)) -> Response:
    one(web, "fy_runs", run_id)
    run = web.conn.execute(sa.select(web.registry.table("fy_runs")).where(web.registry.table("fy_runs").c.id == run_id)).one()
    return Response(
        runs.log_text(web.conn, web.registry, run),
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="ferry-run-{run_id}.log"'},
    )


# Tools


def files_trail(web: Web, db: Any) -> list[trail.Crumb]:
    return trail.view(web, "fy_databases", "Choose a file", "/ferry/files", dict(db))


@router.get("/doctor")
def requirements(web: Web = Depends(signed_in)) -> Response:
    web.need("fy_databases")
    path = [*trail.app_home(web, "ferry"), trail.Crumb("Requirements", "/ferry/doctor", "view")]
    return web.render("ferry/doctor.html", trail=path, items=doctor.check(Config.load().data))


@router.get("/files")
def browse(web: Web = Depends(signed_in), database: int = 0, path: str = "") -> Response:
    db = one(web, "fy_databases", database)
    web.need("fy_databases", "U")
    config = Config.load()
    roots = config.browse_roots
    folder = Path(path).resolve() if path else roots[0]
    try:
        entries = files.listing(folder, roots)
    except (PermissionError, OSError) as exc:
        return web.render(
            "ferry/files.html",
            trail=files_trail(web, db),
            db=db,
            folder=folder,
            entries=[],
            roots=roots,
            problem=str(exc),
            parent=None,
            status=403,
        )
    parent = folder.parent if folder not in roots and files.allowed(folder.parent, roots) else None
    return web.render(
        "ferry/files.html", trail=files_trail(web, db), db=db, folder=folder, entries=entries, roots=roots, problem="", parent=parent
    )


@router.post("/files")
def choose(web: Web = Depends(signed_in), form: FormData = Depends(form_of)) -> Response:
    database_id = int(str(form.get("database", "0")))
    one(web, "fy_databases", database_id)
    path = Path(str(form.get("path", ""))).resolve()
    if not files.allowed(path, Config.load().browse_roots) or not path.is_file():
        raise Forbidden("This file is outside the folders Ferry may read.")
    web.repo.update("fy_databases", database_id, {"file_path": str(path)})
    return web.redirect(f"/t/fy_databases/{database_id}", f"File set to {path.name}.")
