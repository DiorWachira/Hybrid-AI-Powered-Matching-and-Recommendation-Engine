"""Shared steps for recording, and taking back, the end of a hire from either side."""
from datetime import UTC, datetime
from typing import Iterable, Literal
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.employment import last_day_problem
from app.db.models import AuditEvent, EmploymentEnding, HiringSimulation, JobApplication
from app.schemas import EmploymentEnd, EmploymentEndRequest

Side = Literal["candidate", "recruiter"]
OTHER_SIDE = {"candidate": "employer", "recruiter": "candidate"}


def endings_for(db: Session, application_ids: Iterable[UUID]) -> dict[UUID, EmploymentEnd]:
    """Ended hires among these applications, keyed by application."""
    wanted = list(application_ids)
    if not wanted:
        return {}
    return {item.application_id: EmploymentEnd.model_validate(item) for item in db.scalars(select(EmploymentEnding).where(EmploymentEnding.application_id.in_(wanted)))}


def record_end(db: Session, application: JobApplication | None, payload: EmploymentEndRequest, side: Side, actor_user_id: UUID) -> EmploymentEnd:
    """Mark a hire as ended. The caller has locked the application row, so two sides cannot record it at once."""
    if application is None:
        raise HTTPException(status_code=404, detail="Application not found")
    if application.status != "hired":
        raise HTTPException(status_code=409, detail="Only a hire can be marked as ended")
    if db.scalar(select(HiringSimulation.job_id).where(HiringSimulation.hired_application_id == application.application_id)):
        raise HTTPException(status_code=409, detail="This hire was simulated. Undo the simulation instead")
    if db.get(EmploymentEnding, application.application_id) is not None:
        raise HTTPException(status_code=409, detail="This job is already marked as ended")
    # updated_at is when the application last changed status, which for a hire is the hire itself.
    problem = last_day_problem(payload.last_day, application.updated_at.date(), datetime.now(UTC).date())
    if problem:
        raise HTTPException(status_code=422, detail=problem)
    ending = EmploymentEnding(application_id=application.application_id, last_day=payload.last_day, reason=payload.reason, recorded_by=side, actor_user_id=actor_user_id, created_at=datetime.now(UTC))
    db.add(ending)
    db.add(AuditEvent(actor_user_id=actor_user_id, action="employment.ended", resource_type="application", resource_id=application.application_id, details={"reason": payload.reason, "recorded_by": side, "last_day": payload.last_day.isoformat()}))
    db.commit()
    return EmploymentEnd.model_validate(ending)


def remove_end(db: Session, application: JobApplication | None, side: Side, actor_user_id: UUID) -> dict[str, bool]:
    """Take back an ended hire, for a record made by mistake. Only the side that recorded it may."""
    if application is None:
        raise HTTPException(status_code=404, detail="Application not found")
    ending = db.get(EmploymentEnding, application.application_id)
    if ending is None:
        raise HTTPException(status_code=404, detail="This job is not marked as ended")
    if ending.recorded_by != side:
        raise HTTPException(status_code=409, detail=f"Only the {OTHER_SIDE[side]} can change this record")
    db.delete(ending)
    db.add(AuditEvent(actor_user_id=actor_user_id, action="employment.end_undone", resource_type="application", resource_id=application.application_id))
    db.commit()
    return {"removed": True}
