"""Recording that a hire has ended: the candidate resigned, or the employer let them go."""
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.core.employment import last_day_problem
from app.db.models import Employer, EmploymentEnding, JobPosting, UserRole
from app.db.postgres import get_db
from app.main import app

TODAY = date(2026, 11, 30)
HIRED_ON = date(2026, 10, 1)


def test_last_day_between_the_hire_and_today_is_accepted():
    assert last_day_problem(HIRED_ON, HIRED_ON, TODAY) is None
    assert last_day_problem(TODAY, HIRED_ON, TODAY) is None
    assert last_day_problem(date(2026, 11, 2), HIRED_ON, TODAY) is None


def test_last_day_allows_one_day_of_clock_difference():
    # The viewer's calendar can run a day ahead of or behind the server's UTC date.
    assert last_day_problem(TODAY + timedelta(days=1), HIRED_ON, TODAY) is None
    assert last_day_problem(HIRED_ON - timedelta(days=1), HIRED_ON, TODAY) is None


def test_last_day_in_the_future_or_before_the_hire_is_refused():
    assert last_day_problem(TODAY + timedelta(days=2), HIRED_ON, TODAY) == "The last working day cannot be in the future"
    assert last_day_problem(HIRED_ON - timedelta(days=2), HIRED_ON, TODAY) == "The last working day cannot be before the hire date"


@pytest.fixture
def api_client():
    database = MagicMock(spec=Session)
    user = SimpleNamespace(user_id=uuid4(), role=UserRole.candidate)
    previous = app.dependency_overrides.copy()
    app.dependency_overrides[get_db] = lambda: database
    app.dependency_overrides[get_current_user] = lambda: user
    with TestClient(app) as client:
        yield client, database, user
    app.dependency_overrides.clear()
    app.dependency_overrides.update(previous)


def _hire(status="hired", hired_days_ago=30):
    return SimpleNamespace(application_id=uuid4(), candidate_id=uuid4(), job_id=uuid4(), status=status, updated_at=datetime.now(UTC) - timedelta(days=hired_days_ago))


def _ending(application, recorded_by):
    return SimpleNamespace(application_id=application.application_id, last_day=date.today(), reason="resigned", recorded_by=recorded_by, created_at=datetime.now(UTC))


def _wire(database, application, *, ending=None, simulated=False, owner=None):
    """Answer the endpoint's lookups: the locked application, any simulation, the job's owner and an existing ending."""
    database.scalar.side_effect = [application, uuid4() if simulated else None]
    job = SimpleNamespace(job_id=application.job_id if application else uuid4(), employer_id=uuid4())
    lookups = {EmploymentEnding: ending, JobPosting: job, Employer: SimpleNamespace(user_id=owner)}
    database.get.side_effect = lambda model, identifier: lookups.get(model)
    return job


def _added(database, model):
    return [call.args[0] for call in database.add.call_args_list if isinstance(call.args[0], model)]


def _body(days_ago=0, reason="resigned"):
    return {"reason": reason, "last_day": (date.today() - timedelta(days=days_ago)).isoformat()}


def test_candidate_records_leaving_a_job(api_client):
    client, database, user = api_client
    application = _hire()
    _wire(database, application)
    response = client.post(f"/api/candidates/me/applications/{application.application_id}/employment-end", json=_body(2, "dismissed"))
    assert response.status_code == 200
    assert response.json()["reason"] == "dismissed" and response.json()["recorded_by"] == "candidate"
    [ending] = _added(database, EmploymentEnding)
    assert ending.application_id == application.application_id and ending.actor_user_id == user.user_id
    assert any(getattr(call.args[0], "action", None) == "employment.ended" for call in database.add.call_args_list)
    database.commit.assert_called_once()


@pytest.mark.parametrize("status", ["submitted", "reviewing", "shortlisted", "interviewed", "rejected", "withdrawn"])
def test_only_a_hire_can_be_ended(api_client, status):
    client, database, _ = api_client
    application = _hire(status)
    _wire(database, application)
    response = client.post(f"/api/candidates/me/applications/{application.application_id}/employment-end", json=_body())
    assert response.status_code == 409
    database.commit.assert_not_called()


def test_a_job_cannot_be_ended_twice(api_client):
    client, database, _ = api_client
    application = _hire()
    _wire(database, application, ending=_ending(application, "recruiter"))
    response = client.post(f"/api/candidates/me/applications/{application.application_id}/employment-end", json=_body())
    assert response.status_code == 409 and response.json()["detail"] == "This job is already marked as ended"
    database.commit.assert_not_called()


def test_a_simulated_hire_is_undone_rather_than_ended(api_client):
    client, database, _ = api_client
    application = _hire()
    _wire(database, application, simulated=True)
    response = client.post(f"/api/candidates/me/applications/{application.application_id}/employment-end", json=_body())
    assert response.status_code == 409 and "simulated" in response.json()["detail"]
    database.commit.assert_not_called()


@pytest.mark.parametrize("body", [
    {"reason": "resigned", "last_day": (date.today() + timedelta(days=5)).isoformat()},
    {"reason": "resigned", "last_day": (date.today() - timedelta(days=90)).isoformat()},
    {"reason": "retired", "last_day": date.today().isoformat()},
    {"reason": "resigned"},
])
def test_invalid_last_day_or_reason_is_refused(api_client, body):
    client, database, _ = api_client
    application = _hire(hired_days_ago=30)
    _wire(database, application)
    response = client.post(f"/api/candidates/me/applications/{application.application_id}/employment-end", json=body)
    assert response.status_code == 422
    database.commit.assert_not_called()


def test_candidates_cannot_end_someone_elses_job(api_client):
    client, database, _ = api_client
    _wire(database, None)
    assert client.post(f"/api/candidates/me/applications/{uuid4()}/employment-end", json=_body()).status_code == 404
    assert client.delete(f"/api/candidates/me/applications/{uuid4()}/employment-end").status_code == 404
    database.commit.assert_not_called()


def test_candidate_undoes_only_their_own_record(api_client):
    client, database, _ = api_client
    application = _hire()
    own = _ending(application, "candidate")
    _wire(database, application, ending=own)
    assert client.delete(f"/api/candidates/me/applications/{application.application_id}/employment-end").json() == {"removed": True}
    database.delete.assert_called_once_with(own)
    database.commit.assert_called_once()

    database.reset_mock()
    _wire(database, application, ending=_ending(application, "recruiter"))
    response = client.delete(f"/api/candidates/me/applications/{application.application_id}/employment-end")
    assert response.status_code == 409 and response.json()["detail"] == "Only the employer can change this record"
    database.delete.assert_not_called()

    database.reset_mock()
    _wire(database, application)
    assert client.delete(f"/api/candidates/me/applications/{application.application_id}/employment-end").status_code == 404


def test_recruiter_ends_a_hire_on_their_own_role(api_client):
    client, database, user = api_client
    user.role = UserRole.recruiter
    application = _hire()
    job = _wire(database, application, owner=user.user_id)
    response = client.post(f"/api/jobs/{job.job_id}/applications/{application.application_id}/employment-end", json=_body(0, "dismissed"))
    assert response.status_code == 200 and response.json()["recorded_by"] == "recruiter"
    [ending] = _added(database, EmploymentEnding)
    assert ending.reason == "dismissed"
    database.commit.assert_called_once()

    database.reset_mock()
    _wire(database, application, ending=_ending(application, "candidate"), owner=user.user_id)
    response = client.delete(f"/api/jobs/{job.job_id}/applications/{application.application_id}/employment-end")
    assert response.status_code == 409 and response.json()["detail"] == "Only the candidate can change this record"


def test_recruiters_cannot_end_hires_on_other_employers_roles(api_client):
    client, database, user = api_client
    user.role = UserRole.recruiter
    application = _hire()
    job = _wire(database, application, owner=uuid4())
    assert client.post(f"/api/jobs/{job.job_id}/applications/{application.application_id}/employment-end", json=_body()).status_code == 403
    assert client.delete(f"/api/jobs/{job.job_id}/applications/{application.application_id}/employment-end").status_code == 403
    database.commit.assert_not_called()


@pytest.mark.parametrize("role,path", [
    (UserRole.recruiter, "/api/candidates/me/applications/{id}/employment-end"),
    (UserRole.admin, "/api/candidates/me/applications/{id}/employment-end"),
    (UserRole.candidate, "/api/jobs/{id}/applications/{id}/employment-end"),
    (UserRole.admin, "/api/jobs/{id}/applications/{id}/employment-end"),
])
def test_each_side_uses_its_own_endpoint(api_client, role, path):
    client, database, user = api_client
    user.role = role
    url = path.format(id=uuid4())
    assert client.post(url, json=_body()).status_code == 403
    assert client.delete(url).status_code == 403
    database.commit.assert_not_called()
