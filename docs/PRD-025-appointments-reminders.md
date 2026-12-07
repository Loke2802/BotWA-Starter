# PRD-025 — Agenda de citas con recordatorios (Luri + Google Calendar)

**Estado:** APROBADO 2026-12-07 (agenda automática). Fase A en curso.
**Fecha:** 2026-12-05
**Alembic:** `20261207_0030` (Fase A)

---

## 1. Contexto y objetivo

Hoy Luri responde por WhatsApp, califica leads y deriva a humanos, pero **no puede agendar**. El repo ya tiene piezas útiles:

- **PRD-013 (Integraciones):** conexión OAuth con Google Calendar por bot, con refresh token cifrado. Solo tiene permisos de **lectura** (`calendar.calendarlist.readonly` y `calendar.events.freebusy`). PRD-013 excluye de forma explícita "calendar writes" y "booking".
- **PRD-015 (Horarios y feriados):** `BusinessHoursResolver` ya sabe si el negocio está abierto en un momento dado.
- **Recordatorios de leads web** (`website_reminders.py`): ya existe un patrón de mensajes programados que el worker despacha, con control de la ventana de 24 h de WhatsApp.
- **`meta_client.send_template_message`:** ya se pueden enviar plantillas de WhatsApp.

**Objetivo de negocio:** que un cliente de Kalivur (clínica, estudio, taller, consultorio, etc.) pueda dejar que Luri reserve citas por WhatsApp en su Google Calendar real, y que Luri recuerde la cita al cliente final para bajar las inasistencias. Esto convierte a Luri de "bot que responde" en "bot que genera trabajo agendado", que es el valor que se le vende al dueño del negocio.

**Métricas de éxito (piloto):**
- % de conversaciones con intención de cita que terminan en una cita creada.
- Tasa de inasistencia antes y después de activar recordatorios.
- Cero citas duplicadas o encimadas en el calendario (sin doble reserva).

## 2. Alcance v1

1. **Servicios agendables por bot:** el dueño define en el portal una lista corta de servicios (nombre, duración en minutos, margen entre citas, anticipación mínima y máxima). Ejemplo: "Consulta inicial, 30 min, mínimo 2 h de anticipación, hasta 21 días".
2. **Buscar horarios libres:** el backend calcula huecos = horario del negocio (PRD-015) ∩ libre en Google (freebusy, ya existe) − margen. El modelo de IA **nunca** inventa horarios: solo puede ofrecer los que le entrega el backend.
3. **Proponer y confirmar:** Luri ofrece 2 a 3 opciones (botones o lista de WhatsApp). El cliente elige y Luri pide confirmación explícita ("¿Confirmo tu cita el martes 9 a las 10:00?").
4. **Crear la cita:** al confirmar, el backend vuelve a verificar que el hueco siga libre y crea el evento en Google Calendar. Título: servicio + nombre del cliente; descripción: teléfono y nota breve. No se invita por correo al cliente final.
5. **Recordatorios por WhatsApp:** por defecto **24 h antes** y **2 h antes** (configurable por bot, se puede apagar). Cada recordatorio trae botones **Confirmo / Reprogramar / Cancelar**.
6. **Cancelar o reprogramar** desde WhatsApp: cancelar borra o marca el evento en Google; reprogramar vuelve al paso 2.
7. **Portal:** lista de próximas citas por bot con estado (confirmada, cancelada, asistió, no asistió) y botón para que el equipo marque asistencia.
8. **Derivación a humano:** si el cliente pide algo fuera de lo configurado (otro servicio, urgencia, grupo), se usa el handoff de PRD-010 en vez de agendar.

## 3. Diseño técnico propuesto

### 3.1 Permisos de Google (cambio de contrato de PRD-013)
- Este PRD levanta, solo para Google Calendar y solo con la capability nueva, la exclusión de "calendar writes" y "booking" de PRD-013.
- Se agrega la capability `calendar.events.write` y el scope `https://www.googleapis.com/auth/calendar.events.owned` (crear, editar y borrar eventos solo en calendarios propios). Referencia: [scopes de Calendar API](https://developers.google.com/calendar/api/auth).
- Las conexiones existentes **deben reautorizar** (OAuth de nuevo) para activar la agenda. Sin ese permiso, la función queda apagada y el portal lo indica.
- Agregar un scope sensible puede requerir **verificación de la app OAuth en Google Cloud**. Hay que revisarlo antes del piloto.

### 3.2 Persistencia (migración `20261206_0030`)
- `bookable_service`: bot, nombre, duración, margen, anticipación mínima y máxima, activo, versión.
- `appointment`: organización, bot, conversación, cliente (nombre y WhatsApp), servicio, inicio y fin en UTC, calendario y `google_event_id`, estado (`confirmed`, `cancelled`, `attended`, `no_show`), origen (`portal`, `whatsapp`), clave de idempotencia y hash de la solicitud, versión. Reprogramar es cancelar + reservar de nuevo.
- `appointment_reminder`: cita, paso (24h, 2h), `due_at`, estado, intento de envío asociado.
- Google sigue siendo la fuente de verdad de la ocupación; Luri guarda solo lo necesario para recordar, auditar y medir.

### 3.3 Flujo en el motor de IA
- Nueva intención acotada `appointment` en los contratos de `generative_ai`. El modelo solo puede devolver acciones cerradas: `offer_slots`, `select_slot(id)`, `confirm`, `cancel`, `reschedule`. El backend valida cada acción, como ya hace con el resto de las respuestas.
- Los IDs de los huecos ofrecidos se guardan en el estado de la conversación con expiración (por ejemplo 15 min), para que "el segundo" o "el de las 10" se resuelva contra opciones reales.
- **Anti doble reserva:** antes de crear el evento se repite freebusy y se usa una clave de idempotencia por conversación + hueco. Si el hueco se ocupó, Luri ofrece nuevas opciones.

### 3.4 Recordatorios y la ventana de 24 h de WhatsApp
- Un recordatorio 24 h antes casi siempre cae **fuera** de la ventana de 24 h, así que debe ir como **plantilla de utilidad aprobada por Meta** (por ejemplo `recordatorio_cita` con variables nombre, servicio, fecha y hora). Cada envío de plantilla tiene costo según [la tarifa de Meta](https://developers.facebook.com/documentation/business-messaging/whatsapp/pricing). Meta anunció cambios de precios para octubre de 2026; hay que confirmar la tarifa vigente para Perú antes de fijar el precio.
- Si la ventana está abierta, se envía como texto normal (sin costo de plantilla).
- El worker reutiliza el patrón de `website_reminders`: cola en BD, lease de envío, y no reenviar si ya salió.
- **Créditos:** cada cita creada y cada recordatorio con plantilla descuentan créditos IA o un contador propio (a decidir, ver §6).

### 3.5 Seguridad y auditoría
- Todo con alcance por organización y bot (RBAC de PRD-003).
- Eventos de auditoría (PRD-017): servicio creado o editado, cita creada, cancelada o reprogramada, recordatorio enviado o fallido.
- No se guardan payloads de Google; los errores se reducen a errores seguros, como en PRD-013.

## 4. Fuera de alcance v1
- Varios profesionales o recursos por bot (un calendario por bot en v1).
- Cobros o señas al reservar (se puede enlazar después con PRD-019 o Mercado Pago).
- Outlook o Calendly; sincronizar eventos creados a mano fuera de Luri.
- Invitaciones por correo al cliente final.
- Listas de espera y citas grupales.

## 5. Fases y validación

### Fase A implementada (backend)
- Capability `calendar.events.write`. Requiere `read_only=false` y viceversa (se valida al crear y al editar la integración). El OAuth pide `calendar.events.owned` solo para conexiones con esa capability.
- `GoogleCalendarAdapter.create_event` usa como id del evento el UUID de la cita en base32hex, así un reintento recibe 409 y no duplica. `cancel_event` acepta 204, 404 y 410. Antes de escribir se revisa que el token refrescado traiga el scope de escritura; si no, el error es `INTEGRATION_AUTH_REQUIRED` (hay que reconectar Google).
- `BusinessHoursResolver.open_intervals` y `BusinessCalendarService.applicable_open_intervals` calculan los tramos abiertos del bot por minuto con las mismas reglas de PRD-015.
- `AppointmentService`: servicios agendables, huecos libres, reservar y cancelar. Al reservar bloquea la fila del bot, vuelve a leer free/busy de Google y las citas locales confirmadas, y valida horario, anticipación mínima y máxima y margen. Si falla el guardado local, borra el evento creado. Un índice único parcial `(bot_id, starts_at) WHERE status='confirmed'` es la última barrera.
- Recordatorios `24h` y `2h` quedan programados en `appointment_reminder` (solo los que aún no vencieron). El envío por WhatsApp es la Fase C.
- Permisos: `appointments.read` (todos los roles), `appointments.book` (owner, admin, operator) y `appointments.configure` (owner, admin).
- API: `/organizations/{organization_id}/appointments` con `services`, `services/{id}/slots`, reservar, listar, ver y `/{id}/cancel`.
- Auditoría: `appointment_service.created|updated`, `appointment.booked|cancelled`.
1. **Fase A, backend:** scopes, migración, servicios, cálculo de huecos, creación y cancelación de eventos. Pruebas con transporte HTTP simulado.
2. **Fase B, conversación:** intención `appointment`, ofrecer, confirmar, cancelar y reprogramar en WhatsApp.
3. **Fase C, recordatorios:** plantilla de Meta, worker y botones de respuesta.
4. **Fase D, portal:** configuración de servicios y lista de citas.
5. **Smoke real en staging** con un Google Calendar de prueba y un número de WhatsApp piloto.

Cada fase pasa las puertas de CORE_GOVERNANCE: `pytest`, `ruff`, `black`, `mypy` y validación con Docker y PostgreSQL por la migración.

## 6. Decisiones abiertas para Angelo
1. **¿Agenda automática o con aprobación?** Propuesta: automática. Opción alternativa: la cita queda "pendiente" hasta que alguien del negocio la apruebe en el portal.
2. **Horarios de recordatorio:** ¿24 h + 2 h está bien como valor por defecto?
3. **Cobro:** ¿la agenda es un plan o add-on aparte, o consume créditos IA?
4. **Cliente piloto:** ¿qué negocio usamos para probar primero? Define los servicios de ejemplo y la plantilla.
5. **Cuenta de Meta:** ¿quién registra la plantilla de recordatorio en el WhatsApp Business Manager del piloto?
