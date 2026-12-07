"""PRD-025 booking against the real Alembic schema (FKs, partial unique index)."""

import os
from collections.abc import Generator

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from tests import test_prd025_appointments as scenarios

DATABASE_URL = os.getenv("BOTWA_PRD013_POSTGRES_URL")

pytestmark = pytest.mark.skipif(
    not DATABASE_URL,
    reason="BOTWA_PRD013_POSTGRES_URL is required for explicit PostgreSQL smoke",
)


@pytest.fixture
def world() -> Generator[scenarios.World]:
    assert DATABASE_URL is not None
    engine = create_engine(DATABASE_URL)
    db = sessionmaker(bind=engine)()
    try:
        yield scenarios.World(db)
    finally:
        db.close()
        engine.dispose()


def test_postgresql_book_creates_event_appointment_and_reminders(
    world: scenarios.World,
) -> None:
    scenarios.test_book_creates_event_appointment_and_reminders(world)


def test_postgresql_book_never_double_books(world: scenarios.World) -> None:
    scenarios.test_book_never_double_books(world)


def test_postgresql_cancel_deletes_event_and_reminders_and_frees_the_slot(
    world: scenarios.World,
) -> None:
    scenarios.test_cancel_deletes_event_and_reminders_and_frees_the_slot(world)


def test_postgresql_book_is_idempotent_and_rejects_reused_keys(
    world: scenarios.World,
) -> None:
    scenarios.test_book_is_idempotent_and_rejects_reused_keys(world)


def test_postgresql_missing_write_grant_asks_to_reconnect(
    world: scenarios.World,
) -> None:
    scenarios.test_missing_write_grant_asks_to_reconnect(world)


def test_postgresql_inactive_services_and_stale_versions_are_rejected(
    world: scenarios.World,
) -> None:
    scenarios.test_inactive_services_and_stale_versions_are_rejected(world)


def test_postgresql_integration_update_keeps_write_contract_consistent(
    world: scenarios.World,
) -> None:
    scenarios.test_integration_update_keeps_write_contract_consistent(world)


def test_postgresql_slots_respect_hours_notice_buffer_and_google_busy_time(
    world: scenarios.World,
) -> None:
    scenarios.test_slots_respect_hours_notice_buffer_and_google_busy_time(world)
