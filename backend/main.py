import os, time, socket, ipaddress
from datetime import datetime, timezone, timedelta
from urllib.parse import urlsplit
from typing import Annotated
from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, HttpUrl, Field
from sqlalchemy import create_engine, String, Integer, Float, DateTime, ForeignKey, select, func, Index, text, CheckConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, Session
from celery import Celery
import httpx

engine = create_engine(os.getenv('DATABASE_URL', 'sqlite:///pulsewatch.db'), pool_pre_ping=True)
class Base(DeclarativeBase): pass
class Monitor(Base):
    __tablename__ = 'monitors'
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    url: Mapped[str] = mapped_column(String(2048))
    interval: Mapped[int] = mapped_column(Integer)
    retries: Mapped[int] = mapped_column(Integer)
    next_check: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
class Check(Base):
    __tablename__ = 'checks'
    id: Mapped[int] = mapped_column(primary_key=True)
    monitor_id: Mapped[int] = mapped_column(ForeignKey('monitors.id', ondelete='CASCADE'))
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    latency_ms: Mapped[float] = mapped_column(Float)
    error: Mapped[str | None] = mapped_column(String(200), nullable=True)
    __table_args__ = (Index('ix_checks_monitor_id_id', 'monitor_id', 'id'),)

class Incident(Base):
    __tablename__ = 'incidents'
    id: Mapped[int] = mapped_column(primary_key=True)
    monitor_id: Mapped[int] = mapped_column(ForeignKey('monitors.id', ondelete='CASCADE'))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reason: Mapped[str] = mapped_column(String(200))
    __table_args__ = (
        Index('ix_incidents_monitor_id_id', 'monitor_id', 'id'),
        Index('uq_active_incident', 'monitor_id', unique=True,
              postgresql_where=text('resolved_at IS NULL'),
              sqlite_where=text('resolved_at IS NULL')),
        CheckConstraint('resolved_at IS NULL OR resolved_at >= started_at'),
    )

def now(): return datetime.now(timezone.utc)
def validate_target(url):
    p = urlsplit(url)
    if p.scheme not in ('http','https') or not p.hostname or p.username or p.password or p.port not in (None,80,443):
        raise ValueError('Only public HTTP(S) endpoints on standard ports are allowed')
    for entry in socket.getaddrinfo(p.hostname, p.port or (443 if p.scheme=='https' else 80), type=socket.SOCK_STREAM):
        if not ipaddress.ip_address(entry[4][0]).is_global: raise ValueError('Non-public destination')

def probe(url, retries):
    for attempt in range(retries+1):
        start = time.monotonic(); status = None; error = None
        try:
            validate_target(url)
            with httpx.Client(timeout=5, follow_redirects=False, trust_env=False) as client:
                with client.stream('GET', url) as response: status = response.status_code
            if not 200 <= status < 300: error = 'Unexpected HTTP status'
        except (httpx.HTTPError, OSError, ValueError) as exc: error = type(exc).__name__
        latency = (time.monotonic()-start)*1000
        if error is None: break
        if attempt < retries: time.sleep(1)
    return dict(status=status, latency_ms=round(latency,2), error=error)

celery = Celery('pulsewatch', broker=os.getenv('REDIS_URL','redis://localhost:6379/0'))
celery.conf.update(beat_schedule={'dispatch': {'task':'main.dispatch','schedule':10.0}}, task_ignore_result=True, broker_connection_retry_on_startup=True)
@celery.task
def dispatch():
    with Session(engine) as db:
        due = db.scalars(select(Monitor).where(Monitor.next_check <= now()).with_for_update(skip_locked=True)).all()
        for m in due:
            run_check.delay(m.id)
            m.next_check = now()+timedelta(seconds=m.interval)
        db.commit()
@celery.task
def run_check(mid):
    with Session(engine) as db:
        # Serialize probes and transitions per monitor, including deletion.
        m = db.scalar(select(Monitor).where(Monitor.id == mid).with_for_update())
        if not m: return
        result = probe(m.url,m.retries)
        checked_at = now()
        db.add(Check(monitor_id=mid,checked_at=checked_at,**result))
        active = db.scalar(select(Incident).where(
            Incident.monitor_id == mid, Incident.resolved_at.is_(None)))
        if result['error'] is not None and active is None:
            db.add(Incident(monitor_id=mid, started_at=checked_at, reason=result['error']))
        elif result['error'] is None and active is not None:
            active.resolved_at = checked_at
        db.commit()

app = FastAPI(title='PulseWatch')
class MonitorInput(BaseModel):
    name: str = Field(min_length=1,max_length=100)
    url: HttpUrl
    interval: int = Field(default=60,ge=30,le=86400)
    retries: int = Field(default=1,ge=0,le=2)
@app.get('/health')
def health(): return {'status':'ok'}
@app.post('/monitors',status_code=201)
def create(data: MonitorInput):
    try: validate_target(str(data.url))
    except (ValueError,OSError) as exc: raise HTTPException(422,'Invalid or non-public endpoint') from exc
    with Session(engine) as db:
        m=Monitor(**data.model_dump(exclude={'url'}),url=str(data.url),next_check=now()); db.add(m); db.commit(); db.refresh(m); return m
@app.get('/monitors')
def monitors():
    recent = Check.checked_at >= now() - timedelta(days=1)
    # Keep the latest check even when it falls outside the uptime window.
    stats = (
        select(
            Check.monitor_id,
            func.max(Check.id).label('last_id'),
            func.count().filter(recent).label('total'),
            func.count().filter(recent, Check.error.is_(None)).label('good'),
        )
        .group_by(Check.monitor_id)
        .subquery()
    )
    query = (
        select(Monitor, stats.c.total, stats.c.good, Check)
        .select_from(Monitor)
        .outerjoin(stats, stats.c.monitor_id == Monitor.id)
        .outerjoin(Check, Check.id == stats.c.last_id)
        .order_by(Monitor.id)
    )
    with Session(engine) as db:
        return [
            dict(id=m.id, name=m.name, url=m.url, interval=m.interval,
                 uptime=round(100 * good / total, 2) if total else None, last=last)
            for m, total, good, last in db.execute(query)
        ]

PageSize = Annotated[int, Query(ge=1, le=100)]
BeforeId = Annotated[int | None, Query(gt=0, le=2147483647, description="Return records with IDs below this value")]


def history_query(model, mid, limit, before_id):
    query = select(model).where(model.monitor_id == mid)
    if before_id is not None:
        query = query.where(model.id < before_id)
    return query.order_by(model.id.desc()).limit(limit)


@app.get('/monitors/{mid}/checks')
def history(mid: int, limit: PageSize = 100, before_id: BeforeId = None):
    with Session(engine) as db:
        if not db.get(Monitor,mid): raise HTTPException(404)
        return list(db.scalars(history_query(Check, mid, limit, before_id)))
def as_utc(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value

@app.get('/monitors/{mid}/incidents')
def incidents(mid: int, limit: PageSize = 100, before_id: BeforeId = None):
    with Session(engine) as db:
        if not db.get(Monitor, mid): raise HTTPException(404)
        rows = db.scalars(history_query(Incident, mid, limit, before_id))
        current = now()
        return [dict(id=i.id, monitor_id=i.monitor_id, started_at=i.started_at,
                     resolved_at=i.resolved_at, reason=i.reason,
                     duration_seconds=max(0, (as_utc(i.resolved_at or current)
                                               - as_utc(i.started_at)).total_seconds()))
                for i in rows]

@app.delete('/monitors/{mid}',status_code=204)
def delete(mid:int):
    with Session(engine) as db:
        m=db.scalar(select(Monitor).where(Monitor.id == mid).with_for_update())
        if not m: raise HTTPException(404)
        db.query(Incident).filter_by(monitor_id=mid).delete()
        db.query(Check).filter_by(monitor_id=mid).delete(); db.delete(m); db.commit()
