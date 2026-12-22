import asyncio
import json
import os
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

import redis.asyncio as aioredis
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text

import alert_settings
import analytics
import auth
import box_events
import confirm
import portal_link
import readcache
import cameras
import people
import plugin_source
import rule_settings
import site_settings
import zone_settings
import users
from live import broadcaster
from models import STATUSES, Base, Incident, Report, SessionLocal, User, engine

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379")
INCIDENT_STREAM = "incidents"
CONSUMER_GROUP = "backend"
CONSUMER_NAME = "backend_01"
# snapshots and clips written by cv_pipeline, served at /media/...
MEDIA_DIR = os.getenv("MEDIA_DIR", "/media")


class ReportIn(BaseModel):
    event_id: str
    markdown: str
    markdown_ar: str | None = None
    generated_by: str
    delivery: dict = {}


class LoginIn(BaseModel):
    email: str = Field(max_length=200)
    password: str = Field(max_length=1000)


class StatusIn(BaseModel):
    status: Literal["open", "acknowledged", "resolved"]
    note: str | None = Field(None, max_length=2000)


async def ensure_group(r: aioredis.Redis):
    try:
        await r.xgroup_create(INCIDENT_STREAM, CONSUMER_GROUP, id="0", mkstream=True)
    except Exception as e:
        if "BUSYGROUP" not in str(e):
            print(f"[Backend] xgroup_create: {e}", flush=True)


async def consume_incidents(r: aioredis.Redis):
    await ensure_group(r)
    print("[Backend] Consuming incidents stream...", flush=True)

    # Incidents read but never acknowledged (a failed save, or a restart mid-save) stay pending in the
    # group and are not returned by ">" again, so they are re-read from "0" first, then new ones.
    backlog = True
    while True:
        try:
            messages = await r.xreadgroup(CONSUMER_GROUP, CONSUMER_NAME, {INCIDENT_STREAM: "0" if backlog else ">"},
                                          count=10, block=None if backlog else 1000)
            if backlog and not any(events for _, events in messages or []):
                backlog = False
                continue
            if not messages:
                continue

            handled, stored, seen = [], [], set()
            async with SessionLocal() as session:
                for _, events in messages:
                    for msg_id, data in events:
                        handled.append(msg_id)
                        if not data:  # pending entry already trimmed from the stream
                            continue
                        try:
                            row = Incident.from_contract(json.loads(data["data"]))
                        except (KeyError, TypeError, ValueError) as e:
                            # skipped for good: a message that can't be stored would otherwise fail the whole
                            # batch's commit and be re-read forever, blocking every incident behind it
                            print(f"[Backend] Skipping message {msg_id}: not in the contract format ({e})", flush=True)
                            continue
                        # a redelivered incident may already be stored (and acknowledged/resolved since)
                        if row.event_id not in seen and await session.get(Incident, row.event_id) is None:
                            seen.add(row.event_id)
                            session.add(row)
                            stored.append(row)
                # acknowledge only after the commit succeeds; a failed save is re-read from the backlog
                await session.commit()
            await r.xack(INCIDENT_STREAM, CONSUMER_GROUP, *handled)
            if stored:
                readcache.changed()
            for row in stored:
                print(f"[Backend] Stored incident {row.event_id}", flush=True)
                broadcaster.publish("incident", row.to_dict())

        except asyncio.CancelledError:
            break
        except Exception as e:
            print(f"[Backend] Consumer error: {e}", flush=True)
            backlog = True
            await asyncio.sleep(1)
            if "NOGROUP" in str(e):  # Redis came back without the group (no append-only file)
                await ensure_group(r)


# BACKEND_ROLE=live: this process only serves the live camera view (docker-compose.yml `live`); the main
# backend does everything else, including the background work, which must run exactly once
LIVE_ONLY = os.getenv("BACKEND_ROLE", "").lower() == "live"


async def follow_plugin(r):
    """Keeps up with the live plugin (a rule drive going in or out, plugin_source.py). On a change: the rule
    settings and zones of the new plugin go to Redis at once, cached answers are dropped, and the console is told
    over the live stream so it reloads the rules."""
    last_state = None
    while True:
        try:
            raw = await r.get(plugin_source.STATUS_KEY)
            changed = rule_settings.set_live_plugin(plugin_source.active_id(raw))
            state = plugin_source.status(raw)
            if changed or (state.get("state"), state.get("at")) != last_state:
                last_state = (state.get("state"), state.get("at"))
                if changed:
                    print(f"[Backend] Live plugin: {rule_settings.plugin_id()}", flush=True)
                    await rule_settings.sync_redis()
                    await zone_settings.sync_redis()
                readcache.changed()
                broadcaster.publish("plugin", {"plugin_id": rule_settings.plugin_id(), **state})
                if state.get("state") in ("active", "refused"):
                    await box_events.note("drive_" + ("accepted" if state["state"] == "active" else "refused"),
                                          f"Rule drive {'accepted' if state['state'] == 'active' else 'refused'}: "
                                          f"{state.get('plugin_id') or state.get('detail') or ''} "
                                          f"{('(' + state['reason'] + ')') if state.get('reason') else ''}".strip(),
                                          None, reason=state.get("reason"), plugin_id=state.get("plugin_id"))
        except asyncio.CancelledError:
            raise
        except Exception as e:   # Redis away for a moment: the next round catches up
            print(f"[Backend] Couldn't check the live plugin: {e}", flush=True)
        await asyncio.sleep(1.5)


@asynccontextmanager
async def lifespan(app: FastAPI):
    if LIVE_ONLY:
        cameras.init(REDIS_URL)
        print("[Backend] Live view process ready", flush=True)
        yield
        await cameras.close()
        return
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        # create_all never alters an existing table; until there are migrations (Alembic), columns added
        # later are added here. IF NOT EXISTS makes it safe on every start.
        await conn.execute(text("ALTER TABLE reports ADD COLUMN IF NOT EXISTS markdown_ar TEXT"))
        await conn.execute(text("ALTER TABLE incidents ADD COLUMN IF NOT EXISTS status_updated_by VARCHAR"))
        for column in ("alert_email VARCHAR", "alert_level VARCHAR", "daily_summary BOOLEAN", "source VARCHAR"):
            await conn.execute(text(f"ALTER TABLE users ADD COLUMN IF NOT EXISTS {column}"))
        # the few incidents that name someone in the per-person tally (analytics.py, the violator_id filter)
        await conn.execute(text("CREATE INDEX IF NOT EXISTS ix_incidents_violators ON incidents (created_at) "
                                "WHERE metadata->'violators' <> '[]'::jsonb"))
        # the top role on a site was called "admin" until 2026-11-16
        await conn.execute(text("UPDATE users SET role = 'manager' WHERE role = 'admin'"))
    await auth.ensure_admin()
    await auth.ensure_demo()
    await zone_settings.import_old_drawings()

    r = aioredis.from_url(REDIS_URL, decode_responses=True)
    cameras.init(REDIS_URL)
    people.init(REDIS_URL)
    task = asyncio.create_task(consume_incidents(r))
    switches_task = asyncio.create_task(rule_settings.keep_synced(REDIS_URL))
    zones_task = asyncio.create_task(zone_settings.keep_synced(REDIS_URL))
    site_task = asyncio.create_task(site_settings.keep_synced(REDIS_URL))
    plugin_task = asyncio.create_task(follow_plugin(r))
    alerts_task = asyncio.create_task(alert_settings.keep_synced(REDIS_URL))
    box_events.init(REDIS_URL)
    confirm.init(REDIS_URL)
    portal_task = asyncio.create_task(portal_link.keep_linked(REDIS_URL))

    yield

    plugin_task.cancel()
    alerts_task.cancel()
    portal_task.cancel()
    await box_events.close()
    await confirm.close()
    await alert_settings.close()

    task.cancel()
    switches_task.cancel()
    zones_task.cancel()
    site_task.cancel()
    await r.aclose()
    await cameras.close()
    await people.close()
    await rule_settings.close()
    await zone_settings.close()
    await site_settings.close()


app = FastAPI(title="Safety Monitor API", version="1.3.0", lifespan=lifespan)

# The dashboard is served from the same origin (nginx / Vite proxy /api), so no other site needs to call the
# API from a browser. CORS_ORIGINS (comma-separated) opens it to named origins, e.g. a dashboard on another host.
CORS_ORIGINS = [o.strip().rstrip("/") for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip()]
if CORS_ORIGINS:
    app.add_middleware(CORSMiddleware, allow_origins=CORS_ORIGINS, allow_methods=["*"], allow_headers=["*"],
                       expose_headers=["X-Total-Count"])


@app.middleware("http")
async def same_site_changes_only(request: Request, call_next):
    """A change (POST, PATCH, PUT, DELETE) sent by a browser must come from the console's own pages.

    Browsers put the page's address in the Origin header of such requests. If it names another site, that site
    is trying to act with the visitor's session (cross-site request forgery): refused, on top of the session
    cookie's SameSite=Lax. Requests without Origin (ai_reporting, curl, scripts) aren't from a browser page."""
    if request.method not in ("GET", "HEAD", "OPTIONS") and not auth.same_site(request.headers):
        return JSONResponse({"detail": "Request from another site refused"}, status_code=403)
    return await call_next(request)


MEDIA_ROOT = Path(MEDIA_DIR).resolve()
MEDIA_ROOT.mkdir(parents=True, exist_ok=True)

# everything on this router needs a signed-in user (session cookie, see auth.py)
protected = APIRouter(dependencies=[Depends(auth.current_user)])


@app.get("/health")
async def health():
    return {"status": "ok"}


# ---------- sign-in ----------

@app.post("/auth/login")
async def login(body: LoginIn, request: Request, response: Response):
    keys = [f"email:{body.email.strip().lower()}", f"ip:{auth.client_address(request)}"]
    wait = auth.login_limiter.retry_after(keys)
    if wait:
        raise HTTPException(status_code=429, detail=f"Too many failed attempts. Try again in {(wait + 59) // 60} min.",
                            headers={"Retry-After": str(wait)})
    user = await auth.authenticate(body.email, body.password)
    if not user:
        auth.login_limiter.failed(keys)
        await box_events.note("signin_failed", f"Failed console sign-in for {body.email.strip().lower()[:80]} from "
                              f"{auth.client_address(request)}.", None, address=auth.client_address(request))
        raise HTTPException(status_code=401, detail="Incorrect email or password")
    auth.login_limiter.succeeded(keys)
    auth.set_session_cookie(response, user)
    return user.to_dict()


@app.post("/auth/logout", status_code=204)
async def logout(response: Response):
    auth.clear_session_cookie(response)


@app.get("/auth/me")
async def me(user: User = Depends(auth.current_user)):
    return user.to_dict()


# ---------- media (snapshots and clips) ----------

@protected.get("/media/{path:path}")
async def media(path: str):
    file = (MEDIA_ROOT / path).resolve()
    # stay inside the media folder, and skip files still being written (".part-...")
    if not file.is_relative_to(MEDIA_ROOT) or file.name.startswith(".") or not file.is_file():
        raise HTTPException(status_code=404, detail="Not found")
    return FileResponse(file)  # supports Range requests, so clips can be seeked


# ---------- incidents ----------

@protected.get("/incidents")
async def list_incidents(
    response: Response,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    severity: str | None = Query(None, max_length=20),
    camera_id: str | None = Query(None, max_length=40),
    event_type: str | None = Query(None, max_length=60),
    status: str | None = Query(None, max_length=20),
    person_id: str | None = Query(None, max_length=80, description="only incidents this recognised person was in"),
    violator_id: str | None = Query(None, max_length=80,
                                    description="only incidents counted against this person in the tally"),
    hours: float | None = Query(None, gt=0, description="only incidents received in the last N hours"),
):
    filters = []
    if severity:
        filters.append(Incident.severity == severity.upper())
    if camera_id:
        filters.append(Incident.camera_id == camera_id)
    if event_type:
        filters.append(Incident.event_type == event_type)
    if status:
        filters.append(Incident.status == status)
    if hours:
        filters.append(Incident.created_at >= datetime.utcnow() - timedelta(hours=hours))
    if person_id:
        filters.append(Incident.meta["people"].contains([{"person_id": person_id}]))
    if violator_id:
        # the incidents the tally counted for this person (each long violation once, contracts v2.10)
        filters.append(text("""metadata->'violators' <> '[]'::jsonb AND EXISTS (SELECT 1 FROM jsonb_array_elements(
            CASE WHEN jsonb_typeof(incidents.metadata->'violators') = 'array' THEN incidents.metadata->'violators'
                 ELSE '[]'::jsonb END) v
            WHERE v->>'person_id' = :violator_id AND coalesce(v->>'counted', 'true') = 'true')""")
                       .bindparams(violator_id=violator_id))

    async def compute():
        async with SessionLocal() as session:
            total = await session.scalar(select(func.count()).select_from(Incident).where(*filters))
            rows = (await session.execute(
                select(Incident, Report)
                .outerjoin(Report, Report.event_id == Incident.event_id)
                .where(*filters)
                .order_by(Incident.created_at.desc())
                .limit(limit).offset(offset)
            )).all()
        return total, [incident.to_dict(report) for incident, report in rows]

    key = ("incidents", limit, offset, severity, camera_id, event_type, status, person_id, violator_id, hours)
    total, items = await readcache.cached(key, 5, compute)
    response.headers["X-Total-Count"] = str(total)
    return items


@protected.get("/incidents/{event_id}")
async def get_incident(event_id: str):
    async with SessionLocal() as session:
        incident = await session.get(Incident, event_id)
        if not incident:
            raise HTTPException(status_code=404, detail="Incident not found")
        return incident.to_dict(await session.get(Report, event_id))


@protected.patch("/incidents/{event_id}/status", dependencies=[Depends(auth.can_handle_incidents)])
async def set_status(event_id: str, body: StatusIn, user: User = Depends(auth.current_user)):
    async with SessionLocal() as session:
        incident = await session.get(Incident, event_id)
        if not incident:
            raise HTTPException(status_code=404, detail="Incident not found")
        incident.status = body.status
        incident.status_note = body.note
        incident.status_updated_at = datetime.utcnow()
        incident.status_updated_by = user.name
        await session.commit()
        readcache.changed()
        result = incident.to_dict(await session.get(Report, event_id))
    broadcaster.publish("status", {"event_id": event_id, "status": body.status, "by": user.name})
    return result


# ---------- reports ----------

@app.post("/reports", status_code=201, dependencies=[Depends(auth.internal_service)])
async def save_report(report: ReportIn):
    async with SessionLocal() as session:
        if not await session.get(Incident, report.event_id):
            raise HTTPException(status_code=404, detail="Incident not found")
        await session.merge(Report(**report.model_dump()))
        await session.commit()
        readcache.changed()
    broadcaster.publish("report", {"event_id": report.event_id, "generated_by": report.generated_by,
                                   "delivery_status": report.delivery.get("status")})
    return {"event_id": report.event_id}


@protected.get("/incidents/{event_id}/report")
async def get_report(event_id: str):
    async with SessionLocal() as session:
        row = await session.get(Report, event_id)
        if not row:
            raise HTTPException(status_code=404, detail="No report for this incident yet")
        return row.to_dict()


@protected.get("/reports")
async def list_reports(limit: int = Query(50, ge=1, le=200)):
    async with SessionLocal() as session:
        rows = (await session.execute(select(Report).order_by(Report.created_at.desc()).limit(limit))).scalars().all()
        return [r.to_dict() for r in rows]


# ---------- dashboard ----------

@protected.get("/stats")
async def stats(hours: float = Query(24, gt=0, le=24 * 90)):
    """Counts for the overview page, over the last `hours`."""
    return await readcache.cached(("stats", hours), 10, lambda: _stats(hours))


async def _stats(hours: float):
    since = datetime.utcnow() - timedelta(hours=hours)
    recent = Incident.created_at >= since

    async with SessionLocal() as session:
        counts = await analytics.grouped_counts(session, Incident, {
            "hour": (func.date_trunc("hour", Incident.created_at),), "severity": (Incident.severity,),
            "type": (Incident.event_type,), "status": (Incident.status,), "camera": (Incident.camera_id,)}, recent)
    by_severity, by_status = dict(counts["severity"]), dict(counts["status"])

    return {
        "hours": hours,
        "total": sum(by_severity.values()),
        "open": by_status.get("open", 0),
        "by_severity": by_severity,
        "by_event_type": dict(counts["type"]),
        "by_status": {s: by_status.get(s, 0) for s in STATUSES},
        "by_camera": dict(counts["camera"]),
        "timeline": [{"hour": t.isoformat() + "Z", "count": c} for t, c in sorted(counts["hour"])],
    }


@protected.get("/filters")
async def filter_options():
    """Values that exist in the data, for the dashboard's filter dropdowns."""
    return await readcache.cached(("filters",), 60, _filter_options)


async def _filter_options():
    async with SessionLocal() as session:
        cameras = (await session.execute(select(Incident.camera_id).distinct().order_by(Incident.camera_id))).scalars().all()
        types = (await session.execute(select(Incident.event_type).distinct().order_by(Incident.event_type))).scalars().all()
    return {"camera_ids": cameras, "event_types": types, "severities": ["CRITICAL", "HIGH", "MEDIUM", "LOW"],
            "statuses": list(STATUSES)}


@protected.get("/events")
async def events(request: Request):
    """Server-Sent Events: `incident`, `report` and `status` events as they happen."""
    return StreamingResponse(broadcaster.stream(request.is_disconnected), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


protected.include_router(cameras.router)
# the live view's WebSocket checks the session and the Origin itself (HTTP dependencies don't run on WebSockets)
app.include_router(cameras.ws_router)
protected.include_router(zone_settings.router)
protected.include_router(analytics.router)
# for the summary email (ai_reporting); internal services only, like POST /reports
app.include_router(analytics.internal_router, dependencies=[Depends(auth.internal_service)])
protected.include_router(rule_settings.router)
protected.include_router(site_settings.router)
protected.include_router(users.router)
protected.include_router(people.router)
app.include_router(users.account)
app.include_router(alert_settings.router)
app.include_router(portal_link.router)
app.include_router(confirm.router)
app.include_router(protected)
