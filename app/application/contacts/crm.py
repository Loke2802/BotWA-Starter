from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from app.application.audit.writer import append_user_audit
from app.application.contacts.follow_up import (
    FollowUpError,
    detach,
    follow_up_state,
    latest_whatsapp_conversation,
    load_attempts,
    schedule,
)
from app.application.contacts.identity import ContactIdentityHasher
from app.application.contacts.lead_stage import ORDER, LeadInsight, load_insights
from app.application.contacts.registration import preserve_registration
from app.domain.contacts.crm_contracts import (
    ActivityDay,
    CrmActivity,
    CrmAssignee,
    CrmSummary,
    CustomerCreate,
    CustomerDetail,
    CustomerItem,
    CustomerList,
    CustomerUpdate,
    LeadNeed,
)
from app.domain.user.contracts import User
from app.infrastructure.models.contact import ContactModel
from app.infrastructure.models.conversation import ConversationModel
from app.infrastructure.models.customer_profile import CustomerProfileModel
from app.infrastructure.models.human_handoff import HandoffSessionModel
from app.infrastructure.models.message import MessageModel
from app.infrastructure.models.user import UserModel
from app.infrastructure.models.whatsapp_channel_configuration import (
    WhatsAppChannelConfigurationModel,
)
from app.infrastructure.models.whatsapp_message_transport import (
    OutboundMessageAttemptModel,
)
from app.infrastructure.repositories.audit_repository import SqlAlchemyAuditRepository
from app.security.authorization import has_permission, require_scoped_permission
from app.security.secret_cipher import SecretCipher
from sqlalchemy import ColumnElement, Select, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session


class CrmNotFound(ValueError):
    pass


class CrmConflict(ValueError):
    pass


class CrmService:
    def __init__(
        self, session: Session, cipher: SecretCipher, hasher: ContactIdentityHasher
    ) -> None:
        self.session = session
        self.cipher = cipher
        self.hasher = hasher

    def _query(self, org: UUID) -> Select[tuple[ContactModel, CustomerProfileModel]]:
        return (
            select(ContactModel, CustomerProfileModel)
            .outerjoin(
                CustomerProfileModel,
                (CustomerProfileModel.contact_id == ContactModel.id)
                & (
                    CustomerProfileModel.organization_id == ContactModel.organization_id
                ),
            )
            .where(ContactModel.organization_id == org)
        )

    def _item(
        self,
        contact: ContactModel,
        profile: CustomerProfileModel | None,
        insight: LeadInsight | None = None,
        attempt: OutboundMessageAttemptModel | None = None,
    ) -> CustomerItem:
        status, reason = follow_up_state(
            attempt if profile and profile.follow_up_mode == "whatsapp" else None
        )
        return CustomerItem(
            id=contact.id,
            display_name=(
                self.cipher.decrypt(contact.display_name_ciphertext)
                if contact.display_name_ciphertext
                else None
            ),
            channel_type=contact.channel_type,
            status=contact.status,
            classification=profile.classification if profile else "lead",
            service_interest=profile.service_interest if profile else "undecided",
            assigned_user_id=profile.assigned_user_id if profile else None,
            next_follow_up_at=profile.next_follow_up_at if profile else None,
            version=profile.version if profile else 0,
            created_at=contact.created_at,
            updated_at=contact.updated_at,
            lead_stage=insight.stage if insight else None,
            lead_reason=insight.reason if insight else None,
            lead_handed_off=insight.handed_off if insight else False,
            follow_up_mode=profile.follow_up_mode if profile else "reminder",
            follow_up_status=status,
            follow_up_reason=reason,
            do_not_contact=profile.do_not_contact if profile else False,
            **self._suggestion(profile, insight),
        )

    def _attempts(
        self, org: UUID, profiles: list[CustomerProfileModel | None]
    ) -> dict[UUID, OutboundMessageAttemptModel]:
        return load_attempts(
            self.session,
            org,
            [
                p.follow_up_outbound_id
                for p in profiles
                if p and p.follow_up_outbound_id
            ],
        )

    @staticmethod
    def _failed(
        query: Select[tuple[ContactModel, CustomerProfileModel]],
    ) -> Select[tuple[ContactModel, CustomerProfileModel]]:
        """WhatsApp follow-ups whose current send did not go out."""
        current = CustomerProfileModel.follow_up_outbound_id
        return query.join(
            OutboundMessageAttemptModel, OutboundMessageAttemptModel.id == current
        ).where(
            CustomerProfileModel.follow_up_mode == "whatsapp",
            OutboundMessageAttemptModel.status == "failed",
        )

    @staticmethod
    def _reminder_due() -> ColumnElement[bool]:
        """Due reminders only: WhatsApp follow-ups are sent, not waited on."""
        return (CustomerProfileModel.next_follow_up_at <= datetime.now(UTC)) & (
            func.coalesce(CustomerProfileModel.follow_up_mode, "reminder") == "reminder"
        )

    @staticmethod
    def _suggestion(
        profile: CustomerProfileModel | None, insight: LeadInsight | None
    ) -> dict[str, str | None]:
        """Only suggest a step forward from the team's current classification."""
        manual = profile.classification if profile else "lead"
        ahead = {"lead": ("proposal", "customer"), "proposal": ("customer",)}
        if insight and insight.suggestion in ahead.get(manual, ()):
            return {
                "lead_suggestion": insight.suggestion,
                "lead_suggestion_reason": insight.suggestion_reason,
            }
        return {}

    @staticmethod
    def _stage(
        profile: CustomerProfileModel | None, insight: LeadInsight | None
    ) -> str:
        """Manual classification wins; plain leads take Luri's stage."""
        manual = profile.classification if profile else "lead"
        if manual != "lead":
            return manual
        return insight.stage if insight else "curious"

    def list_customers(
        self,
        org: UUID,
        actor: User,
        *,
        classification: str | None,
        status: str,
        stage: str | None = None,
        suggested: bool = False,
        due: bool,
        failed: bool = False,
        identifier: str | None,
        page: int,
        page_size: int,
    ) -> CustomerList:
        require_scoped_permission(actor, "contacts.read", org)
        query = self._query(org).where(ContactModel.status == status)
        if classification:
            query = query.where(
                func.coalesce(CustomerProfileModel.classification, "lead")
                == classification
            )
        if due:
            query = query.where(self._reminder_due())
        if failed:
            query = self._failed(query)
        if identifier:
            require_scoped_permission(actor, "contacts.read_sensitive", org)
            identity = self.hasher.identify(org, "whatsapp", identifier)
            query = query.where(
                ContactModel.channel_type == "whatsapp",
                ContactModel.external_identifier_hash
                == identity.external_identifier_hash,
            )
        insights = load_insights(self.session, self.cipher, org)
        ordered = query.order_by(ContactModel.created_at.desc(), ContactModel.id)
        if stage or suggested:
            # Stage and suggestion are computed on read, so filter them here.
            matches = [
                (c, p)
                for c, p in self.session.execute(ordered).all()
                if (not stage or self._stage(p, insights.get(c.id)) == stage)
                and (not suggested or self._suggestion(p, insights.get(c.id)))
            ]
            total = len(matches)
            rows = matches[(page - 1) * page_size : page * page_size]
        else:
            total = (
                self.session.scalar(select(func.count()).select_from(query.subquery()))
                or 0
            )
            rows = [
                (c, p)
                for c, p in self.session.execute(
                    ordered.offset((page - 1) * page_size).limit(page_size)
                ).all()
            ]
        attempts = self._attempts(org, [p for _, p in rows])
        return CustomerList(
            items=[
                self._item(
                    c,
                    p,
                    insights.get(c.id),
                    (
                        attempts.get(p.follow_up_outbound_id)
                        if p and p.follow_up_outbound_id
                        else None
                    ),
                )
                for c, p in rows
            ],
            total=total,
            page=page,
            page_size=page_size,
            has_next=page * page_size < total,
        )

    def summary(self, org: UUID, actor: User) -> CrmSummary:
        require_scoped_permission(actor, "contacts.read", org)
        query = self._query(org).where(ContactModel.status == "active")
        counts = {}
        for classification in ("lead", "proposal", "customer", "inactive"):
            filtered = query.where(
                func.coalesce(CustomerProfileModel.classification, "lead")
                == classification
            )
            counts[classification] = (
                self.session.scalar(
                    select(func.count()).select_from(filtered.subquery())
                )
                or 0
            )
        due = (
            self.session.scalar(
                select(func.count()).select_from(
                    query.where(self._reminder_due()).subquery()
                )
            )
            or 0
        )
        failed = (
            self.session.scalar(
                select(func.count()).select_from(self._failed(query).subquery())
            )
            or 0
        )
        insights = load_insights(self.session, self.cipher, org)
        stages = dict.fromkeys(ORDER, 0)
        suggestions = 0
        for c, p in self.session.execute(query).all():
            current = self._stage(p, insights.get(c.id))
            if current in stages:
                stages[current] += 1
            if self._suggestion(p, insights.get(c.id)):
                suggestions += 1
        return CrmSummary(
            leads=counts["lead"],
            proposals=counts["proposal"],
            stages=stages,
            customers=counts["customer"],
            inactive=counts["inactive"],
            follow_ups_due=due,
            follow_ups_failed=failed,
            suggestions=suggestions,
            can_edit=has_permission(actor, "contacts.update"),
            can_create=has_permission(actor, "contacts.update")
            and has_permission(actor, "contacts.read_sensitive"),
            can_archive=has_permission(actor, "contacts.archive"),
        )

    def activity(self, org: UUID, actor: User, tz: ZoneInfo) -> CrmActivity:
        require_scoped_permission(actor, "conversation.read", org)
        today = datetime.now(tz).date()
        start = datetime.combine(today - timedelta(days=6), datetime.min.time(), tz)
        before = start - timedelta(days=7)
        started = self.session.scalars(
            select(ConversationModel.started_at).where(
                ConversationModel.organization_id == org,
                ConversationModel.started_at >= before,
            )
        ).all()
        days = dict.fromkeys((today - timedelta(days=6 - i) for i in range(7)), 0)
        previous = 0
        for moment in started:
            if moment.tzinfo is None:  # SQLite returns naive datetimes, stored in UTC
                moment = moment.replace(tzinfo=UTC)
            local = moment.astimezone(tz)
            if local < start:
                previous += 1
            elif local.date() in days:
                days[local.date()] += 1
        # Luri-only: Luri replied, nobody from the team wrote, never handed off.
        said = select(MessageModel.id).where(
            MessageModel.conversation_id == ConversationModel.id
        )
        handed = select(HandoffSessionModel.id).where(
            HandoffSessionModel.conversation_id == ConversationModel.id,
            HandoffSessionModel.status != "bot_active",
        )
        luri_only = (
            self.session.scalar(
                select(func.count()).where(
                    ConversationModel.organization_id == org,
                    ConversationModel.started_at >= start,
                    said.where(MessageModel.role == "assistant").exists(),
                    ~said.where(MessageModel.role == "human").exists(),
                    ~handed.exists(),
                )
            )
            or 0
        )
        # Waiting: handed off, and the customer wrote last within 24 h. Old handoffs
        # stay open forever when the team replies from the phone, so status alone lies.
        last_direction = (
            select(MessageModel.direction)
            .where(MessageModel.conversation_id == ConversationModel.id)
            .order_by(MessageModel.occurred_at.desc())
            .limit(1)
            .scalar_subquery()
        )
        open_handoff = select(HandoffSessionModel.id).where(
            HandoffSessionModel.conversation_id == ConversationModel.id,
            HandoffSessionModel.status.in_(("waiting_human", "human_active")),
        )
        waiting = (
            self.session.scalar(
                select(func.count()).where(
                    ConversationModel.organization_id == org,
                    ConversationModel.last_message_at
                    >= datetime.now(UTC) - timedelta(hours=24),
                    open_handoff.exists(),
                    last_direction == "inbound",
                )
            )
            or 0
        )
        return CrmActivity(
            days=[ActivityDay(day=d, conversations=n) for d, n in days.items()],
            conversations=sum(days.values()),
            previous=previous,
            luri_only=luri_only,
            waiting=waiting,
        )

    def assignees(self, org: UUID, actor: User) -> list[CrmAssignee]:
        require_scoped_permission(actor, "contacts.read", org)
        users = self.session.scalars(
            select(UserModel)
            .where(UserModel.organization_id == org, UserModel.status == "active")
            .order_by(UserModel.first_name, UserModel.id)
        ).all()
        return [
            CrmAssignee(
                id=u.id,
                name=" ".join(filter(None, [u.first_name, u.last_name]))
                or "Miembro del equipo",
            )
            for u in users
        ]

    def detail(self, org: UUID, contact_id: UUID, actor: User) -> CustomerDetail:
        require_scoped_permission(actor, "contacts.read", org)
        row = self.session.execute(
            self._query(org).where(ContactModel.id == contact_id)
        ).first()
        if row is None:
            raise CrmNotFound()
        c, p = row
        sensitive = has_permission(actor, "contacts.read_sensitive")
        insight = load_insights(self.session, self.cipher, org).get(c.id)
        attempt = (
            self._attempts(org, [p]).get(p.follow_up_outbound_id)
            if p and p.follow_up_outbound_id
            else None
        )
        line = latest_whatsapp_conversation(self.session, org, c.id)
        channel = (
            self.session.get(
                WhatsAppChannelConfigurationModel, line.channel_configuration_id
            )
            if line and line.channel_configuration_id
            else None
        )
        return CustomerDetail(
            **self._item(c, p, insight, attempt).model_dump(),
            follow_up_message=(
                self.cipher.decrypt(p.follow_up_message_ciphertext)
                if sensitive and p and p.follow_up_message_ciphertext
                else None
            ),
            follow_up_line_ready=line is not None,
            follow_up_template_ready=bool(
                channel
                and channel.organization_id == org
                and channel.follow_up_template_name
                and channel.follow_up_template_language
            ),
            # What the customer said is conversation content: sensitive data only.
            lead_needs=(
                [LeadNeed(label=k, value=v) for k, v in insight.needs]
                if sensitive and insight
                else []
            ),
            lead_missing=insight.missing if insight else [],
            external_identifier=(
                self.cipher.decrypt(c.external_identifier_ciphertext)
                if sensitive
                else None
            ),
            notes=(
                self.cipher.decrypt(c.notes_ciphertext)
                if sensitive and c.notes_ciphertext
                else None
            ),
            can_edit=has_permission(actor, "contacts.update"),
            can_read_sensitive=sensitive,
            conversation_id=(
                self.session.scalar(
                    select(ConversationModel.id)
                    .where(
                        ConversationModel.organization_id == org,
                        ConversationModel.contact_id == c.id,
                    )
                    .order_by(ConversationModel.last_message_at.desc().nulls_last())
                    .limit(1)
                )
                if has_permission(actor, "conversation.read")
                else None
            ),
        )

    def _validate_assignee(self, org: UUID, user_id: UUID | None) -> None:
        if (
            user_id is not None
            and self.session.scalar(
                select(UserModel.id).where(
                    UserModel.id == user_id,
                    UserModel.organization_id == org,
                    UserModel.status == "active",
                )
            )
            is None
        ):
            raise ValueError(
                "El responsable debe pertenecer al equipo activo de esta empresa."
            )

    def create(self, org: UUID, actor: User, data: CustomerCreate) -> CustomerDetail:
        require_scoped_permission(actor, "contacts.update", org)
        require_scoped_permission(actor, "contacts.read_sensitive", org)
        self._validate_assignee(org, data.assigned_user_id)
        if data.follow_up_mode == "whatsapp":
            raise FollowUpError(
                "Luri solo puede enviar seguimientos a contactos que ya le escribieron "
                "por WhatsApp. Usa «Solo recordarme» para este contacto."
            )
        identity = self.hasher.identify(org, "whatsapp", data.whatsapp)
        existing = self.session.scalar(
            select(ContactModel.id).where(
                ContactModel.organization_id == org,
                ContactModel.channel_type == "whatsapp",
                ContactModel.external_identifier_hash
                == identity.external_identifier_hash,
            )
        )
        if existing:
            raise CrmConflict(
                "Este WhatsApp ya está registrado. Búscalo también en Archivados."
            )
        contact = ContactModel(
            id=uuid4(),
            organization_id=org,
            channel_type="whatsapp",
            external_identifier_hash=identity.external_identifier_hash,
            external_identifier_ciphertext=self.cipher.encrypt(
                identity.normalized_identifier
            ),
            display_name_ciphertext=self.cipher.encrypt(data.display_name),
            notes_ciphertext=self.cipher.encrypt(data.notes) if data.notes else None,
            created_by_user_id=actor.id,
            updated_by_user_id=actor.id,
        )
        self.session.add(contact)
        try:
            self.session.flush()
            self.session.add(
                CustomerProfileModel(
                    contact_id=contact.id,
                    organization_id=org,
                    classification=data.classification,
                    service_interest=data.service_interest,
                    assigned_user_id=data.assigned_user_id,
                    next_follow_up_at=data.next_follow_up_at,
                    follow_up_message_ciphertext=(
                        self.cipher.encrypt(data.follow_up_message)
                        if data.follow_up_message
                        else None
                    ),
                    do_not_contact=bool(data.do_not_contact),
                )
            )
            self._audit(org, actor, contact.id)
            self.session.commit()
        except IntegrityError as exc:
            self.session.rollback()
            raise CrmConflict(
                "No se guardó el contacto. Puede haberse registrado al mismo tiempo; "
                "actualiza la lista."
            ) from exc
        return self.detail(org, contact.id, actor)

    def update(
        self, org: UUID, contact_id: UUID, actor: User, data: CustomerUpdate
    ) -> CustomerDetail:
        require_scoped_permission(actor, "contacts.update", org)
        if (
            data.notes is not None
            or data.follow_up_message is not None
            or data.follow_up_mode == "whatsapp"
        ):
            # Writing to a customer's phone is sensitive, like reading it.
            require_scoped_permission(actor, "contacts.read_sensitive", org)
        self._validate_assignee(org, data.assigned_user_id)
        # Serialize creation/update of the optional profile on the existing contact.
        contact = self.session.scalar(
            select(ContactModel)
            .where(ContactModel.id == contact_id, ContactModel.organization_id == org)
            .with_for_update()
        )
        if contact is None:
            raise CrmNotFound()
        profile = self.session.scalar(
            select(CustomerProfileModel).where(
                CustomerProfileModel.contact_id == contact_id,
                CustomerProfileModel.organization_id == org,
            )
        )
        if (profile.version if profile else 0) != data.version:
            raise CrmConflict(
                "Otra persona actualizó esta ficha. "
                "Cierra y vuelve a abrirla antes de guardar."
            )
        if profile is None:
            profile = CustomerProfileModel(
                contact_id=contact_id,
                organization_id=org,
                version=0,
                follow_up_mode="reminder",
                do_not_contact=False,
            )
            self.session.add(profile)
        before = self._follow_up_snapshot(profile)
        profile.classification = data.classification
        profile.service_interest = data.service_interest
        profile.assigned_user_id = data.assigned_user_id
        profile.next_follow_up_at = data.next_follow_up_at
        profile.version += 1
        profile.updated_at = datetime.now(UTC)
        try:
            self._apply_follow_up(contact, profile, data, before)
        except ValueError:
            self.session.rollback()
            raise
        contact.display_name_ciphertext = self.cipher.encrypt(data.display_name)
        if data.notes is not None:
            preserve_registration(contact, self.cipher)
            contact.notes_ciphertext = (
                self.cipher.encrypt(data.notes) if data.notes else None
            )
        contact.updated_at = datetime.now(UTC)
        contact.updated_by_user_id = actor.id
        self._audit(org, actor, contact_id)
        try:
            self.session.commit()
        except IntegrityError as exc:
            self.session.rollback()
            raise CrmConflict(
                "No se pudo guardar la ficha. Actualiza e inténtalo nuevamente."
            ) from exc
        return self.detail(org, contact_id, actor)

    def _follow_up_snapshot(
        self, profile: CustomerProfileModel
    ) -> tuple[str, datetime | None, str | None, bool]:
        when = profile.next_follow_up_at
        if when is not None and when.tzinfo is None:  # SQLite drops the offset
            when = when.replace(tzinfo=UTC)
        return (
            profile.follow_up_mode or "reminder",
            when,
            (
                self.cipher.decrypt(profile.follow_up_message_ciphertext)
                if profile.follow_up_message_ciphertext
                else None
            ),
            bool(profile.do_not_contact),
        )

    def _apply_follow_up(
        self,
        contact: ContactModel,
        profile: CustomerProfileModel,
        data: CustomerUpdate,
        before: tuple[str, datetime | None, str | None, bool],
    ) -> None:
        """Replace the scheduled send only when what or when to send changed."""
        if data.follow_up_mode is not None:
            profile.follow_up_mode = data.follow_up_mode
        if data.follow_up_message is not None:
            profile.follow_up_message_ciphertext = (
                self.cipher.encrypt(data.follow_up_message)
                if data.follow_up_message
                else None
            )
        if data.do_not_contact is not None:
            profile.do_not_contact = data.do_not_contact
        after = self._follow_up_snapshot(profile)
        if after == before:
            return
        now = datetime.now(UTC)
        detach(self.session, profile, "CRM_FOLLOW_UP_REPLACED", now)
        mode, when, text, blocked = after
        if mode != "whatsapp" or when is None:
            return
        if blocked:
            if before[3]:
                # The customer asked to stop; only lifting the flag re-enables sends.
                raise FollowUpError(
                    "Este contacto pidió no recibir mensajes. Quita la marca "
                    "«No contactar» solo si volvió a autorizarlo."
                )
            return
        if not text:
            raise FollowUpError("Escribe el mensaje que Luri enviará al contacto.")
        if when <= now:
            raise FollowUpError(
                "Elige una fecha y hora futuras para que Luri envíe el seguimiento."
            )
        schedule(self.session, self.cipher, contact, profile, text, now)

    def _audit(self, org: UUID, actor: User, contact_id: UUID) -> None:
        append_user_audit(
            SqlAlchemyAuditRepository(self.session),
            organization_id=org,
            actor=actor,
            action="contact.updated",
            resource_type="contact",
            resource_id=contact_id,
        )
