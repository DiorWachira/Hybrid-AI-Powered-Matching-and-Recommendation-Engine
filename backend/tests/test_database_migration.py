import os
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4
from unittest.mock import Mock

import pytest
from docx import Document
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from fastapi.testclient import TestClient

from app import config as app_config
from app.api import candidates, matches
from app.db.postgres import get_db
from app.main import app
from app.schemas import MatchCandidateResponse
from app.utils.security import create_access_token, hash_password
from app.db.base import Base
from app.db.graph_sync import ensure_graph_schema, sync_graph_events
from app.db.models import Candidate, Employer, JobApplication, JobPosting, MatchResult, MfaRecoveryCode, User, UserRole
from app.db.neo4j_db import get_neo4j_driver

pytestmark = pytest.mark.skipif(os.getenv("RUN_DATABASE_MIGRATION_TESTS") != "1", reason="requires local disposable PostgreSQL database privileges and Neo4j")


@pytest.fixture
def migrated_database(monkeypatch):
    settings = app_config.get_settings()
    source_url = make_url(settings.database_url)
    if source_url.host not in {"localhost", "127.0.0.1"}:
        pytest.skip("migration tests only run on local PostgreSQL")
    source_url = source_url.set(host="127.0.0.1").update_query_dict({"connect_timeout": "5"})
    database_name = "jobbridge_test_" + uuid4().hex
    admin = create_engine(source_url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    test_url = source_url.set(database=database_name)
    engine = create_engine(test_url)
    with admin.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{database_name}"'))
    configuration = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    configuration.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "alembic"))
    monkeypatch.setattr(app_config, "get_settings", lambda: SimpleNamespace(database_url=test_url.render_as_string(hide_password=False)))
    try:
        command.upgrade(configuration, "head")
        yield engine, configuration
    finally:
        engine.dispose()
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE "{database_name}" WITH (FORCE)'))
        admin.dispose()


def test_migration_metadata_constraints_and_roundtrip(migrated_database):
    engine, configuration = migrated_database
    with engine.connect() as connection:
        differences = compare_metadata(MigrationContext.configure(connection), Base.metadata)
        assert differences == []
    with Session(engine) as database:
        candidate_user = User(email="candidate@example.test", password_hash="not-a-login", role=UserRole.candidate)
        employer_user = User(email="recruiter@example.test", password_hash="not-a-login", role=UserRole.recruiter)
        database.add_all([candidate_user, employer_user])
        database.flush()
        candidate = Candidate(user_id=candidate_user.user_id, full_name="Migration Test", years_experience=2)
        employer = Employer(user_id=employer_user.user_id, company_name="Test")
        database.add_all([candidate, employer])
        database.flush()
        job = JobPosting(employer_id=employer.employer_id, title="Test", description="Test role", salary_range_min=100, salary_range_max=200)
        database.add(job)
        database.flush()
        candidate_id, job_id = candidate.candidate_id, job.job_id
        database.add(JobApplication(candidate_id=candidate_id, job_id=job_id))
        database.commit()
        assert database.scalar(text("SELECT count(*) FROM graph_sync_events")) == 3
        database.rollback()
        with pytest.raises(IntegrityError):
            database.add(JobApplication(candidate_id=candidate_id, job_id=job_id))
            database.commit()
        database.rollback()
        with pytest.raises(IntegrityError):
            database.execute(text("UPDATE job_postings SET salary_range_min = 300 WHERE job_id = :id"), {"id": job_id})
        database.rollback()
        database.execute(text("UPDATE candidates SET skills = ARRAY['SQL'] WHERE candidate_id = :id"), {"id": candidate_id})
        database.rollback()
        assert database.scalar(text("SELECT count(*) FROM graph_sync_events")) == 3
    command.downgrade(configuration, "20260924_0004")
    assert "job_applications" not in inspect(engine).get_table_names()
    command.upgrade(configuration, "head")
    with engine.connect() as connection:
        assert compare_metadata(MigrationContext.configure(connection), Base.metadata) == []


def test_graph_projection_update_delete_and_same_title_jobs(migrated_database):
    engine, configuration = migrated_database
    identifiers = [uuid4() for _ in range(4)]
    candidate_id, first_job_id, second_job_id, application_id = identifiers
    skill_name = "test-skill-" + uuid4().hex
    industry = "test-industry-" + uuid4().hex
    with get_neo4j_driver() as driver:
        ensure_graph_schema(driver)
        try:
            with Session(engine) as database:
                candidate_user = User(email="candidate@example.test", password_hash="not-a-login", role=UserRole.candidate)
                employer_user = User(email="employer@example.test", password_hash="not-a-login", role=UserRole.recruiter)
                database.add_all([candidate_user, employer_user])
                database.flush()
                employer = Employer(user_id=employer_user.user_id, company_name="Test", industry=industry)
                database.add(employer)
                database.add(Candidate(candidate_id=candidate_id, user_id=candidate_user.user_id, full_name="Test", skills=[skill_name.upper()]))
                database.flush()
                database.add_all([JobPosting(job_id=identifier, employer_id=employer.employer_id, title="Same title", description="Test", required_skills=[skill_name]) for identifier in (first_job_id, second_job_id)])
                database.flush()
                database.add(JobApplication(application_id=application_id, candidate_id=candidate_id, job_id=first_job_id))
                database.commit()
                assert sync_graph_events(database, driver) == 4
                assert sync_graph_events(database, driver) == 0
                saved = MatchResult(candidate_id=candidate_id, job_id=first_job_id, hard_rule_passed=True)
                database.add(saved)
                database.commit()
                graph_view = matches.read_match_graph(saved.match_id, SimpleNamespace(role=UserRole.admin), database)
                assert graph_view["state"] == "current_projection"
                assert {edge["label"] for edge in graph_view["edges"]} >= {"HAS_SKILL", "REQUIRES_SKILL", "APPLIED_TO"}
                assert len(graph_view["nodes"]) == 3
                database.rollback()
                with driver.session(database="neo4j") as graph:
                    assert graph.run("MATCH (job:Job) WHERE job.id IN $ids RETURN count(job) AS count", ids=[str(first_job_id), str(second_job_id)]).single()["count"] == 2
                    # Spellings that differ only by case share one node, whichever arrived first.
                    assert graph.run("MATCH (skill:Skill) WHERE toLower(skill.name) = $skill RETURN collect(skill.name) AS names", skill=skill_name).single()["names"] in ([skill_name], [skill_name.upper()])
                    assert graph.run("MATCH (:Candidate {id: $id})-[:HAS_SKILL]->(skill:Skill) WHERE toLower(skill.name) = $skill RETURN count(*) AS count", id=str(candidate_id), skill=skill_name).single()["count"] == 1
                    assert graph.run("MATCH ()-[edge:APPLIED_TO {application_id: $id}]->() RETURN edge.status AS status", id=str(application_id)).single()["status"] == "submitted"
                database.get(Candidate, candidate_id).skills = []
                database.get(JobApplication, application_id).status = "shortlisted"
                database.commit()
                assert sync_graph_events(database, driver) == 2
                with driver.session(database="neo4j") as graph:
                    assert graph.run("MATCH (:Candidate {id: $id})-[:HAS_SKILL]->() RETURN count(*) AS count", id=str(candidate_id)).single()["count"] == 0
                    assert graph.run("MATCH ()-[edge:APPLIED_TO {application_id: $id}]->() RETURN edge.status AS status", id=str(application_id)).single()["status"] == "shortlisted"
                database.delete(database.get(JobPosting, first_job_id))
                database.commit()
                assert sync_graph_events(database, driver) == 2
                with driver.session(database="neo4j") as graph:
                    assert graph.run("MATCH (job:Job {id: $id}) RETURN count(job) AS count", id=str(first_job_id)).single()["count"] == 0
        finally:
            with driver.session(database="neo4j") as graph:
                graph.run("MATCH (node) WHERE node.id IN $ids DETACH DELETE node", ids=[str(identifier) for identifier in identifiers]).consume()
                graph.run("MATCH (node) WHERE node.name IN $names AND NOT (node)--() DELETE node", names=[skill_name, skill_name.upper(), industry]).consume()


def test_resume_upload_persists_profile_and_projects_skills(migrated_database, monkeypatch):
    engine, configuration = migrated_database
    candidate_id = uuid4()
    candidate_user_id = uuid4()
    recruiter_user_id = uuid4()
    other_user_id = uuid4()

    def database_dependency():
        with Session(engine) as database:
            yield database

    with Session(engine) as database:
        database.add_all([
            User(user_id=candidate_user_id, email="upload@example.test", password_hash="disabled", role=UserRole.candidate),
            User(user_id=recruiter_user_id, email="recruiter@example.test", password_hash="disabled", role=UserRole.recruiter),
            User(user_id=other_user_id, email="other@example.test", password_hash="disabled", role=UserRole.candidate),
        ])
        database.flush()
        database.add_all([
            Candidate(candidate_id=candidate_id, user_id=candidate_user_id, full_name="Upload Candidate", years_experience=4, expected_salary=50000, work_authorized=True, certifications=["CPA"]),
            Candidate(user_id=other_user_id, full_name="Other Candidate", years_experience=0),
        ])
        database.commit()
    scorer = Mock(side_effect=AssertionError("Resume upload must not invoke scoring"))
    monkeypatch.setattr(candidates, "_score_candidate", scorer)
    previous = app.dependency_overrides.copy()
    app.dependency_overrides[get_db] = database_dependency
    headers = {"Authorization": "Bearer " + create_access_token(candidate_user_id, "candidate")}
    document = Document()
    document.add_paragraph("Name: Upload Candidate")
    document.add_paragraph("Email: upload@example.test. Phone: +254712345678")
    document.add_paragraph("SQL and Python reporting in Nairobi.")
    resume = BytesIO()
    document.save(resume)
    files = {"resume": ("sample.docx", resume.getvalue(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")}
    with get_neo4j_driver() as driver:
        try:
            ensure_graph_schema(driver)
            with TestClient(app) as client:
                assert client.post("/api/candidates/upload-resume", files=files).status_code == 401
                recruiter_headers = {"Authorization": "Bearer " + create_access_token(recruiter_user_id, "recruiter")}
                assert client.post("/api/candidates/upload-resume", files=files, headers=recruiter_headers).status_code == 403
                response = client.post("/api/candidates/upload-resume", files=files, headers=headers)
                assert response.status_code == 200
                profile = response.json()
                assert set(profile["skills"]) == {"SQL", "Python"}
                assert profile["years_experience"] == 4
                assert profile["expected_salary"] == "50000.00"
                assert profile["work_authorized"] is True
                assert profile["certifications"] == ["CPA"]
                for identifier in ("Upload Candidate", "upload@example.test", "+254712345678", "Nairobi"):
                    assert identifier not in profile["parsed_resume_text"]
                assert client.get("/api/candidates/me", headers=headers).json() == profile
                other_headers = {"Authorization": "Bearer " + create_access_token(other_user_id, "candidate")}
                assert not client.get("/api/candidates/me", headers=other_headers).json()["skills"]
                assert client.post("/api/candidates/upload-resume", files={"resume": ("invalid.docx", b"not a docx")}, headers=headers).status_code == 415
                assert client.get("/api/candidates/me", headers=headers).json() == profile
                with Session(engine) as database:
                    assert database.get(Candidate, candidate_id).parsed_resume_text == profile["parsed_resume_text"]
                    database.rollback()
                    assert sync_graph_events(database, driver) > 0
                    assert sync_graph_events(database, driver) == 0
                with driver.session(database="neo4j") as graph:
                    names = graph.run("MATCH (:Candidate {id: $id})-[:HAS_SKILL]->(skill:Skill) RETURN toLower(skill.name) AS name", id=str(candidate_id)).value("name")
                    assert set(names) == {"sql", "python"}
                scorer.assert_not_called()
        finally:
            app.dependency_overrides.clear()
            app.dependency_overrides.update(previous)
            with Session(engine) as database:
                identifiers = [str(profile.candidate_id) for profile in database.query(Candidate).all()]
            with driver.session(database="neo4j") as graph:
                graph.run("MATCH (node:Candidate) WHERE node.id IN $ids DETACH DELETE node", ids=identifiers).consume()


def test_candidate_profile_browsing_and_saved_removal(migrated_database, monkeypatch):
    engine, configuration = migrated_database

    def database_dependency():
        with Session(engine) as database:
            yield database

    scorer = Mock(side_effect=AssertionError("Self-service reads and unsave must not score"))
    monkeypatch.setattr(candidates, "_score_candidate", scorer)
    previous = app.dependency_overrides.copy()
    app.dependency_overrides[get_db] = database_dependency
    try:
        with TestClient(app) as client:
            def account(email, role):
                response = client.post("/api/auth/register", json={"email": email, "password": "IsolatedTestOnly123!", "role": role, "full_name": "Profile Candidate", "company_name": "Browse Employer"})
                assert response.status_code == 201
                return {"Authorization": "Bearer " + response.json()["access_token"]}

            owner = account("profile@example.org", "candidate")
            other = account("second-profile@example.org", "candidate")
            recruiter = account("browse-employer@example.org", "recruiter")
            original = client.get("/api/candidates/me", headers=owner).json()
            changed = client.put("/api/candidates/me", headers=owner, json={**original, "years_experience": 4, "skills": ["SQL", "SQL", " Excel "], "certifications": ["CPA"], "expected_salary": "75000.50", "work_authorized": False, "parsed_resume_text": "Preserved resume text"})
            assert changed.status_code == 200
            assert changed.json()["skills"] == ["SQL", "Excel"]
            assert changed.json()["expected_salary"] == "75000.50"
            assert changed.json()["work_authorized"] is False
            assert client.get("/api/candidates/me", headers=owner).json() == changed.json()
            cleared = client.put("/api/candidates/me", headers=owner, json={**changed.json(), "expected_salary": None, "work_authorized": None})
            assert cleared.status_code == 200
            assert cleared.json()["expected_salary"] is None
            assert cleared.json()["work_authorized"] is None
            assert cleared.json()["parsed_resume_text"] == "Preserved resume text"
            assert client.put("/api/candidates/me", headers=recruiter, json=original).status_code == 403
            assert client.put("/api/candidates/me", headers=owner, json={**original, "years_experience": 61}).status_code == 422
            second = client.get("/api/candidates/me", headers=other).json()
            assert second["years_experience"] == 0

            job_ids = []
            for index in range(24):
                response = client.post("/api/jobs/create", headers=recruiter, json={"title": "100% Role" if index == 0 else f"Browse Role {index}", "description": "A sufficiently detailed browse fixture description", "location": "Nairobi" if index % 2 == 0 else "Mombasa", "salary_range_max": 1000 + index, "required_experience_years": index % 5, "required_skills": ["SQL"]})
                assert response.status_code == 201
                job_ids.append(response.json()["job_id"])
            assert client.patch(f"/api/jobs/{job_ids[-1]}/status", headers=recruiter, json={"status": "closed"}).status_code == 200
            page_ids = []
            for offset in range(0, 25, 5):
                response = client.get(f"/api/candidates/opportunities?offset={offset}&limit=5", headers=owner)
                assert response.status_code == 200
                assert all(item["match_score"] is None for item in response.json())
                page_ids.extend(item["job_id"] for item in response.json())
            assert len(page_ids) == len(set(page_ids)) == 23
            assert set(page_ids) == set(job_ids[:-1])
            filtered = client.get("/api/candidates/opportunities?query=SQL&location=Nairobi&minimum_salary=1010&maximum_experience=2&limit=100", headers=owner)
            assert filtered.status_code == 200
            assert {item["job_id"] for item in filtered.json()} == {job_ids[index] for index in range(10, 23) if index % 2 == 0 and index % 5 <= 2}
            literal = client.get("/api/candidates/opportunities", params={"query": "100%"}, headers=owner).json()
            assert [item["job_id"] for item in literal] == [job_ids[0]]
            assert client.get("/api/candidates/opportunities?sort=salary&limit=1", headers=owner).json()[0]["job_id"] == job_ids[-2]
            with Session(engine) as database:
                database.execute(text("INSERT INTO candidate_opportunities(candidate_id, job_id, status) VALUES (CAST(:candidate AS uuid), CAST(:job AS uuid), 'saved')"), [{"candidate": original["candidate_id"], "job": job_ids[0]}, {"candidate": original["candidate_id"], "job": job_ids[-1]}, {"candidate": second["candidate_id"], "job": job_ids[0]}])
                database.execute(text("INSERT INTO job_applications(candidate_id, job_id, status) VALUES (CAST(:candidate AS uuid), CAST(:job AS uuid), 'submitted')"), {"candidate": original["candidate_id"], "job": job_ids[0]})
                database.commit()
            saved = client.get("/api/candidates/opportunities?activity=saved", headers=owner).json()
            assert {item["job_id"] for item in saved} == {job_ids[0], job_ids[-1]}
            assert next(item for item in saved if item["job_id"] == job_ids[-1])["job_status"] == "closed"
            assert client.delete(f"/api/candidates/opportunities/{job_ids[0]}", headers=owner).json() == {"removed": True}
            assert client.delete(f"/api/candidates/opportunities/{job_ids[0]}", headers=owner).json() == {"removed": False}
            assert len(client.get("/api/candidates/opportunities?activity=saved", headers=other).json()) == 1
            assert len(client.get("/api/candidates/me/applications", headers=owner).json()) == 1
            with Session(engine) as database:
                database.execute(text("UPDATE candidate_opportunities SET status='applied' WHERE candidate_id=CAST(:candidate AS uuid) AND job_id=CAST(:job AS uuid)"), {"candidate": original["candidate_id"], "job": job_ids[-1]})
                database.commit()
            assert client.delete(f"/api/candidates/opportunities/{job_ids[-1]}", headers=owner).json() == {"removed": False}
            assert len(client.get("/api/candidates/opportunities?activity=applied", headers=owner).json()) == 1
            scorer.assert_not_called()
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous)


def test_authenticated_application_and_match_workflow(migrated_database, monkeypatch):
    engine, configuration = migrated_database

    def database_dependency():
        with Session(engine) as database:
            yield database

    def score(candidate, job, semantic_score=None):
        return MatchCandidateResponse(candidate_id=candidate.candidate_id, full_name=candidate.full_name, hard_rule_passed=True, rule_reasons=[], skill_overlap=0.8, semantic_score=0.7, growth_score=0.6, final_score=0.75, recommended=True)

    candidate_score = Mock(side_effect=score)
    monkeypatch.setattr(candidates, "_score_candidate", candidate_score)
    monkeypatch.setattr(matches, "_score_candidate", score)
    # Batched encoder entry points; the scoring stub above ignores their values.
    monkeypatch.setattr(candidates, "job_similarities", lambda candidate_text, job_texts: [0.7] * len(job_texts))
    monkeypatch.setattr(matches, "semantic_similarities", lambda candidate_texts, job_text: [0.7] * len(candidate_texts))
    previous = app.dependency_overrides.copy()
    app.dependency_overrides[get_db] = database_dependency
    try:
        with TestClient(app) as client:
            def account(email, role):
                response = client.post("/api/auth/register", json={"email": email, "password": "IsolatedTestOnly123!", "role": role, "full_name": "Test Candidate", "company_name": "Test Employer"})
                assert response.status_code == 201
                login = client.post("/api/auth/login", json={"email": email, "password": "IsolatedTestOnly123!"})
                assert login.status_code == 200
                return {"Authorization": "Bearer " + login.json()["access_token"]}

            candidate_headers = account("candidate@example.org", "candidate")
            recruiter_headers = account("recruiter@example.org", "recruiter")
            other_headers = account("other@example.org", "recruiter")
            job_payload = {"title": "Analyst", "description": "A sufficiently detailed job description", "required_skills": ["SQL"], "salary_range_min": 100, "salary_range_max": 200}
            created = client.post("/api/jobs/create", json=job_payload, headers=recruiter_headers)
            assert created.status_code == 201
            job_id = created.json()["job_id"]
            own_jobs = client.get("/api/jobs/mine", headers=recruiter_headers)
            assert own_jobs.status_code == 200
            assert [job["job_id"] for job in own_jobs.json()] == [job_id]
            assert own_jobs.json()[0]["posted_at"]
            assert client.get("/api/jobs/mine", headers=other_headers).json() == []
            assert client.get("/api/jobs/mine", headers=candidate_headers).status_code == 403
            assert client.patch(f"/api/jobs/{job_id}/status", json={"status": "closed"}, headers=other_headers).status_code == 403
            for posting_status in ("closed", "open"):
                changed = client.patch(f"/api/jobs/{job_id}/status", json={"status": posting_status}, headers=recruiter_headers)
                assert changed.status_code == 200
                assert changed.json() == {**created.json(), "status": posting_status}
            edited = client.put(f"/api/jobs/{job_id}", json={**job_payload, "title": "Senior Analyst", "requires_work_authorization": True}, headers=recruiter_headers)
            assert edited.status_code == 200
            assert edited.json()["salary_range_min"] == "100.00"
            assert edited.json()["required_skills"] == ["SQL"]
            assert edited.json()["requires_work_authorization"] is True
            initial_results = client.get(f"/api/matches/jobs/{job_id}", headers=recruiter_headers)
            assert initial_results.status_code == 200
            assert initial_results.json()["evaluated_at"] is None
            # The posting now requires work authorization. The eligibility rules run for real (only scoring is stubbed),
            # so the candidate is refused until they confirm it, and the refusal names the requirement.
            refused = client.post(f"/api/candidates/opportunities/{job_id}", json={"status": "applied"}, headers=candidate_headers)
            assert refused.status_code == 409
            assert refused.json()["detail"] == "You can't apply to this role yet. Needs confirmed work authorization; your profile does not confirm it."
            assert client.put("/api/candidates/me", json={"full_name": "Test Candidate", "work_authorized": True}, headers=candidate_headers).status_code == 200
            for _ in range(2):
                assert client.post(f"/api/candidates/opportunities/{job_id}", json={"status": "applied"}, headers=candidate_headers).status_code == 200
            candidate_score.reset_mock()
            applications = client.get("/api/candidates/me/applications", headers=candidate_headers).json()
            assert len(applications) == 1
            assert applications[0]["job_title"] == "Senior Analyst"
            assert applications[0]["company_name"] == "Test Employer"
            assert applications[0]["job_status"] == "open"
            candidate_score.assert_not_called()
            application_id = applications[0]["application_id"]
            # Withdrawing frees the job card, and registering interest again resubmits the same application.
            withdrawn = client.post(f"/api/candidates/me/applications/{application_id}/withdraw", headers=candidate_headers)
            assert withdrawn.status_code == 200 and withdrawn.json()["status"] == "withdrawn"
            assert client.get("/api/candidates/opportunities?activity=applied", headers=candidate_headers).json() == []
            assert client.post(f"/api/candidates/opportunities/{job_id}", json={"status": "applied"}, headers=candidate_headers).status_code == 200
            applications = client.get("/api/candidates/me/applications", headers=candidate_headers).json()
            assert [(item["application_id"], item["status"]) for item in applications] == [(application_id, "submitted")]
            candidate_score.reset_mock()
            assert client.get(f"/api/jobs/{job_id}/applications", headers=other_headers).status_code == 403
            applicant_list = client.get(f"/api/jobs/{job_id}/applications", headers=recruiter_headers)
            assert applicant_list.status_code == 200
            assert applicant_list.json()[0]["candidate_name"] == "Test Candidate"
            assert applicant_list.json()[0]["skills"] == []
            assert "parsed_resume_text" not in applicant_list.json()[0]
            assert "email" not in applicant_list.json()[0]
            assert client.get(f"/api/jobs/{job_id}/applications", headers=candidate_headers).status_code == 403
            updated = client.patch(f"/api/jobs/{job_id}/applications/{application_id}", json={"status": "reviewing"}, headers=recruiter_headers)
            assert updated.status_code == 200
            assert updated.json()["status"] == "reviewing"
            assert updated.json()["updated_at"] >= applications[0]["updated_at"]
            tracked = client.get("/api/candidates/me/applications", headers=candidate_headers).json()[0]
            assert tracked["status"] == "reviewing"
            assert tracked["updated_at"] == updated.json()["updated_at"]
            assert client.patch(f"/api/jobs/{job_id}/applications/{application_id}", json={"status": "shortlisted"}, headers=recruiter_headers).status_code == 200
            # Hiring must wait for a confirmed interview.
            assert client.patch(f"/api/jobs/{job_id}/applications/{application_id}", json={"status": "hired"}, headers=recruiter_headers).status_code == 409
            assert client.get("/api/candidates/me/employment", headers=candidate_headers).json() == []
            for application_status in ("interviewed", "hired"):
                assert client.patch(f"/api/jobs/{job_id}/applications/{application_id}", json={"status": application_status}, headers=recruiter_headers).status_code == 200
                assert client.get("/api/candidates/me/applications", headers=candidate_headers).json()[0]["status"] == application_status
            pipeline = client.get("/api/jobs/mine/pipeline", headers=recruiter_headers).json()
            assert pipeline["jobs_open"] == 1 and pipeline["applications_by_status"] == {"hired": 1}
            assert pipeline["jobs"] == {job_id: {"hired": 1}}
            assert client.get("/api/jobs/mine/pipeline", headers=other_headers).json()["applications_by_status"] == {}
            employment = client.get("/api/candidates/me/employment", headers=candidate_headers).json()
            assert [(role["job_title"], role["company_name"]) for role in employment] == [("Senior Analyst", "Test Employer")]
            assert client.get("/api/candidates/me/employment", headers=recruiter_headers).status_code == 403
            # A decided outcome cannot be withdrawn, and only the candidate may withdraw.
            assert client.post(f"/api/candidates/me/applications/{application_id}/withdraw", headers=candidate_headers).status_code == 409
            assert client.post(f"/api/candidates/me/applications/{application_id}/withdraw", headers=recruiter_headers).status_code == 403
            assert client.patch(f"/api/jobs/{job_id}/applications/{application_id}", json={"status": "reviewing"}, headers=recruiter_headers).status_code == 409
            candidate_score.assert_not_called()
            evaluated = client.post(f"/api/matches/evaluate/{job_id}", headers=recruiter_headers)
            assert evaluated.status_code == 200
            match_id = evaluated.json()["candidates"][0]["match_id"]
            assert evaluated.json()["candidates"][0]["missing_skills"] == ["SQL"]
            saved_results = client.get(f"/api/matches/jobs/{job_id}", headers=recruiter_headers)
            assert saved_results.status_code == 200
            assert saved_results.json() == evaluated.json()
            assert client.get(f"/api/matches/jobs/{job_id}", headers=other_headers).status_code == 403
            assert client.get(f"/api/matches/jobs/{job_id}", headers=candidate_headers).status_code == 403
            assert client.get(f"/api/matches/{match_id}", headers=candidate_headers).status_code == 200
            assert client.get(f"/api/matches/{match_id}", headers=other_headers).status_code == 403
            assert client.post(f"/api/matches/evaluate/{job_id}", headers=recruiter_headers).status_code == 200
            latest = client.get(f"/api/matches/jobs/{job_id}", headers=recruiter_headers).json()
            assert len(latest["candidates"]) == 1
            assert latest["candidates"][0]["match_id"] != match_id
            with Session(engine) as database:
                assert database.scalar(text("SELECT count(*) FROM match_results")) == 2
            assert client.get(f"/api/matches/{match_id}", headers=candidate_headers).status_code == 200
            closed = client.put(f"/api/jobs/{job_id}", json={**job_payload, "status": "closed"}, headers=recruiter_headers)
            assert closed.status_code == 200
            assert client.get("/api/jobs/").json() == []
            assert client.post(f"/api/candidates/opportunities/{job_id}", json={"status": "applied"}, headers=candidate_headers).status_code == 409
            with Session(engine) as database:
                admin = User(email="admin@example.org", password_hash=hash_password("TestAdminOnly123!"), role=UserRole.admin)
                database.add(admin)
                database.commit()
                admin_id = admin.user_id
            admin_headers = {"Authorization": "Bearer " + create_access_token(admin_id, "admin")}
            candidate_id = client.get("/api/auth/me", headers=candidate_headers).json()["user_id"]
            assert client.patch(f"/api/admin/users/{candidate_id}", json={"is_active": False}, headers=recruiter_headers).status_code == 403
            assert client.patch(f"/api/admin/users/{candidate_id}", json={"is_active": False}, headers=admin_headers).status_code == 200
            assert client.get("/api/auth/me", headers=candidate_headers).status_code == 403
            empty_run = client.post(f"/api/matches/evaluate/{job_id}", headers=recruiter_headers)
            assert empty_run.status_code == 200
            assert empty_run.json()["candidates"] == []
            assert client.get(f"/api/matches/jobs/{job_id}", headers=recruiter_headers).json() == empty_run.json()
            assert client.post("/api/auth/login", json={"email": "candidate@example.org", "password": "IsolatedTestOnly123!"}).status_code == 403
            assert client.patch(f"/api/admin/users/{admin_id}", json={"is_active": False}, headers=admin_headers).status_code == 409
            assert client.patch(f"/api/admin/users/{candidate_id}", json={"is_active": True}, headers=admin_headers).status_code == 200
            assert client.get("/api/auth/me", headers=candidate_headers).status_code == 200
            overview = client.get("/api/admin/overview", headers=admin_headers)
            assert overview.status_code == 200
            actions = {event["action"] for event in overview.json()["recent_activity"]}
            assert {"account.suspended", "account.reactivated", "application.submitted", "matches.evaluated"} <= actions
            assert overview.json()["application_status_counts"] == {"hired": 1}
            trend = overview.json()["daily_activity"]
            assert len(trend) == 14 and trend[-1]["signups"] >= 3 and trend[-1]["hires"] == 1
            account_log = client.get("/api/admin/activity", params={"category": "account"}, headers=admin_headers).json()
            assert account_log and all(event["action"].startswith("account.") for event in account_log)
            suspended_filter = client.get("/api/admin/users", params={"role": "candidate", "status": "active"}, headers=admin_headers).json()
            assert [account["role"] for account in suspended_filter] == ["candidate"]
            users_response = client.get("/api/admin/users", params={"search": "candidate@example.org"}, headers=admin_headers)
            assert users_response.status_code == 200
            assert len(users_response.json()) == 1
            assert "password_hash" not in users_response.text
            issued = client.post(f"/api/admin/users/{candidate_id}/password-reset", json={"password": "TestAdminOnly123!"}, headers=admin_headers)
            assert issued.status_code == 200
            reset_token = issued.json()["token"]
            invalid = client.post("/api/auth/reset-password", json={"token": "x" * 43, "new_password": "UpdatedPassword123!"})
            assert invalid.status_code == 400
            reset = client.post("/api/auth/reset-password", json={"token": reset_token, "new_password": "UpdatedPassword123!"})
            assert reset.status_code == 200
            assert client.post("/api/auth/reset-password", json={"token": reset_token, "new_password": "UpdatedPassword123!"}).status_code == 400
            assert client.get("/api/auth/me", headers=candidate_headers).status_code == 401
            assert client.post("/api/auth/login", json={"email": "candidate@example.org", "password": "IsolatedTestOnly123!"}).status_code == 401
            assert client.post("/api/auth/login", json={"email": "candidate@example.org", "password": "UpdatedPassword123!"}).status_code == 200
            second = client.post(f"/api/admin/users/{candidate_id}/password-reset", json={"password": "TestAdminOnly123!"}, headers=admin_headers)
            assert second.status_code == 200
            with Session(engine) as database:
                database.execute(text("UPDATE users SET password_reset_expires_at = CURRENT_TIMESTAMP - interval '1 minute' WHERE user_id = :id"), {"id": candidate_id})
                database.commit()
            assert client.post("/api/auth/reset-password", json={"token": second.json()["token"], "new_password": "UpdatedPassword123!"}).status_code == 400
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous)


def test_admin_mfa_enrolment_recovery_and_reset_against_postgres(migrated_database):
    import pyotp
    from sqlalchemy import select
    from app.utils import mfa

    engine, configuration = migrated_database
    password = "AdminPassword123!"

    def database_dependency():
        with Session(engine) as database:
            yield database

    with Session(engine) as database:
        admin = User(email="admin@jobbridge.example.org", password_hash=hash_password(password), role=UserRole.admin)
        database.add(admin)
        database.commit()
        admin_id = admin.user_id
    previous = app.dependency_overrides.copy()
    app.dependency_overrides[get_db] = database_dependency
    try:
        with TestClient(app) as client:
            credentials = {"email": "admin@jobbridge.example.org", "password": password}
            first = client.post("/api/auth/login", json=credentials).json()
            assert first["status"] == "mfa_setup_required" and first["access_token"] is None
            enrolment = {"Authorization": f"Bearer {first['challenge_token']}"}
            secret = client.post("/api/auth/mfa/setup", json={}, headers=enrolment).json()["secret"]
            enabled = client.post("/api/auth/mfa/enable", json={"code": pyotp.TOTP(secret).now()}, headers=enrolment)
            assert enabled.status_code == 200
            recovery_codes = enabled.json()["recovery_codes"]
            # The enrolment token stops working once the session version moves on.
            assert client.post("/api/auth/mfa/setup", json={}, headers=enrolment).status_code == 401
            session = {"Authorization": f"Bearer {enabled.json()['access_token']}"}
            profile = client.get("/api/auth/me", headers=session).json()
            assert profile["mfa_enabled"] and profile["mfa_required"] and profile["mfa_recovery_codes_remaining"] == 10

            with Session(engine) as database:
                stored = database.get(User, admin_id)
                assert secret not in stored.mfa_secret_encrypted and mfa.decrypt_secret(stored.mfa_secret_encrypted) == secret
                hashes = set(database.scalars(select(MfaRecoveryCode.code_hash).where(MfaRecoveryCode.user_id == admin_id)))
                assert hashes == {mfa.hash_recovery_code(code) for code in recovery_codes}

            challenge = client.post("/api/auth/login", json=credentials).json()
            assert challenge["status"] == "mfa_required"
            assert client.post("/api/auth/mfa/verify", json={"challenge_token": challenge["challenge_token"], "code": recovery_codes[0].upper()}).status_code == 200
            assert client.post("/api/auth/mfa/verify", json={"challenge_token": challenge["challenge_token"], "code": recovery_codes[0]}).status_code == 401
            assert client.get("/api/auth/me", headers=session).json()["mfa_recovery_codes_remaining"] == 9
            assert client.post("/api/auth/mfa/disable", json={"password": password, "code": recovery_codes[1]}, headers=session).status_code == 403

            with Session(engine) as database:
                stored = database.get(User, admin_id)
                mfa.clear_mfa(database, stored)
                stored.auth_version += 1
                database.commit()
                assert database.scalar(select(MfaRecoveryCode).where(MfaRecoveryCode.user_id == admin_id)) is None
            assert client.get("/api/auth/me", headers=session).status_code == 401
            assert client.post("/api/auth/login", json=credentials).json()["status"] == "mfa_setup_required"
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous)

def test_hiring_flow_simulation_undo_and_filled_roles(migrated_database):
    engine, _ = migrated_database

    def database_dependency():
        with Session(engine) as database:
            yield database

    evaluated = datetime(2026, 11, 1, tzinfo=UTC)
    recruiter_id, job_id = uuid4(), uuid4()
    candidates_by_name = {}
    with Session(engine) as database:
        database.add(User(user_id=recruiter_id, email="flow-recruiter@example.org", password_hash=hash_password("IsolatedTestOnly123!"), role=UserRole.recruiter))
        database.flush()
        employer = Employer(user_id=recruiter_id, company_name="Flow Ltd", contact_name="Flow Contact")
        database.add(employer)
        database.flush()
        database.add(JobPosting(job_id=job_id, employer_id=employer.employer_id, title="Data Analyst", description="Analyse data", required_experience_years=1, posted_at=evaluated - timedelta(days=3)))
        database.flush()
        # (name, score, demo account, passed hard rules, has an evaluation)
        for name, score, demo, passed, scored in [("Top", 0.95, True, True, True), ("Second", 0.8, True, True, True), ("Third", 0.6, True, True, True), ("Fourth", 0.4, True, True, True), ("Blocked", 0.0, True, False, True), ("Late", 0.0, True, True, False), ("Real Person", 0.99, False, True, True)]:
            user_id, candidate_id = uuid4(), uuid4()
            database.add(User(user_id=user_id, email=f"{name.split()[0].lower()}@example.org", password_hash="x", role=UserRole.candidate, is_demo=demo))
            database.flush()
            database.add(Candidate(candidate_id=candidate_id, user_id=user_id, full_name=name, years_experience=3, skills=["SQL"], certifications=[]))
            database.flush()
            database.add(JobApplication(candidate_id=candidate_id, job_id=job_id))
            if scored:
                database.add(MatchResult(job_id=job_id, candidate_id=candidate_id, hard_rule_passed=passed, similarity_score=score, growth_score=score, skill_overlap_score=score, model_version="test", final_weighted_score=score, created_at=evaluated))
            candidates_by_name[name] = candidate_id
        database.commit()

    headers = {"Authorization": "Bearer " + create_access_token(recruiter_id, "recruiter")}
    previous = app.dependency_overrides.copy()
    app.dependency_overrides[get_db] = database_dependency
    try:
        with TestClient(app) as client:
            def stages(flow):
                return {item["candidate_name"]: item["status"] for item in flow["applicants"]}

            flow = client.get(f"/api/jobs/{job_id}/hiring", headers=headers).json()
            assert [item["candidate_name"] for item in flow["applicants"]][:2] == ["Real Person", "Top"]
            assert flow["applicants"][-1]["final_score"] is None and flow["simulation"] is None
            by_name = {item["candidate_name"]: item["application_id"] for item in flow["applicants"]}

            # All or nothing: one illegal move in the batch leaves everyone where they were.
            batch = {"application_ids": [by_name["Top"], by_name["Second"]], "status": "reviewing"}
            advanced = client.post(f"/api/jobs/{job_id}/hiring/advance", headers=headers, json=batch)
            assert advanced.status_code == 200
            illegal = client.post(f"/api/jobs/{job_id}/hiring/advance", headers=headers, json={"application_ids": [by_name["Top"], by_name["Third"]], "status": "interviewed"})
            assert illegal.status_code == 409
            assert stages(client.get(f"/api/jobs/{job_id}/hiring", headers=headers).json())["Third"] == "submitted"
            assert client.post(f"/api/jobs/{job_id}/hiring/advance", headers=headers, json={"application_ids": [str(uuid4())], "status": "reviewing"}).status_code == 404
            assert client.post(f"/api/jobs/{job_id}/hiring/complete", headers=headers, json={"close_posting": True}).status_code == 409

            simulated = client.post(f"/api/jobs/{job_id}/hiring/simulate", headers=headers, json={"top_n": 3, "interview_count": 2})
            assert simulated.status_code == 200
            body = simulated.json()
            assert [step["stage"] for step in body["steps"]] == ["selected", "shortlisted", "interviewed", "hired", "closed"]
            assert body["steps"][0]["candidates"] == ["Top", "Second", "Third"] and body["steps"][1]["candidates"] == ["Top", "Second"]
            after = stages(body["flow"])
            # The real applicant outranks everyone but is never hired, released or moved.
            assert after == {"Top": "hired", "Second": "rejected", "Third": "rejected", "Fourth": "rejected", "Blocked": "rejected", "Late": "rejected", "Real Person": "submitted"}
            assert body["real_applicants_left"] == 1 and body["flow"]["job_status"] == "open"
            assert body["flow"]["simulation"]["hired_name"] == "Top"
            assert client.post(f"/api/jobs/{job_id}/hiring/simulate", headers=headers, json={}).status_code == 409

            filled = client.get("/api/jobs/mine/filled", headers=headers).json()
            assert len(filled) == 1 and filled[0]["applicants_total"] == 7
            assert filled[0]["hires"][0]["candidate_name"] == "Top" and filled[0]["hires"][0]["simulated"] is True and filled[0]["hires"][0]["final_score"] == 0.95

            undone = client.post(f"/api/jobs/{job_id}/hiring/simulate/undo", headers=headers)
            assert undone.status_code == 200
            assert stages(undone.json()) == {"Top": "reviewing", "Second": "reviewing", "Third": "submitted", "Fourth": "submitted", "Blocked": "submitted", "Late": "submitted", "Real Person": "submitted"}
            assert undone.json()["simulation"] is None
            assert client.get("/api/jobs/mine/filled", headers=headers).json() == []
            assert client.post(f"/api/jobs/{job_id}/hiring/simulate/undo", headers=headers).status_code == 404

            # The manual path through to a hire, then finishing the role, and it counts as a real hire.
            for status in ("shortlisted", "interviewed", "hired"):
                assert client.post(f"/api/jobs/{job_id}/hiring/advance", headers=headers, json={"application_ids": [by_name["Top"]], "status": status}).status_code == 200
            assert client.post(f"/api/jobs/{job_id}/hiring/simulate", headers=headers, json={}).status_code == 409
            finished = client.post(f"/api/jobs/{job_id}/hiring/complete", headers=headers, json={"close_posting": True}).json()
            assert finished["job_status"] == "closed"
            assert set(stages(finished).values()) == {"hired", "rejected"}
            assert client.get("/api/jobs/mine/filled", headers=headers).json()[0]["hires"][0]["simulated"] is False
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous)


def test_candidate_and_recruiter_record_the_end_of_a_hire(migrated_database):
    engine, _ = migrated_database

    def database_dependency():
        with Session(engine) as database:
            yield database

    recruiter_id, candidate_user_id, other_user_id, job_id = uuid4(), uuid4(), uuid4(), uuid4()
    with Session(engine) as database:
        database.add_all([
            User(user_id=recruiter_id, email="end-recruiter@example.org", password_hash="x", role=UserRole.recruiter),
            User(user_id=candidate_user_id, email="end-candidate@example.org", password_hash="x", role=UserRole.candidate),
            User(user_id=other_user_id, email="end-other@example.org", password_hash="x", role=UserRole.candidate),
        ])
        database.flush()
        employer = Employer(user_id=recruiter_id, company_name="Ending Ltd")
        candidate = Candidate(user_id=candidate_user_id, full_name="Leaver", years_experience=3)
        database.add_all([employer, candidate, Candidate(user_id=other_user_id, full_name="Someone Else", years_experience=1)])
        database.flush()
        database.add(JobPosting(job_id=job_id, employer_id=employer.employer_id, title="Platform Engineer", description="Run the platform", required_experience_years=1, posted_at=datetime.now(UTC) - timedelta(days=20)))
        database.flush()
        hire = JobApplication(candidate_id=candidate.candidate_id, job_id=job_id, status="hired")
        database.add(hire)
        database.commit()
        application_id, hired_at = hire.application_id, hire.updated_at

    candidate_headers = {"Authorization": "Bearer " + create_access_token(candidate_user_id, "candidate")}
    other_headers = {"Authorization": "Bearer " + create_access_token(other_user_id, "candidate")}
    recruiter_headers = {"Authorization": "Bearer " + create_access_token(recruiter_id, "recruiter")}
    mine = f"/api/candidates/me/applications/{application_id}/employment-end"
    theirs = f"/api/jobs/{job_id}/applications/{application_id}/employment-end"
    today = date.today().isoformat()
    previous = app.dependency_overrides.copy()
    app.dependency_overrides[get_db] = database_dependency
    try:
        with TestClient(app) as client:
            def employment():
                return client.get("/api/candidates/me/employment", headers=candidate_headers).json()

            def my_application():
                return client.get("/api/candidates/me/applications", headers=candidate_headers).json()[0]

            assert [item["job_title"] for item in employment()] == ["Platform Engineer"]
            assert my_application()["employment_end"] is None
            assert client.post(mine, headers=other_headers, json={"reason": "resigned", "last_day": today}).status_code == 404

            # The candidate resigns: the badge goes, the application and the recruiter's views say so.
            resigned = client.post(mine, headers=candidate_headers, json={"reason": "resigned", "last_day": today})
            assert resigned.status_code == 200 and resigned.json()["recorded_by"] == "candidate"
            assert employment() == []
            assert my_application()["status"] == "hired" and my_application()["employment_end"]["reason"] == "resigned"
            filled = client.get("/api/jobs/mine/filled", headers=recruiter_headers).json()
            assert filled[0]["hires"][0]["employment_end"]["reason"] == "resigned"
            flow = client.get(f"/api/jobs/{job_id}/hiring", headers=recruiter_headers).json()
            assert flow["applicants"][0]["employment_end"]["recorded_by"] == "candidate"
            applicants = client.get(f"/api/jobs/{job_id}/applications", headers=recruiter_headers).json()
            assert applicants[0]["employment_end"]["last_day"] == today
            # Nobody holds the role now, so it cannot be completed as filled.
            assert client.post(f"/api/jobs/{job_id}/hiring/complete", headers=recruiter_headers, json={"close_posting": True}).status_code == 409

            # Only the side that recorded it can take it back, and it cannot be recorded twice.
            assert client.delete(theirs, headers=recruiter_headers).status_code == 409
            assert client.post(theirs, headers=recruiter_headers, json={"reason": "dismissed", "last_day": today}).status_code == 409
            assert client.delete(mine, headers=candidate_headers).json() == {"removed": True}
            assert len(employment()) == 1

            # The employer lets them go: the candidate sees it but cannot erase it.
            dismissed = client.post(theirs, headers=recruiter_headers, json={"reason": "dismissed", "last_day": today})
            assert dismissed.status_code == 200 and dismissed.json()["recorded_by"] == "recruiter"
            assert my_application()["employment_end"]["reason"] == "dismissed"
            assert client.delete(mine, headers=candidate_headers).status_code == 409
            assert employment() == []
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous)

    with Session(engine) as database:
        # Hire history is untouched: still a hire, on the same date.
        assert database.get(JobApplication, application_id).updated_at == hired_at
        actions = database.scalars(text("SELECT action FROM audit_events WHERE resource_id = :id ORDER BY created_at"), {"id": application_id}).all()
        assert actions == ["employment.ended", "employment.end_undone", "employment.ended"]
        with pytest.raises(IntegrityError):
            database.execute(text("UPDATE employment_endings SET reason = 'retired' WHERE application_id = :id"), {"id": application_id})
        database.rollback()
        database.execute(text("DELETE FROM job_postings WHERE job_id = :id"), {"id": job_id})
        assert database.scalar(text("SELECT count(*) FROM employment_endings")) == 0
