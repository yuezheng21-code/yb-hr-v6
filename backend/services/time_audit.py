"""
Tamper-evident journal for working-time records (Arbeitszeitnachweise).

Every insert, update and delete of a Timesheet or ClockEvent row made through the ORM appends
one entry to ``time_record_audit`` in the same database transaction:

    entry_hash = sha256(prev_hash + canonical JSON(record, action, actor, time, changes, snapshot))

so later changes to the journal break the chain, and a record edited directly in the database
no longer matches its last journal snapshot. On PostgreSQL a trigger also rejects UPDATE,
DELETE and TRUNCATE on the journal table. ``verify_chain`` checks both properties; the current
chain head can be anchored externally (qualified timestamp, e-mail to the works council /
tax advisor) so that even a rebuilt chain would be detectable.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, time
from typing import Any, Optional

from sqlalchemy import event, inspect, insert, select, text
from sqlalchemy.orm import Session

from backend.nul import clean_text

GENESIS = "0" * 64
_ADVISORY_LOCK_KEY = 727_001  # serialises journal appends across workers (PostgreSQL)
_IGNORED_FIELDS = {"updated_at"}
_registered = False


def _tracked() -> dict[type, str]:
    from backend.models.clock import ClockEvent
    from backend.models.timesheet import Timesheet
    return {Timesheet: "timesheet", ClockEvent: "clock_event"}


def _plain(value: Any) -> Any:
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, float):
        return round(value, 6)
    return value


def _normalized(column, value: Any) -> Any:
    """Value as it reads back from the database, so snapshots compare equal after a reload."""
    from backend.models.timesheet import TimeText

    if value is not None and isinstance(column.type, TimeText):
        bound = column.type.process_bind_param(value, None)
        return bound.strftime("%H:%M") if bound else None
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and column.type.python_type is float:
        return float(value)
    return _plain(value)


def snapshot(obj) -> dict:
    """The record as it will read back from the database. A NUL character (U+0000) never does, and a lone surrogate comes back as
    U+FFFD: the database layer cleans every bound string (F-26 / F-27, database.install_nul_filter) after this journal has looked at
    the object, so it is cleaned here too — else a text that came in through a request the guard does not read (chunked, over the
    limit, a form) is journaled as sent and verify_chain reports the record as edited directly in the database."""
    out = {}
    for attr in inspect(obj).mapper.column_attrs:
        if attr.key in _IGNORED_FIELDS:
            continue
        column = attr.columns[0]
        try:
            out[attr.key] = clean_text(_normalized(column, getattr(obj, attr.key)))
        except NotImplementedError:  # types without python_type
            out[attr.key] = clean_text(_plain(getattr(obj, attr.key)))
    return out


def _canonical(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _entry_hash(prev_hash: str, body: dict) -> str:
    return hashlib.sha256((prev_hash + "\n" + _canonical(body)).encode("utf-8")).hexdigest()


def _append(connection, entries: list[dict]) -> None:
    from backend.models.time_audit import TimeRecordAudit

    if not entries:
        return
    if connection.dialect.name == "postgresql":
        connection.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _ADVISORY_LOCK_KEY})
    table = TimeRecordAudit.__table__
    prev = connection.execute(select(table.c.entry_hash).order_by(table.c.id.desc()).limit(1)).scalar() or GENESIS
    for body in entries:
        if body["action"] == "update":
            # Changes are taken against the last journaled state, so they are complete even when
            # the ORM no longer holds the old value (expired attributes).
            last = connection.execute(select(table.c.snapshot).where(
                table.c.record_type == body["record_type"], table.c.record_id == body["record_id"])
                .order_by(table.c.id.desc()).limit(1)).scalar()
            before = json.loads(last) if last else {}
            body["changes"] = {k: [before.get(k), v] for k, v in body["snapshot"].items() if before.get(k) != v}
            if last and not body["changes"]:
                continue
        digest = _entry_hash(prev, body)
        connection.execute(insert(table).values(
            record_type=body["record_type"], record_id=body["record_id"], action=body["action"],
            actor=body["actor"], actor_role=body["actor_role"],
            recorded_at=datetime.fromisoformat(body["recorded_at"]),
            changes=_canonical(body["changes"]) if body["changes"] else None,
            snapshot=_canonical(body["snapshot"]), prev_hash=prev, entry_hash=digest,
        ))
        prev = digest


def _body(record_type: str, obj, action: str, actor, changes: Optional[dict] = None) -> dict:
    return {"record_type": record_type, "record_id": obj.id, "action": action,
            "actor": actor[0] if actor else "system", "actor_role": actor[1] if actor else None,
            "recorded_at": datetime.utcnow().replace(microsecond=0).isoformat(),
            "changes": changes or {}, "snapshot": snapshot(obj)}


def _after_flush(session: Session, _ctx) -> None:
    tracked = _tracked()
    actor = session.info.get("actor")
    entries = []
    for obj in session.new:
        record_type = tracked.get(type(obj))
        if record_type:
            entries.append(_body(record_type, obj, "create", actor))
    for obj in session.dirty:
        record_type = tracked.get(type(obj))
        if record_type and session.is_modified(obj, include_collections=False):
            entries.append(_body(record_type, obj, "update", actor))
    for obj in session.deleted:
        record_type = tracked.get(type(obj))
        if record_type:
            entries.append(_body(record_type, obj, "delete", actor))
    if entries:
        _append(session.connection(), entries)


def register() -> None:
    global _registered
    if not _registered:
        event.listen(Session, "after_flush", _after_flush)
        _registered = True


def set_actor(session: Session, username: str, role: Optional[str]) -> None:
    session.info["actor"] = (username, role)


def install_db_guards(engine) -> None:
    """PostgreSQL: make the journal append-only even for the application's own DB user."""
    if engine.dialect.name != "postgresql":
        return
    with engine.begin() as conn:
        conn.execute(text("""
            CREATE OR REPLACE FUNCTION time_record_audit_append_only() RETURNS trigger AS $$
            BEGIN
                RAISE EXCEPTION 'time_record_audit is append-only';
            END;
            $$ LANGUAGE plpgsql"""))
        conn.execute(text("DROP TRIGGER IF EXISTS trg_time_record_audit_no_change ON time_record_audit"))
        conn.execute(text("""
            CREATE TRIGGER trg_time_record_audit_no_change
            BEFORE UPDATE OR DELETE ON time_record_audit
            FOR EACH ROW EXECUTE FUNCTION time_record_audit_append_only()"""))
        conn.execute(text("DROP TRIGGER IF EXISTS trg_time_record_audit_no_truncate ON time_record_audit"))
        conn.execute(text("""
            CREATE TRIGGER trg_time_record_audit_no_truncate
            BEFORE TRUNCATE ON time_record_audit
            FOR EACH STATEMENT EXECUTE FUNCTION time_record_audit_append_only()"""))


def ensure_baseline(db: Session) -> int:
    """Journal records that existed before the journal (action 'baseline'), once."""
    from backend.models.time_audit import TimeRecordAudit

    entries = []
    for model, record_type in _tracked().items():
        journaled = select(TimeRecordAudit.record_id).where(TimeRecordAudit.record_type == record_type)
        for obj in db.scalars(select(model).where(model.id.not_in(journaled)).order_by(model.id)).all():
            entries.append(_body(record_type, obj, "baseline", ("system", None)))
    if entries:
        _append(db.connection(), entries)
        db.commit()
    return len(entries)


def history(db: Session, record_type: str, record_id: int) -> list[dict]:
    from backend.models.time_audit import TimeRecordAudit

    rows = db.scalars(select(TimeRecordAudit).where(TimeRecordAudit.record_type == record_type,
                                                    TimeRecordAudit.record_id == record_id)
                      .order_by(TimeRecordAudit.id)).all()
    return [{"id": r.id, "action": r.action, "actor": r.actor, "actor_role": r.actor_role,
             "recorded_at": r.recorded_at.isoformat() + "Z", "changes": json.loads(r.changes) if r.changes else {},
             "entry_hash": r.entry_hash} for r in rows]


def _differs(journaled: dict, live: dict) -> bool:
    """Does the live record differ from its last journal snapshot? A column the model gained after that entry (e.g.
    clock_events.unassigned_site, 实施总计划 0.6) is absent from the old snapshot: its neutral value (NULL / false) on the
    live row is the migration's back-fill, not an edit. Any other value, or any other difference, still counts."""
    for key in set(journaled) | set(live):
        if key not in journaled and live.get(key) in (None, False):
            continue
        if journaled.get(key) != live.get(key) or (key in journaled) != (key in live):
            return True
    return False


def verify_chain(db: Session, max_issues: int = 50) -> dict:
    """Recompute the whole chain and compare every live record with its last journal snapshot."""
    from backend.models.time_audit import TimeRecordAudit

    issues: list[dict] = []
    prev = GENESIS
    count = 0
    latest: dict[tuple[str, int], tuple[str, str]] = {}
    for row in db.execute(select(TimeRecordAudit).order_by(TimeRecordAudit.id)).scalars():
        count += 1
        body = {"record_type": row.record_type, "record_id": row.record_id, "action": row.action,
                "actor": row.actor, "actor_role": row.actor_role,
                "recorded_at": row.recorded_at.replace(microsecond=0).isoformat(),
                "changes": json.loads(row.changes) if row.changes else {}, "snapshot": json.loads(row.snapshot)}
        if row.prev_hash != prev:
            issues.append({"entry_id": row.id, "problem": "chain_link", "detail": "前一条哈希不匹配（条目被删除或插入）"})
        elif _entry_hash(prev, body) != row.entry_hash:
            issues.append({"entry_id": row.id, "problem": "entry_modified", "detail": "条目内容与哈希不符（日志被改动）"})
        prev = row.entry_hash
        latest[(row.record_type, row.record_id)] = (row.action, row.snapshot)
        if len(issues) >= max_issues:
            break
    untracked = 0
    for model, record_type in _tracked().items():
        for obj in db.scalars(select(model)).all():
            last = latest.get((record_type, obj.id))
            if last is None:
                untracked += 1
            elif last[0] == "delete" or _differs(clean_text(json.loads(last[1])), json.loads(_canonical(snapshot(obj)))):
                # (the earlier entry is read through the same cleaning as a new snapshot: an entry written before the cleaning
                # held the NUL that the database dropped from the row, and the journal cannot be rewritten)
                if len(issues) < max_issues:
                    issues.append({"record_type": record_type, "record_id": obj.id, "problem": "record_differs",
                                   "detail": "当前数据与最后一次留痕不一致（绕过系统直接改库）"})
    return {"ok": not issues and not untracked, "entries": count, "head_hash": prev,
            "untracked_records": untracked, "issues": issues,
            "checked_at": datetime.utcnow().replace(microsecond=0).isoformat() + "Z"}
