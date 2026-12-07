from collections.abc import Generator

from app.api.business_calendar_dependencies import get_business_calendar_metrics
from app.api.integration_management_dependencies import (
    build_integration_management_service,
)
from app.application.appointments.service import AppointmentService
from app.application.business_calendar.service import BusinessCalendarService
from app.application.plans.service import PlanEnforcementService
from app.infrastructure.database import get_session
from app.infrastructure.repositories.appointment_repository import (
    AppointmentRepository,
)
from app.infrastructure.repositories.audit_repository import SqlAlchemyAuditRepository
from app.infrastructure.repositories.business_calendar_repository import (
    BusinessCalendarRepository,
)
from app.infrastructure.repositories.plan_repository import SqlAlchemyPlanRepository
from app.infrastructure.settings import get_settings


def get_appointment_service() -> Generator[AppointmentService]:
    settings = get_settings()
    session_generator = get_session()
    session = next(session_generator)
    try:
        audit = SqlAlchemyAuditRepository(session)
        yield AppointmentService(
            AppointmentRepository(session),
            session,
            build_integration_management_service(session, settings),
            BusinessCalendarService(
                BusinessCalendarRepository(session),
                session,
                metrics=get_business_calendar_metrics(),
                audit_writer=audit,
                plan_enforcement=PlanEnforcementService(
                    SqlAlchemyPlanRepository(session)
                ),
            ),
            audit,
        )
    finally:
        session_generator.close()
