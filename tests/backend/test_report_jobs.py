"""Report queue lifecycle and snapshot tests."""

import uuid

from app.db.base import Base
from app.db.models import ReportJob, User
from app.services.report_jobs import (
    enqueue_report_job,
    get_report_job,
    process_next_report_job,
)
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker


def test_report_queue_completes_and_rolls_back() -> None:
    from app.api.v1.report_jobs import read_report_job
    from app.schemas.planning import PlanningProposalResponse

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    try:
        with factory.begin() as db:
            user = User(
                email="report@example.com", display_name="Owner", password_hash="unused"
            )
            db.add(user)
            db.flush()
            user_id = user.id
            snapshot = PlanningProposalResponse.model_validate(
                {
                    "id": str(uuid.uuid4()),
                    "user_id": str(user.id),
                    "horizon": "daily",
                    "start_date": "2026-12-29",
                    "end_date": "2026-12-29",
                    "status": "APPROVED",
                    "plan_version": 1,
                    "source_state_hash": "a" * 64,
                    "scoring_model_version": "test",
                    "expires_at": "2026-12-30T00:00:00Z",
                    "created_at": "2026-12-29T00:00:00Z",
                    "updated_at": "2026-12-29T00:00:00Z",
                }
            )
            job = enqueue_report_job(
                db,
                user_id=user.id,
                kind="planning",
                source_id=snapshot.id,
                snapshot=snapshot.model_dump(mode="json"),
            )
            job_id = job.id

        with factory() as db:
            assert process_next_report_job(db)
            db.rollback()
        with factory.begin() as db:
            assert get_report_job(db, user_id=user_id, job_id=job_id).status == "QUEUED"
            assert process_next_report_job(db)
        with factory() as db:
            job = get_report_job(db, user_id=user_id, job_id=job_id)
            assert job is not None and job.status == "COMPLETED"
            assert job.markdown and "# Planning report" in job.markdown
            assert not process_next_report_job(db)
            assert get_report_job(db, user_id=uuid.uuid4(), job_id=job_id) is None
            user = db.get(User, user_id)
            assert user is not None
            assert read_report_job(job_id, user, db).status == "COMPLETED"
    finally:
        engine.dispose()


def test_invalid_snapshot_marks_job_failed() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as db:
            user = User(
                email="invalid@example.com",
                display_name="Owner",
                password_hash="unused",
            )
            db.add(user)
            db.flush()
            job = enqueue_report_job(
                db,
                user_id=user.id,
                kind="execution",
                source_id=uuid.uuid4(),
                snapshot={},
            )
            assert process_next_report_job(db)
            assert job.status == "FAILED"
            assert job.markdown is None
            assert job.completed_at is not None
            assert isinstance(job, ReportJob)
    finally:
        engine.dispose()
