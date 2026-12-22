"""Trends for the console's analytics page: when, where and what kind of incidents happen,
and how quickly they're handled. Times are grouped in the viewer's time zone (`tz`)."""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import Integer, case, cast, func, select, text, tuple_

import readcache
from models import Incident, SessionLocal, iso

router = APIRouter(tags=["analytics"])

SEVERITIES = ("CRITICAL", "HIGH", "MEDIUM", "LOW")


async def grouped_counts(session, source, groups: dict[str, tuple], where=None) -> dict[str, list[tuple]]:
    """Counts `source`'s rows by several groupings in one pass over the table, instead of one query per grouping.
    groups: name -> columns. Returns name -> [(column values..., count), ...]."""
    columns = [c for cols in groups.values() for c in cols]
    # GROUPING(c) is 0 in the rows that are grouped by c: which grouping a result row belongs to
    marks = [func.grouping(cols[0]) for cols in groups.values()]
    query = select(*marks, func.count(), *columns).select_from(source).group_by(
        func.grouping_sets(*(tuple_(*cols) for cols in groups.values())))
    if where is not None:
        query = query.where(where)
    found = {name: [] for name in groups}
    for row in (await session.execute(query)).all():
        name = list(groups)[row[:len(groups)].index(0)]
        first = len(groups) + 1 + next(k for k, c in enumerate(columns) if c is groups[name][0])
        found[name].append((*row[first:first + len(groups[name])], row[len(groups)]))
    return found


@router.get("/analytics")
async def analytics(days: int = Query(30, ge=1, le=365), tz: str = Query("UTC", max_length=64)):
    try:
        ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError):
        raise HTTPException(status_code=422, detail=f"Unknown time zone: {tz}")
    return await readcache.cached(("analytics", days, tz), 30, lambda: _analytics(days, tz))


async def _analytics(days: int, tz: str):
    now = datetime.utcnow()
    since = now - timedelta(days=days)
    recent = Incident.created_at >= since
    # created_at is naive UTC; this gives the same moment as local wall-clock time in `tz`
    local = select(func.timezone(tz, func.timezone("UTC", Incident.created_at)).label("at"),
                   Incident.severity, Incident.event_type, Incident.camera_id, Incident.status,
                   case((Incident.location == "NOT SPECIFIED", "No zone"), else_=Incident.location).label("zone")
                   ).where(recent).offset(0).subquery()   # OFFSET 0: work out each row's local time only once
    i = local.c
    groups = {
        "day": (func.date(i.at), i.severity),
        "hour": (cast(func.extract("isodow", i.at), Integer), cast(func.extract("hour", i.at), Integer)),   # 1 = Monday
        "zone": (i.zone,), "type": (i.event_type,), "camera": (i.camera_id,), "status": (i.status,),
    }

    async with SessionLocal() as session:
        counts = await grouped_counts(session, local, groups)

        # which PPE item was missing, from metadata.missing_equipment (a JSON list)
        missing = (await session.execute(text("""
            SELECT item, count(*) FROM incidents,
                jsonb_array_elements_text(CASE WHEN jsonb_typeof(metadata->'missing_equipment') = 'array'
                                               THEN metadata->'missing_equipment' ELSE '[]'::jsonb END) AS item
            WHERE created_at >= :since AND event_type = 'PPE_MISSING'
            GROUP BY item ORDER BY count(*) DESC"""), {"since": since})).all()

        # the per-person tally: metadata.violators lists only people the engine was sure of, who broke the rule
        # themselves (event_engine/rules.py:_violators), so this counts no bystanders and no weak face matches
        tally = (await session.execute(text("""
            SELECT v->>'person_id', max(v->>'person_name'), max(v->>'person_name_ar'), event_type, count(*),
                   max(created_at)
            FROM incidents,
                jsonb_array_elements(CASE WHEN jsonb_typeof(metadata->'violators') = 'array'
                                          THEN metadata->'violators' ELSE '[]'::jsonb END) AS v
            WHERE created_at >= :since AND metadata->'violators' <> '[]'::jsonb   -- index ix_incidents_violators
              AND v->>'person_id' IS NOT NULL
              AND coalesce(v->>'counted', 'true') = 'true'   -- a long violation is counted once (v2.10)
            GROUP BY v->>'person_id', event_type"""), {"since": since})).all()

        # time from detection to the latest status change, for handled incidents
        minutes = func.extract("epoch", Incident.status_updated_at - Incident.created_at) / 60
        handled = (Incident.status != "open") & Incident.status_updated_at.isnot(None)
        median_minutes = await session.scalar(
            select(func.percentile_cont(0.5).within_group(minutes)).where(recent, handled))

        previous_total = await session.scalar(
            select(func.count()).select_from(Incident)
            .where(Incident.created_at >= since - timedelta(days=days), Incident.created_at < since))

    by_day: dict[str, dict] = {}
    for d, severity, count in counts["day"]:
        entry = by_day.setdefault(d.isoformat(), {s: 0 for s in SEVERITIES})
        entry[severity] = entry.get(severity, 0) + count

    people: dict[str, dict] = {}
    for person_id, name, name_ar, event_type, count, latest in tally:
        p = people.setdefault(person_id, {"person_id": person_id, "person_name": name, "person_name_ar": name_ar,
                                          "count": 0, "by_type": [], "last_at": latest})
        p["count"] += count
        p["by_type"].append({"key": event_type, "count": count})
        p["person_name_ar"] = p["person_name_ar"] or name_ar
        p["last_at"] = max(p["last_at"], latest)
    by_person = sorted(people.values(), key=lambda p: (-p["count"], p["person_name"] or ""))
    for p in by_person:
        p["by_type"].sort(key=lambda t: -t["count"])
        p["last_at"] = iso(p["last_at"])

    by_zone, by_type, by_camera = (sorted(counts[k], key=lambda r: -r[1]) for k in ("zone", "type", "camera"))
    by_status = dict(counts["status"])
    total = sum(by_status.values())
    return {
        "days": days,
        "tz": tz,
        "total": total,
        "previous_total": previous_total,
        "by_day": [{"day": d, **counts} for d, counts in sorted(by_day.items())],
        "heatmap": [{"weekday": w, "hour": h, "count": c} for w, h, c in counts["hour"]],
        "by_zone": [{"key": k, "count": c} for k, c in by_zone],
        "by_type": [{"key": k, "count": c} for k, c in by_type],
        "by_camera": [{"key": k, "count": c} for k, c in by_camera],
        "missing_equipment": [{"key": k, "count": c} for k, c in missing],
        "by_person": by_person,
        "by_status": {s: by_status.get(s, 0) for s in ("open", "acknowledged", "resolved")},
        "median_minutes_to_handle": round(median_minutes, 1) if median_minutes is not None else None,
    }


# ---------- end-of-day summary email (ai_reporting/digest.py) ----------

internal_router = APIRouter(tags=["internal"])
SEVERITY_RANK = case({"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3}, value=Incident.severity, else_=4)


@internal_router.get("/internal/daily-summary")
async def daily_summary(tz: str = Query("UTC", max_length=64), limit: int = Query(5, ge=0, le=20)):
    """The last 24 hours for the summary email: the analytics figures, plus what is still open (all of it, not only
    today's), the same thing on the same camera and zone grouped with a count, most serious first.
    Only for internal services (X-Internal-Token)."""
    day = await analytics(days=1, tz=tz)
    missing = Incident.meta["missing_equipment"]
    async with SessionLocal() as session:
        open_total = await session.scalar(select(func.count()).select_from(Incident).where(Incident.status == "open"))
        groups = (await session.execute(
            select(Incident.event_type, Incident.severity, Incident.camera_id, Incident.location, missing,
                   func.count(), func.max(Incident.created_at))
            .where(Incident.status == "open")
            .group_by(Incident.event_type, Incident.severity, Incident.camera_id, Incident.location, missing)
            .order_by(func.min(SEVERITY_RANK), func.max(Incident.created_at).desc())
            .limit(limit))).all()
    busiest = max(day["heatmap"], key=lambda c: c["count"], default=None)
    zones = [z for z in day["by_zone"] if z["key"] != "No zone"]
    return {
        "tz": tz,
        "total": day["total"],
        "by_status": day["by_status"],
        "top_type": day["by_type"][0] if day["by_type"] else None,
        "top_zone": zones[0] if zones else None,
        "busiest_hour": busiest["hour"] if busiest and busiest["count"] else None,
        "median_minutes_to_handle": day["median_minutes_to_handle"],
        "open_total": open_total,
        "open": [
            {"event_type": t, "severity": sev, "camera_id": cam, "location": loc,
             "metadata": {"missing_equipment": items or []}, "count": n, "received_at": iso(latest)}
            for t, sev, cam, loc, items, n, latest in groups
        ],
    }
