# PRD-026 — Seguimientos del CRM enviados por WhatsApp

**Estado:** PROPUESTO (pendiente de aprobación; no hay código)
**Fecha:** 2026-12-05
**Depende de:** CRM de la intranet (`docs/CRM_INTRANET.md`), PRD-008 WhatsApp Live
Messaging, alertas por plantilla al asesor (`adviser_alert.py`).

## Objetivo

Hoy el "Próximo seguimiento" de una ficha del CRM es solo un recordatorio visual:
cuando vence, suma uno en "Seguimientos pendientes" y alguien del equipo tiene que
acordarse de escribir al cliente. Muchos seguimientos se pierden así.

Este PRD propone que, si la empresa lo elige para ese contacto, Luri envíe el
seguimiento por WhatsApp a la hora programada, sin que nadie tenga que hacerlo a mano,
y que el CRM muestre si se envió, si falló o si se canceló y por qué.

Kalivur lo usa primero internamente y luego lo ofrece a sus clientes dentro de Luri.

## Contexto que condiciona el diseño

1. **Ventana de 24 horas de Meta.** Un mensaje de texto libre solo se puede enviar
   si el cliente escribió en las últimas 24 h. Fuera de esa ventana WhatsApp solo
   acepta **plantillas aprobadas por Meta**. Un seguimiento de CRM normalmente se
   programa para días después, así que el camino principal es la plantilla.
2. **Costo por mensaje.** Desde el 1 de octubre de 2026 Meta cobra los mensajes de
   servicio por encima de 1.000 al mes por número, y cobra las plantillas de
   utilidad y marketing según su tarifa por país. Cada seguimiento enviado tiene
   costo para la empresa y el portal debe decirlo antes de activarlo.
3. **Ya existe la pieza de envío de plantillas.** `WhatsAppTemplateMessage` y
   `MetaClient.send_template_message` ya envían plantillas (hoy para la alerta al
   asesor). Este PRD reutiliza esa vía y la cola `outbound_message_attempt`; no crea
   un engine nuevo (regla de `CORE_GOVERNANCE.md`).
4. **Ya existe un patrón de envío diferido.** `website_reminders.py` programa
   recordatorios con `next_attempt_at`, horario 8:00–21:00 en la zona del bot y
   revalidación justo antes de enviar. Este PRD sigue el mismo patrón.

## Alcance de esta primera entrega

- En la ficha del contacto, junto a "Próximo seguimiento", un selector:
  - **Solo recordarme** (comportamiento actual, valor por defecto).
  - **Enviar por WhatsApp automáticamente**.
- Al elegir envío automático, el usuario escribe el texto del seguimiento
  (1–1000 caracteres) con vista previa.
- Envío:
  - Si al momento del envío la ventana de 24 h está abierta: se envía el texto tal cual.
  - Si está cerrada: se envía la **plantilla de seguimiento** configurada por la
    empresa, con el nombre del contacto y el texto escrito como variables
    (si la plantilla tiene esas variables). Si la empresa no tiene plantilla
    aprobada, no se ofrece el envío automático fuera de ventana y la ficha lo avisa.
- Solo se envía entre 8:00 y 21:00 en la zona horaria del bot; si vence fuera de
  ese horario, sale a las 8:00 del día siguiente.
- Un seguimiento automático por contacto a la vez (el campo actual, no una secuencia).
- El mensaje enviado aparece en la conversación del contacto en la bandeja, como
  saliente de la empresa, igual que una respuesta manual.
- Estado visible en la ficha y en la lista: Programado · Enviado · Falló · Cancelado
  (con motivo corto). Al enviarse, `next_follow_up_at` queda vacío.
- Configuración por empresa en el portal (sección WhatsApp): nombre de la plantilla
  de seguimiento, idioma y número de WhatsApp desde el que sale.

## Cuándo NO se envía (se cancela y se muestra el motivo)

Se revalida todo justo antes de enviar, no solo al programar:

- El contacto escribió después de que se programó el seguimiento
  ("El cliente respondió; revisa la conversación").
- Hay un handoff humano activo o pedido en su conversación.
- El contacto está archivado o clasificado como inactivo.
- El contacto pidió no recibir mensajes (ver "Baja").
- El canal de WhatsApp está inactivo o cambió de número.
- La ventana está cerrada y no hay plantilla aprobada configurada.
- Alguien cambió la fecha, el modo o el texto (la versión de la ficha cambió); en ese
  caso manda la programación nueva, no la vieja.

## Baja (opt-out)

- Si el cliente responde "baja", "no me escriban" o similar, la ficha se marca como
  **No contactar** y se cancelan sus seguimientos automáticos. El equipo puede ver y
  quitar la marca a mano (permiso `contacts.update`).
- La detección inicial es por lista fija de frases, sin IA, para no gastar créditos
  ni depender del modelo.

## Datos (migración nueva, posterior a `20261204_0029` o a la de PRD-025 agenda si entra antes)

En `customer_profile`:

- `follow_up_mode`: `reminder` | `whatsapp` (por defecto `reminder`).
- `follow_up_message_ciphertext`: texto del seguimiento, cifrado como las notas.
- `follow_up_status`: `scheduled` | `sent` | `failed` | `cancelled` | null.
- `follow_up_status_reason`: código corto seguro (sin PII).
- `follow_up_outbound_id`: intento de envío asociado.
- `do_not_contact`: booleano.

Configuración de plantilla por empresa: reutiliza la configuración del canal de
WhatsApp (`template_name`, `language` con las mismas validaciones que
`AdviserAlertConfig`).

El envío usa `outbound_message_attempt` con clave de idempotencia
`crm-follow-up:{contact_id}:{profile_version}` para que un mismo seguimiento nunca
salga dos veces, aunque el worker se reinicie.

## Permisos y seguridad

- Programar o cancelar un envío automático requiere `contacts.update` **y**
  `contacts.read_sensitive` (se escribe a un teléfono).
- Todo filtrado por `organization_id`; el contacto, el canal y el bot deben ser de la
  misma empresa.
- Auditoría de programar, cancelar y enviar, sin teléfono ni texto del mensaje.
- No se usa IA para redactar ni decidir el envío en esta entrega: no consume
  créditos de IA.

## Portal (UX)

- Ficha: selector "Solo recordarme / Enviar por WhatsApp", campo de texto, vista
  previa, aviso "Este envío tiene costo de Meta" y aviso si falta plantilla.
- Lista y tarjetas: etiqueta del estado del seguimiento.
- Inicio: "Seguimientos pendientes" cuenta solo los de modo recordatorio vencidos;
  se agrega "Seguimientos que fallaron" si hay alguno.

## Fuera de alcance (evolución posible)

- Secuencias de varios seguimientos o campañas masivas.
- Redacción o personalización del texto con IA.
- Crear o enviar a aprobación la plantilla desde Luri (por ahora se crea en el
  WhatsApp Manager de Meta y se escribe su nombre en el portal).
- Envío por email o SMS.

## Riesgos

- **Plantilla rechazada o mal clasificada por Meta** (por ejemplo, marcada como
  marketing): el envío falla con código claro y la ficha lo muestra; no se reintenta
  en bucle.
- **Costo inesperado para el cliente de Luri:** aviso en la ficha y conteo mensual de
  seguimientos enviados en la configuración.
- **Mensaje a quien ya respondió o pidió baja:** mitigado con la revalidación previa
  al envío y la marca No contactar.

## Validación

- Pruebas de contrato, RBAC y aislamiento entre empresas.
- Pruebas del worker: dentro de ventana (texto), fuera de ventana (plantilla), sin
  plantilla (cancelado), horario nocturno (se pospone), cliente respondió, handoff,
  baja, cambio de versión, idempotencia tras reinicio.
- Gates de `CORE_GOVERNANCE.md`: pytest, ruff, black, mypy; migración validada en
  Docker/PostgreSQL.
- Smoke real con Meta en staging con una plantilla aprobada antes de activarlo para
  clientes.

## Criterios de aceptación

1. Un seguimiento en modo WhatsApp sale una sola vez a la hora programada (o a las
   8:00 siguientes) y aparece en la conversación.
2. Fuera de la ventana de 24 h solo sale como plantilla aprobada; nunca texto libre.
3. Si el cliente respondió, hay handoff, está archivado o pidió baja, no sale y la
   ficha dice por qué.
4. El modo "Solo recordarme" se comporta exactamente como hoy.
5. Ningún dato de una empresa es visible o utilizable por otra.

## Decisiones abiertas para el dueño

1. ¿El texto libre dentro de la ventana de 24 h se usa, o siempre se envía la
   plantilla para que el mensaje sea igual en todos los casos?
2. ¿Una plantilla por empresa basta, o se necesitan varias (por ejemplo, una para
   prospectos y otra para clientes)?
3. ¿El envío automático se activa para todos los planes o solo para algunos
   (PRD-018 planes y límites)?
