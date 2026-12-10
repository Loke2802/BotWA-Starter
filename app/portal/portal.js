const storageKey = "luri.portal.access-token";
const organizationKey = "luri.portal.organization-id";

const state = {
  activeOrganization: null,
  organizations: [],
  user: null,
  permissions: [],
  token: sessionStorage.getItem(storageKey),
  view: "overview",
  configurationBot: null,
  configurationSourcesPage: 1,
};

const loginScreen = document.querySelector("#login-screen");
const appShell = document.querySelector("#app-shell");
const content = document.querySelector("#portal-content");
const picker = document.querySelector("#organization-picker");
const organizationName = document.querySelector("#organization-name");
const notice = document.querySelector("#portal-notice");
const createOrganizationButton = document.querySelector("#create-organization");
const organizationModal = document.querySelector("#organization-modal");
const organizationForm = document.querySelector("#organization-form");

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>'"]/g, (character) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    "'": "&#039;",
    '"': "&quot;",
  })[character]);
}

function formatDate(value) {
  if (!value) return "—";
  return new Intl.DateTimeFormat("es-PE", { dateStyle: "medium", timeStyle: "short" }).format(new Date(value));
}

function showNotice(message) {
  notice.textContent = message;
  notice.hidden = false;
}

function clearNotice() {
  notice.hidden = true;
  notice.textContent = "";
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: {
      Accept: "application/json",
      ...(options.body ? { "Content-Type": "application/json" } : {}),
      ...(state.token ? { Authorization: `Bearer ${state.token}` } : {}),
      ...(options.headers || {}),
    },
  });
  if (response.status === 401) {
    signOut();
    throw new Error("Tu sesión venció. Ingresa nuevamente.");
  }
  if (!response.ok) {
    const detail = await response.json().catch(() => null);
    const message = typeof detail?.detail === "string" ? detail.detail : response.status === 422 ? "Revisa los campos del formulario." : response.status === 403 ? "No tienes permiso para esta acción." : "No se pudo completar la solicitud. Intenta nuevamente.";
    const error = new Error(message);
    error.status = response.status;
    throw error;
  }
  return response.json();
}

async function login(event) {
  event.preventDefault();
  const error = document.querySelector("#login-error");
  error.textContent = "";
  const email = document.querySelector("#email").value;
  const password = document.querySelector("#password").value;
  try {
    const result = await api("/auth/login", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    });
    state.token = result.access_token;
    sessionStorage.setItem(storageKey, result.access_token);
    await startWorkspace();
  } catch (_error) {
    error.textContent = "No se pudo ingresar. Revisa tu correo y contraseña.";
  }
}

function signOut() {
  window.LuriConversations.reset();
  window.LuriCRM.reset();
  window.LuriOnboarding.reset();
  renderGeneration++;
  content.innerHTML = "";
  sessionStorage.removeItem(storageKey);
  sessionStorage.removeItem(organizationKey);
  state.token = null;
  state.activeOrganization = null;
  state.user = null;
  state.permissions = [];
  loginScreen.hidden = false;
  appShell.hidden = true;
}

function selectedOrganization() {
  return state.organizations.find((organization) => organization.id === state.activeOrganization);
}

function renderOrganizationPicker() {
  picker.innerHTML = state.organizations.map((organization) => (
    `<option value="${escapeHtml(organization.id)}">${escapeHtml(organization.name)}</option>`
  )).join("");
  picker.value = state.activeOrganization;
  picker.hidden = state.organizations.length <= 1;
  const organization = selectedOrganization();
  organizationName.textContent = organization?.name || "Empresa";
}

async function startWorkspace() {
  clearNotice();
  const [result, currentUser, access] = await Promise.all([api("/organizations"), api("/auth/me"), api("/permissions/me")]);
  state.user = currentUser.user;
  state.permissions = access.permissions;
  state.organizations = result.organizations || [];
  if (!state.organizations.length) {
    throw new Error("No tienes una empresa asignada todavía.");
  }
  const saved = sessionStorage.getItem(organizationKey);
  const query = new URLSearchParams(window.location.search);
  const linkedOrganization = query.get("org");
  const linkedConversation = query.get("conversation");
  const canOpenLink = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(linkedConversation || "")
    && state.organizations.some((item) => item.id === linkedOrganization);
  const preferred = canOpenLink ? linkedOrganization : saved;
  state.activeOrganization = state.organizations.some((item) => item.id === preferred)
    ? preferred : state.organizations[0].id;
  if (canOpenLink) {
    state.view = "conversations";
    document.querySelectorAll(".nav-item").forEach((item) => item.classList.toggle("active", item.dataset.view === state.view));
  }
  renderOrganizationPicker();
  createOrganizationButton.hidden = state.user?.role !== "platform_admin";
  loginScreen.hidden = true;
  appShell.hidden = false;
  await renderView(canOpenLink ? linkedConversation : null);
}

function openOrganizationModal() {
  if (state.user?.role !== "platform_admin") return;
  document.querySelector("#organization-form-error").textContent = "";
  organizationForm.reset();
  organizationModal.hidden = false;
  document.querySelector("#new-organization-name").focus();
}

function closeOrganizationModal() {
  organizationModal.hidden = true;
  organizationForm.reset();
}

function slugify(value) {
  return value.toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "")
    .replace(/[^a-z0-9]+/g, "-").replace(/(^-|-$)/g, "");
}

async function createOrganization(event) {
  event.preventDefault();
  const error = document.querySelector("#organization-form-error");
  error.textContent = "";
  const name = document.querySelector("#new-organization-name").value.trim();
  const slug = slugify(document.querySelector("#new-organization-slug").value);
  const email = document.querySelector("#new-owner-email").value.trim();
  const firstName = document.querySelector("#new-owner-first-name").value.trim();
  const password = document.querySelector("#new-owner-password").value;
  if (password.length < 12) {
    error.textContent = "La contraseña temporal debe tener al menos 12 caracteres.";
    return;
  }
  try {
    const created = await api("/platform/organizations", {
      method: "POST",
      body: JSON.stringify({ name, slug, settings: { locale: "es", timezone: "America/Lima" } }),
    });
    try {
      await api("/users", {
        method: "POST",
        body: JSON.stringify({ organization_id: created.organization.id, email, first_name: firstName || null, password, role: "organization_owner" }),
      });
    } catch (_ownerError) {
      error.textContent = "La empresa se creó, pero no se pudo crear su propietario. No crees otra empresa: solicita soporte para completar el acceso.";
      return;
    }
    const result = await api("/organizations");
    state.organizations = result.organizations || [];
    state.activeOrganization = created.organization.id;
    sessionStorage.setItem(organizationKey, state.activeOrganization);
    renderOrganizationPicker();
    closeOrganizationModal();
    showNotice("Empresa y acceso de propietario creados correctamente.");
    await renderView();
  } catch (_error) {
    error.textContent = "No se pudo crear la empresa. Revisa que el identificador y el correo no estén en uso.";
  }
}

async function loadSafe(path) {
  try {
    return await api(path);
  } catch (error) {
    return { error: error.message };
  }
}

function header(title, description) {
  return `<div class="view-heading"><div><h3>${escapeHtml(title)}</h3><p class="muted">${escapeHtml(description)}</p></div></div>`;
}

function table(headers, rows) {
  if (!rows.length) return '<p class="empty">Aún no hay información para mostrar.</p>';
  return `<div class="table-wrap"><table><thead><tr>${headers.map((item) => `<th>${escapeHtml(item)}</th>`).join("")}</tr></thead><tbody>${rows.join("")}</tbody></table></div>`;
}

function setupMarkup(steps) {
  const progress = window.LuriSetup.progress(steps);
  if (!progress.left) return "";
  const next = progress.next;
  const nextAction = next.owner === "luri" ? '<p class="setup-next-luri">El equipo de Luri se encarga de este paso. No tienes que hacer nada.</p>' :
    '<button type="button" class="primary-button compact-button" data-setup-view="' + escapeHtml(next.view) + '">Hacerlo ahora</button>';
  return '<article class="panel setup-panel">' +
    '<div class="setup-head"><div class="setup-ring" style="--p:' + progress.percent + '" role="img" aria-label="Configurado al ' + progress.percent + '%"><span>' + progress.percent + '%</span></div>' +
    '<div><h4>Luri está configurado al ' + progress.percent + "%</h4><p>Vas " + progress.done + " de " + progress.total + " pasos. " +
    (progress.left === 1 ? "¡Te falta solo uno!" : "Te faltan " + progress.left + ".") + "</p></div></div>" +
    '<div class="setup-next"><small>Siguiente paso</small><strong>' + escapeHtml(next.label) + "</strong>" + nextAction + "</div>" +
    '<details><summary>Ver todos los pasos</summary><ol class="setup-steps">' +
    steps.map((step) => '<li class="' + (step.done ? "done" : "") + '"><span class="setup-check" aria-hidden="true">' + (step.done ? "✓" : "") + '</span><span class="setup-label">' + escapeHtml(step.label) +
      '<span class="sr-only">' + (step.done ? " (listo)" : " (pendiente)") + "</span></span>" +
      (step.done ? "" : step.owner === "luri" ? "<small>Lo hace Luri</small>" : '<button type="button" class="crm-link" data-setup-view="' + escapeHtml(step.view) + '">Hacerlo →</button>') +
      "</li>").join("") + "</ol></details></article>";
}

async function renderOverview(organizationId) {
  const tz = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  const [crm, activity, onboarding, botsResult, credits] = await Promise.all([
    loadSafe(`/organizations/${organizationId}/crm/summary`),
    loadSafe(`/organizations/${organizationId}/crm/activity?tz=${encodeURIComponent(tz)}`),
    loadSafe(`/organizations/${organizationId}/onboarding`),
    loadSafe("/bots"),
    loadSafe(`/organizations/${organizationId}/credits`),
  ]);
  const bot = (botsResult.bots || []).find((item) => item.organization_id === organizationId);
  const home = window.LuriHome.summarize({crm, activity, credits});
  const kpis = home.kpis.map((kpi) => `<article class="metric-card home-kpi"><span>${escapeHtml(kpi.label)}</span><strong>${escapeHtml(String(kpi.value))}</strong>` +
    (kpi.percent === null || kpi.percent === undefined ? "" : `<div class="credit-bar${kpi.percent >= 80 ? " warn" : ""}"><span style="width:${kpi.percent}%"></span></div>`) +
    `<small class="${kpi.trend > 0 ? "up" : kpi.trend < 0 ? "down" : ""}">${escapeHtml(kpi.hint)}</small></article>`).join("");
  const todo = home.todo.length ? `<ul class="home-todo">${home.todo.map((item, index) => `<li><strong>${item.count}</strong><span>${escapeHtml(item.label)}</span><button type="button" class="crm-link" data-home-todo="${index}">Ver →</button></li>`).join("")}</ul>` :
    '<p class="home-clear">Todo al día. Luri sigue atendiendo por ti.</p>';
  const top = Math.max(1, ...home.funnel.map((row) => row.count));
  const funnel = home.funnel.map((row) => `<button type="button" class="home-funnel-row" data-home-stage="${row.stage}"><span>${escapeHtml(row.label)}</span><span class="home-bar"><span style="width:${Math.round(row.count / top * 100)}%"></span></span><strong>${row.count}</strong></button>`).join("");
  const peak = Math.max(1, ...home.days.map((d) => d.conversations));
  const weekday = (day) => new Intl.DateTimeFormat("es-PE", { weekday: "short", timeZone: "UTC" }).format(new Date(day + "T12:00:00Z"));
  const days = home.days.map((d) => `<div class="home-day" title="${d.conversations} conversaciones"><span class="home-day-count">${d.conversations}</span><span class="home-day-bar" style="height:${Math.max(4, Math.round(d.conversations / peak * 100))}%"></span><small>${escapeHtml(weekday(d.day))}</small></div>`).join("");
  state.homeTodo = home.todo;
  return `${header("Hola, esto hizo Luri por ti", "Resumen de los últimos 7 días.")}${creditAlertMarkup(credits)}${onboarding.error ? "" : setupMarkup(window.LuriSetup.steps({onboarding, bot, credits}))}
    ${kpis ? `<div class="metric-grid">${kpis}</div>` : ""}
    <div class="home-grid">
      <article class="panel"><h4>Para hoy</h4>${todo}</article>
      ${funnel ? `<article class="panel"><h4>Embudo de clientes</h4><div class="home-funnel">${funnel}</div></article>` : ""}
    </div>
    ${days ? `<article class="panel"><h4>Conversaciones por día</h4><div class="home-days">${days}</div></article>` : ""}`;
}

function creditAlertMarkup(credits) {
  const alert = window.LuriHome.creditAlert(credits);
  if (!alert) return "";
  return '<div class="credit-alert ' + alert.level + '" role="' + (alert.level === "danger" ? "alert" : "status") + '"><strong>' +
    escapeHtml(alert.title) + "</strong><p>" + escapeHtml(alert.text) + "</p></div>";
}

function mountOverview(content) {
  content.querySelectorAll("[data-setup-view]").forEach((button) => button.addEventListener("click", () => window.LuriPortal.go(button.dataset.setupView)));
  content.querySelectorAll("[data-home-todo]").forEach((button) => button.addEventListener("click", () => {
    const item = state.homeTodo[Number(button.dataset.homeTodo)];
    if (item.filters) window.LuriCRM.preset(item.filters);
    window.LuriPortal.go(item.view);
  }));
  content.querySelectorAll("[data-home-stage]").forEach((button) => button.addEventListener("click", () => {
    window.LuriCRM.preset({stage: button.dataset.homeStage});
    window.LuriPortal.go("contacts");
  }));
}

async function renderConversations(organizationId) {
  return window.LuriConversations.render(organizationId, api, state.user, state.permissions);
}

async function renderContacts(organizationId) {
  return window.LuriCRM.render(organizationId, api, renderView);
}

async function renderTeam() {
  const result = await loadSafe("/users");
  if (result.error) return `${header("Equipo", "Usuarios con acceso a tu espacio.")}<p class="empty">No tienes permiso para ver usuarios.</p>`;
  return `${header("Equipo", `${result.total} usuarios con acceso.`)}<article class="panel">${table(["Nombre", "Correo", "Rol", "Estado"], result.users.map((item) => {
    const name = [item.first_name, item.last_name].filter(Boolean).join(" ");
    return `<tr><td>${escapeHtml(name || "Sin nombre")}</td><td>${escapeHtml(item.email)}</td><td>${escapeHtml(item.role)}</td><td><span class="status ${item.status === "active" ? "active" : "archived"}">${escapeHtml(item.status)}</span></td></tr>`;
  }))}</article>`;
}

const aiModelLabels = {
  "": "Predeterminado de la plataforma",
  "gpt-6-luna": "Luna",
  "gpt-6.1-terra": "Terra",
  "claude-haiku-5-5": "Claude Haiku",
  "claude-sonnet-5-5": "Claude Sonnet",
};
const sourceStatusLabels = { draft: "Borrador", published: "Publicada", archived: "Archivada" };

function creditsMarkup(credits, ledger) {
  if (credits.error) return "";
  // Periods are computed in UTC; label them in UTC so "1 dic." does not show as "30 nov.".
  const day = (value) => new Intl.DateTimeFormat("es-PE", { dateStyle: "medium", timeZone: "UTC" }).format(new Date(value));
  const meter = (label, period) => {
    const percent = period.allowance ? Math.min(100, Math.round(period.used / period.allowance * 100)) : 0;
    return '<div class="credit-meter"><p><strong>' + label + "</strong> · " + escapeHtml(day(period.starts_at)) + " al " + escapeHtml(day(new Date(period.ends_at).getTime() - 1)) + "</p>" +
      (period.allowance === null ? "" : '<div class="credit-bar' + (percent >= 80 ? " warn" : "") + '"><span style="width:' + percent + '%"></span></div>') +
      "<p>" + period.used + (period.allowance === null ? "" : " de " + period.allowance) + " créditos usados · " + period.responses + " respuestas de IA" +
      (period.remaining === null ? "" : " · quedan " + Math.max(0, period.remaining)) + "</p></div>";
  };
  const plan = credits.plan;
  const isAdmin = state.user?.role === "platform_admin";
  const admin = isAdmin ? '<details class="ai-source-create"><summary>Administrar paquete (solo Luri)</summary>' +
    '<form id="credit-plan-form"><label>Paquete<input name="package_name" maxlength="80" required value="' + escapeHtml(plan?.package_name || "") + '"></label>' +
    '<label>Créditos por mes<input name="monthly_credits" type="number" min="0" required value="' + (plan?.monthly_credits ?? "") + '"></label>' +
    '<label>Tope semanal<input name="weekly_credits" type="number" min="0" required value="' + (plan?.weekly_credits ?? "") + '"></label>' +
    '<label>Margen de crédito (%)<input name="overdraft_percent" type="number" min="0" max="50" required value="' + (plan?.overdraft_percent ?? 10) + '"></label>' +
    '<p class="form-error" role="alert"></p><button class="primary-button compact-button">Guardar paquete</button></form>' +
    '<form id="credit-grant-form"><label>Recarga extra (créditos)<input name="credits" type="number" min="1" required></label>' +
    '<label>Nota (pago, referencia)<input name="note" maxlength="200" required></label>' +
    '<p class="form-error" role="alert"></p><button class="primary-button compact-button">Registrar recarga</button></form></details>' : "";
  const history = (ledger.error ? [] : ledger).map((item) => "<li>" + escapeHtml(formatDate(item.created_at)) + " · " + (item.credits > 0 ? "+" : "") + item.credits + " · " + escapeHtml(item.note) + "</li>").join("");
  return '<section class="panel ai-panel" aria-label="Créditos"><h4>Créditos de IA</h4>' + creditAlertMarkup(credits) +
    '<p class="field-hint">' + (plan ? "Paquete " + escapeHtml(plan.package_name) + ": " + plan.monthly_credits + " créditos al mes, hasta " + plan.weekly_credits + " por semana." +
      (credits.extra_credits ? " Recargas extra este mes: " + credits.extra_credits + "." : "") : "Aún no tienes un paquete asignado; mostramos tu consumo.") +
    (plan && plan.overdraft_percent ? " Margen de crédito: " + plan.overdraft_percent + "% extra si se acaba el paquete; después Luri pasa los clientes a tu equipo." : "") +
    " Los mensajes fijos no consumen créditos.</p>" + meter("Esta semana", credits.week) + meter("Este mes", credits.month) +
    (credits.cost_usd_month === null || credits.cost_usd_month === undefined ? "" : '<p class="field-hint">Costo real de IA este mes (solo Luri): US$ ' + credits.cost_usd_month.toFixed(2) + "</p>") +
    (history ? '<details><summary>Historial de recargas</summary><ul class="credit-history">' + history + "</ul></details>" : "") + admin + "</section>";
}

async function renderConfiguration(organizationId) {
  const botsResult = await loadSafe("/bots");
  const bots = (botsResult.bots || []).filter((bot) => bot.organization_id === organizationId);
  const bot = bots.find((item) => item.id === state.configurationBot) || bots[0];
  const heading = header("Configuración de IA", "Modelo, perfil y fuentes de cada asistente.");
  if (!bot) return heading + '<p class="empty">' + (botsResult.error ? "No se pudo cargar la lista de asistentes." : "Esta empresa aún no tiene un asistente.") + "</p>";

  const botPath = "/bots/" + encodeURIComponent(bot.id);
  const sourcesPath = "/organizations/" + encodeURIComponent(organizationId) + botPath + "/knowledge";
  const page = state.configurationBot === bot.id ? state.configurationSourcesPage : 1;
  const creditsPath = "/organizations/" + encodeURIComponent(organizationId) + "/credits";
  const [profileResult, sources, credits, ledger] = await Promise.all([
    loadSafe(botPath + "/business-configuration"),
    loadSafe(sourcesPath + "?page=" + page + "&page_size=12"),
    loadSafe(creditsPath),
    loadSafe(creditsPath + "/ledger"),
  ]);
  const profile = profileResult.business_configuration;
  const ai = bot.settings?.generative_ai || {};
  const selectedModel = ai.model || "";
  const permissions = state.permissions;
  const picker = bots.length > 1 ? '<label class="ai-bot-picker">Asistente<select id="ai-config-bot">' + bots.map((item) =>
    '<option value="' + escapeHtml(item.id) + '"' + (item.id === bot.id ? " selected" : "") + ">" + escapeHtml(item.name) + "</option>"
  ).join("") + "</select></label>" : "";

  const model = permissions.includes("bots.update")
    ? '<form id="ai-model-form"><label>Modelo<select name="model">' + Object.entries(aiModelLabels).map(([id, label]) =>
        '<option value="' + escapeHtml(id) + '"' + (id === selectedModel ? " selected" : "") + ">" + escapeHtml(label) + "</option>"
      ).join("") + '</select></label><p class="field-hint">Cambiar de modelo puede afectar el consumo de IA e interrumpir respuestas en curso.</p>' +
      '<p class="form-error" role="alert"></p><button class="primary-button compact-button">Guardar modelo</button></form>'
    : '<p class="ai-value">' + escapeHtml(aiModelLabels[selectedModel] || selectedModel) + "</p>";

  const profileFields = profile ? '<form id="ai-profile-form">' +
    '<label>Nombre comercial<input name="business_name" required maxlength="200" value="' + escapeHtml(profile.business_name) + '"></label>' +
    '<label>Descripción<textarea name="description" required maxlength="1000" rows="3">' + escapeHtml(profile.description) + "</textarea></label>" +
    '<label>Instrucciones de atención<textarea name="service_instructions" required maxlength="4000" rows="5">' + escapeHtml(profile.service_instructions) + "</textarea></label>" +
    '<p class="form-error" role="alert"></p><button class="primary-button compact-button">Guardar perfil</button></form>' : "";
  const profileMarkup = !profile
    ? '<p class="empty">El perfil comercial todavía no está disponible.</p>'
    : permissions.includes("business_configuration.update") ? profileFields
      : '<p class="ai-value">' + escapeHtml(profile.business_name) + '</p><p class="ai-source-text">' + escapeHtml(profile.description) + "</p>";
  const profileDetails = profile ? '<p class="field-hint">' + escapeHtml(profile.timezone) + ' · ' +
    (profile.services?.length ?? 0) + ' servicios · ' + (profile.payment_methods?.length ?? 0) + ' métodos de pago</p>' : "";

  // Mirrors ai_messages_snapshot on the server: sent back as the optimistic check.
  const aiNeeds = Array.isArray(ai.needs) ? ai.needs : [];
  const messagesSnapshot = {
    opening_reply: ai.opening_reply ?? null,
    follow_up_replies: ai.follow_up_replies || [],
    required_needs: aiNeeds.filter((n) => n.required).map((n) => String(n.key)).sort(),
  };
  const followUps = messagesSnapshot.follow_up_replies;
  const canEditMessages = permissions.includes("bots.update");
  const messagesMarkup = '<section class="panel ai-panel" aria-label="Mensajes fijos y calificación"><h4>Mensajes fijos y calificación</h4>' +
    '<form id="ai-messages-form" data-expected="' + escapeHtml(JSON.stringify(messagesSnapshot)) + '"><fieldset' + (canEditMessages ? "" : " disabled") + '>' +
    '<label>Textos sugeridos<select id="ai-messages-template"><option value="">Elige tu rubro para rellenar los textos…</option>' +
    Object.entries(window.LuriSetup.TEMPLATES).map(([key, item]) => '<option value="' + escapeHtml(key) + '">' + escapeHtml(item.label) + "</option>").join("") +
    '</select></label><p class="field-hint">Rellena los tres mensajes para que los ajustes a tu negocio. No se guarda nada hasta que pulses Guardar.</p>' +
    '<label>Bienvenida (primer mensaje, sin IA)<textarea name="opening_reply" maxlength="1000" rows="3" placeholder="Ej. ¿Qué servicio te gustaría reservar?">' + escapeHtml(messagesSnapshot.opening_reply || "") + '</textarea></label>' +
    '<p class="field-hint">Vacío = la IA responde desde el primer mensaje.' + (ai.whatsapp_ads_only ? '' : ' Los seguimientos solo funcionan con "solo anuncios" activo en este asistente.') + '</p>' +
    '<label>Seguimiento si no responde (a las 4 h)<textarea name="follow_up_1" maxlength="1000" rows="2">' + escapeHtml(followUps[0] || "") + '</textarea></label>' +
    '<label>Segundo seguimiento (a las 12 h)<textarea name="follow_up_2" maxlength="1000" rows="2">' + escapeHtml(followUps[1] || "") + '</textarea></label>' +
    '<p class="field-hint">Se envían entre 08:00 y 21:00 y se cancelan si el cliente responde o atiende tu equipo.</p>' +
    (aiNeeds.length ? '<p><strong>Preguntas obligatorias para "Calificado"</strong></p>' + aiNeeds.map((n) =>
      '<label class="crm-check"><input type="checkbox" name="required_needs" value="' + escapeHtml(n.key) + '"' + (n.required ? " checked" : "") + "> " +
      escapeHtml(n.question || n.key) + "</label>").join("") +
      '<p class="field-hint">Un cliente pasa a Calificado al responder todas las obligatorias y al menos la mitad de las preguntas.</p>' : "") +
    '</fieldset><p class="form-error" role="alert"></p>' + (canEditMessages ? '<button class="primary-button compact-button">Guardar mensajes</button>' : "") + '</form></section>';

  const knowledgeItems = (sources.items || []).map((item) => {
    const publish = item.status === "draft" && permissions.includes("knowledge.publish")
      ? '<button type="button" class="secondary-button" data-ai-publish="' + escapeHtml(item.id) + '">Publicar fuente</button>' : "";
    const edit = item.status !== "archived" && permissions.includes("knowledge.update")
      ? '<details class="ai-source-edit"><summary>Editar fuente</summary><form data-ai-source-id="' + escapeHtml(item.id) + '">' +
        '<label>Título<input name="title" required maxlength="200" value="' + escapeHtml(item.title) + '"></label>' +
        '<label>Información para el asistente<textarea name="content" required maxlength="20000" rows="5">' +
        escapeHtml(item.content) + '</textarea></label><p class="field-hint">' +
        (item.status === "published" ? 'Al guardar, la información actualizada seguirá publicada.' : 'El borrador estará disponible para el asistente cuando lo publiques.') +
        '</p><p class="form-error" role="alert"></p><button class="primary-button compact-button">Guardar cambios</button></form></details>' : "";
    return '<details class="ai-source"><summary><span>' + escapeHtml(item.title) + '</span><span class="ai-source-status">' +
      escapeHtml(sourceStatusLabels[item.status] || item.status) + '</span></summary><p class="ai-source-text">' +
      escapeHtml(item.content) + "</p>" + publish + edit + "</details>";
  }).join("");
  const canAdd = !sources.error && permissions.includes("knowledge.create");
  const pages = Math.max(1, Math.ceil((sources.total || 0) / 12));
  const pagination = pages > 1 ? '<nav class="ai-pagination" aria-label="Páginas de fuentes">' +
    '<button type="button" class="secondary-button" data-ai-page="' + (page - 1) + '"' + (page <= 1 ? " disabled" : "") + '>Anterior</button>' +
    '<span>Página ' + page + ' de ' + pages + '</span><button type="button" class="secondary-button" data-ai-page="' +
    (page + 1) + '"' + (page >= pages ? " disabled" : "") + '>Siguiente</button></nav>' : "";
  const create = canAdd ? '<details class="ai-source-create"><summary>Añadir fuente</summary><form id="ai-source-form">' +
    '<label>Título<input name="title" required maxlength="200" placeholder="Ej. Qué incluye la landing"></label>' +
    '<label>Información para el asistente<textarea name="content" required maxlength="800" rows="5" placeholder="Incluye los datos y condiciones aprobados."></textarea></label>' +
    '<p class="form-error" role="alert"></p><button class="primary-button compact-button">Guardar borrador</button></form></details>' : "";

  const catalogImport = canAdd ? '<details class="ai-source-create" id="catalog-import"><summary>Cargar catálogo (Excel o CSV)</summary>' +
    '<p class="field-hint">Copia la tabla de Excel o Google Sheets con sus encabezados y pégala aquí. Columnas: <strong>Servicio</strong> (obligatoria), Descripción, Precio, Duración y Palabras clave (cómo lo piden tus clientes).</p>' +
    '<label>Filas del catálogo<textarea name="catalog" rows="6" placeholder="Servicio&#9;Precio&#9;Duración"></textarea></label>' +
    '<label>O sube un archivo CSV<input type="file" name="catalog_file" accept=".csv,text/csv"></label>' +
    '<button type="button" class="secondary-button" data-catalog="preview">Ver vista previa</button>' +
    '<div id="catalog-preview"></div><p class="form-error" role="alert" id="catalog-error"></p></details>' : "";

  return heading + '<div id="ai-settings" class="ai-settings" data-org="' + escapeHtml(organizationId) + '" data-bot="' + escapeHtml(bot.id) +
    '" data-model="' + escapeHtml(selectedModel) + '">' + picker +
    '<div class="ai-settings-grid"><section class="panel ai-panel" aria-label="Modelo"><h4>Modelo de IA</h4>' +
    '<p class="field-hint">' + (ai.enabled ? "IA habilitada en este asistente." : "IA desactivada en este asistente.") +
    '</p>' + model + '</section><section class="panel ai-panel" aria-label="Perfil"><h4>Perfil del negocio</h4>' + profileDetails + profileMarkup +
    '</section></div>' + creditsMarkup(credits, ledger) + messagesMarkup +'<section class="panel ai-panel" aria-label="Conocimiento"><h4>Fuentes de conocimiento</h4>' +
    '<p class="field-hint">Las fuentes publicadas pueden usarse en las respuestas del asistente.</p>' +
    '<p class="form-error" id="ai-publish-error" role="alert"></p>' +
    (sources.error ? '<p class="empty">Las fuentes no están disponibles.</p>' : knowledgeItems || '<p class="empty">Aún no hay fuentes en este asistente.</p>') +
    pagination + create + catalogImport + '</section></div>';
}

function mountConfiguration() {
  const root = content.querySelector("#ai-settings");
  if (!root) return;
  const { org, bot, model } = root.dataset;
  const botPath = "/bots/" + encodeURIComponent(bot);
  const sourcesPath = "/organizations/" + encodeURIComponent(org) + botPath + "/knowledge";
  const isCurrent = () => root.isConnected && state.activeOrganization === org && state.view === "configuration";
  const save = async (button, error, operation, confirmation) => {
    if (!isCurrent()) return;
    button.disabled = true;
    error.textContent = "";
    try {
      await operation();
      if (!isCurrent()) return;
      await renderView();
      if (state.activeOrganization === org && state.view === "configuration") showNotice(confirmation);
    } catch (failure) {
      if (isCurrent()) error.textContent = failure.message;
    } finally {
      if (isCurrent()) button.disabled = false;
    }
  };
  const bind = (form, operation, confirmation) => {
    form?.addEventListener("submit", (event) => {
      event.preventDefault();
      const data = new FormData(form);
      void save(form.querySelector("button"), form.querySelector(".form-error"), () => operation(data), confirmation);
    });
  };
  const write = (path, method, data) => api(path, { method, body: JSON.stringify(data) });

  root.querySelector("#ai-config-bot")?.addEventListener("change", (event) => {
    state.configurationBot = event.target.value;
    state.configurationSourcesPage = 1;
    void renderView();
  });
  bind(root.querySelector("#ai-model-form"), (data) => write(botPath + "/ai-model", "PATCH", {
    model: data.get("model") || null,
    expected_model: model || null,
  }), "Modelo guardado.");
  bind(root.querySelector("#ai-profile-form"), (data) => write(botPath + "/business-configuration", "PATCH", {
    business_name: data.get("business_name").trim(),
    description: data.get("description").trim(),
    service_instructions: data.get("service_instructions").trim(),
  }), "Perfil guardado.");
  const messagesForm = root.querySelector("#ai-messages-form");
  messagesForm?.querySelector("#ai-messages-template").addEventListener("change", (event) => {
    const template = window.LuriSetup.TEMPLATES[event.target.value];
    if (!template) return;
    const fields = ["opening_reply", "follow_up_1", "follow_up_2"].map((name) => messagesForm.elements[name]);
    if (fields.some((field) => field.value.trim()) && !window.confirm("Esto reemplaza los textos que ya escribiste. ¿Continuar?")) {
      event.target.value = "";
      return;
    }
    [template.opening, ...template.follow_ups].forEach((text, index) => { fields[index].value = text; });
  });
  bind(messagesForm, (data) => write(botPath + "/ai-messages", "PATCH", {
    opening_reply: data.get("opening_reply").trim() || null,
    follow_up_replies: [data.get("follow_up_1"), data.get("follow_up_2")].map((t) => t.trim()).filter(Boolean),
    required_needs: data.getAll("required_needs"),
    expected: JSON.parse(messagesForm.dataset.expected),
  }), "Mensajes guardados.");
  const creditsPath = "/organizations/" + encodeURIComponent(org) + "/credits";
  bind(root.querySelector("#credit-plan-form"), (data) => write(creditsPath + "/plan", "PUT", {
    package_name: data.get("package_name").trim(),
    monthly_credits: Number(data.get("monthly_credits")),
    weekly_credits: Number(data.get("weekly_credits")),
    overdraft_percent: Number(data.get("overdraft_percent")),
  }), "Paquete guardado.");
  bind(root.querySelector("#credit-grant-form"), (data) => write(creditsPath + "/ledger", "POST", {
    kind: "grant",
    credits: Number(data.get("credits")),
    note: data.get("note").trim(),
  }), "Recarga registrada.");
  const sourceFields = (data) => ({
    title: data.get("title").trim(),
    content: data.get("content").trim(),
  });
  bind(root.querySelector("#ai-source-form"), (data) => write(sourcesPath, "POST", sourceFields(data)), "Borrador de conocimiento guardado.");
  root.querySelectorAll("[data-ai-source-id]").forEach((form) => {
    const path = sourcesPath + "/" + encodeURIComponent(form.dataset.aiSourceId);
    bind(form, (data) => write(path, "PATCH", sourceFields(data)), "Fuente actualizada.");
  });
  const catalog = root.querySelector("#catalog-import");
  if (catalog) {
    const area = catalog.querySelector("textarea");
    const preview = catalog.querySelector("#catalog-preview");
    const error = catalog.querySelector("#catalog-error");
    let parsed = {rows: [], errors: []};
    catalog.querySelector("input[type=file]").addEventListener("change", async (event) => {
      const file = event.target.files[0];
      if (file) area.value = await file.text();
    });
    catalog.querySelector('[data-catalog="preview"]').addEventListener("click", () => {
      parsed = window.LuriCatalog.parse(area.value);
      error.textContent = parsed.errors.join(" ");
      preview.innerHTML = parsed.rows.length ? '<table class="catalog-table"><thead><tr><th>Servicio</th><th>Precio</th><th>Duración</th><th>Palabras clave</th></tr></thead><tbody>' +
        parsed.rows.map((r) => "<tr><td>" + escapeHtml(r.name) + "</td><td>" + escapeHtml(r.price) + "</td><td>" + escapeHtml(r.duration) + "</td><td>" + escapeHtml(r.keywords) + "</td></tr>").join("") +
        '</tbody></table>' + (state.permissions.includes("knowledge.publish") ? '<label class="crm-check"><input type="checkbox" id="catalog-publish" checked> Publicar al crear (la IA podrá usarlos de inmediato)</label>' : '<p class="field-hint">Se crearán como borradores para que alguien con permiso los publique.</p>') +
        '<button type="button" class="primary-button compact-button" data-catalog="create">Crear ' + parsed.rows.length + ' servicios</button>' : "";
      preview.querySelector('[data-catalog="create"]')?.addEventListener("click", (event) => {
        const publish = Boolean(preview.querySelector("#catalog-publish")?.checked);
        void save(event.currentTarget, error, async () => {
          // Skip titles that already exist so a repeated paste does not duplicate.
          const existing = new Set();
          for (let page = 1; ; page++) {
            const result = await api(sourcesPath + "?page=" + page + "&page_size=100");
            (result.items || []).forEach((item) => existing.add(item.title.trim().toLowerCase()));
            if ((result.items || []).length < 100) break;
          }
          for (const row of parsed.rows) {
            if (existing.has(row.name.trim().toLowerCase())) continue;
            const created = await write(sourcesPath, "POST", window.LuriCatalog.toEntry(row));
            const id = created.knowledge_entry?.id;
            if (publish && id) await api(sourcesPath + "/" + encodeURIComponent(id) + "/publish", { method: "POST" });
          }
        }, publish ? "Catálogo cargado y publicado." : "Catálogo cargado como borrador.");
      });
    });
  }
  root.querySelectorAll("[data-ai-publish]").forEach((button) => button.addEventListener("click", () => {
    const path = sourcesPath + "/" + encodeURIComponent(button.dataset.aiPublish) + "/publish";
    void save(button, root.querySelector("#ai-publish-error"), () => api(path, { method: "POST" }), "Fuente publicada.");
  }));
  root.querySelectorAll("[data-ai-page]").forEach((button) => button.addEventListener("click", () => {
    state.configurationBot = bot;
    state.configurationSourcesPage = Number(button.dataset.aiPage);
    void renderView();
  }));
}

// Lets other portal modules (CRM) jump to one conversation in the inbox.
window.LuriPortal = {
  go(view, conversationId = null) {
    state.view = view;
    document.querySelectorAll(".nav-item").forEach((item) => item.classList.toggle("active", item.dataset.view === state.view));
    void renderView(conversationId);
  },
  openConversation(id) {
    this.go("conversations", id);
  },
};

let renderGeneration = 0;
async function renderView(initialConversation = null) {
  const ticket = ++renderGeneration;
  window.LuriCRM.close();
  window.LuriConversations.reset();
  const organizationId = state.activeOrganization;
  if (!organizationId) return;
  clearNotice();
  content.innerHTML = '<p class="loading">Cargando información…</p>';
  const renderers = {
    overview: () => renderOverview(organizationId),
    conversations: () => renderConversations(organizationId),
    contacts: () => renderContacts(organizationId),
    team: () => renderTeam(),
    configuration: () => renderConfiguration(organizationId),
    onboarding: () => window.LuriOnboarding.render(organizationId, {
      api, permissions: state.permissions, botId: state.configurationBot,
      go: (view) => window.LuriPortal.go(view), refresh: () => renderView(),
    }),
  };
  try {
    const markup = await renderers[state.view]();
    if (ticket !== renderGeneration || !state.token || state.activeOrganization !== organizationId) return;
    content.innerHTML = markup;
    if (state.view === "configuration") mountConfiguration();
    if (state.view === "overview") mountOverview(content);
    if (state.view === "onboarding") window.LuriOnboarding.mount(content);
    if (state.view === "contacts") window.LuriCRM.mount(content);
    if (state.view === "conversations") window.LuriConversations.mount(content, initialConversation);
  } catch (error) {
    if (ticket !== renderGeneration || !state.token) return;
    content.innerHTML = '<p class="empty">No se pudo cargar esta vista. Vuelve a seleccionar la sección para reintentar.</p>';
    showNotice(error.message || "Ocurrió un error inesperado.");
  }
}

document.querySelector("#login-form").addEventListener("submit", login);
document.querySelector("#logout").addEventListener("click", signOut);
createOrganizationButton.addEventListener("click", openOrganizationModal);
document.querySelector("#close-organization-modal").addEventListener("click", closeOrganizationModal);
document.querySelector("#cancel-organization").addEventListener("click", closeOrganizationModal);
document.querySelector("#new-organization-name").addEventListener("input", (event) => {
  const slug = document.querySelector("#new-organization-slug");
  if (!slug.value) slug.value = slugify(event.target.value);
});
organizationForm.addEventListener("submit", createOrganization);
picker.addEventListener("change", async (event) => {
  window.LuriCRM.reset();
  window.LuriOnboarding.reset();
  state.activeOrganization = event.target.value;
  sessionStorage.setItem(organizationKey, state.activeOrganization);
  renderOrganizationPicker();
  await renderView();
});
document.querySelectorAll(".nav-item").forEach((button) => button.addEventListener("click", async () => {
  state.view = button.dataset.view;
  document.querySelectorAll(".nav-item").forEach((item) => item.classList.toggle("active", item === button));
  await renderView();
}));

if (state.token) {
  startWorkspace().catch((error) => {
    signOut();
    document.querySelector("#login-error").textContent = error.message;
  });
}
