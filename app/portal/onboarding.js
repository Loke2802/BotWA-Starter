/* "Cuestionario de alta": seven short steps that fill the business profile, the
   qualification questions and the fixed messages through the existing API. */
(function (root) {
  const DAYS = [["monday", "Lunes"], ["tuesday", "Martes"], ["wednesday", "Miércoles"], ["thursday", "Jueves"], ["friday", "Viernes"], ["saturday", "Sábado"], ["sunday", "Domingo"]];
  const STYLE_START = "[Forma de hablar]";
  const STYLE_END = "[/Forma de hablar]";

  // Mirror ai_questions_snapshot / ai_messages_snapshot on the server (optimistic checks).
  function questionsSnapshot(ai) {
    const needs = Array.isArray(ai.needs) ? ai.needs : [];
    return {questions: needs.map((n) => ({key: n.key, question: n.question, required: Boolean(n.required)})), adviser_name: ai.handoff_adviser_name ?? null};
  }
  function messagesSnapshot(ai) {
    const needs = Array.isArray(ai.needs) ? ai.needs : [];
    return {opening_reply: ai.opening_reply ?? null, follow_up_replies: ai.follow_up_replies || [], required_needs: needs.filter((n) => n.required).map((n) => String(n.key)).sort()};
  }

  const list = (text) => String(text || "").split(/[\n,]/).map((item) => item.trim()).filter(Boolean);
  const bullets = (items) => items.map((item) => "- " + item).join("\n");

  // The questionnaire owns one marked block inside the service instructions; the rest stays.
  function mergeStyle(instructions, answers) {
    const base = stripStyle(instructions);
    const lines = [
      STYLE_START,
      answers.formal ? "Trata al cliente de usted." : "Trata al cliente de tú.",
      answers.emojis ? "Puedes usar algún emoji, con moderación." : "No uses emojis.",
    ];
    if (splitLines(answers.examples).length) lines.push("Respuestas que le gustan al negocio (imita su tono):", bullets(splitLines(answers.examples)));
    if (splitLines(answers.never).length) lines.push("Nunca digas ni prometas:", bullets(splitLines(answers.never)));
    lines.push(STYLE_END);
    return (base ? base + "\n\n" : "") + lines.join("\n");
  }
  function splitLines(text) { return String(text || "").split("\n").map((item) => item.trim()).filter(Boolean); }
  function stripStyle(instructions) {
    const text = String(instructions || "");
    const start = text.indexOf(STYLE_START);
    const end = text.indexOf(STYLE_END);
    if (start < 0 || end < start) return text.trim();
    return (text.slice(0, start) + text.slice(end + STYLE_END.length)).trim();
  }
  function parseStyle(instructions) {
    const text = String(instructions || "");
    const start = text.indexOf(STYLE_START);
    const end = text.indexOf(STYLE_END);
    if (start < 0 || end < start) return null;
    const block = text.slice(start, end);
    const section = (title) => {
      const at = block.indexOf(title);
      if (at < 0) return "";
      const lines = block.slice(at + title.length).split("\n").slice(1);
      const stop = lines.findIndex((line) => !line.startsWith("- "));
      return lines.slice(0, stop < 0 ? lines.length : stop).map((line) => line.slice(2)).join("\n");
    };
    return {formal: block.includes("de usted"), emojis: !block.includes("No uses emojis"), examples: section("Respuestas que le gustan al negocio (imita su tono):"), never: section("Nunca digas ni prometas:")};
  }

  // Which of the seven steps already have data; "whatsapp" is the Luri team's.
  function stepsDone({profile, ai, knowledge, channels}) {
    const hours = profile?.business_hours || {};
    return {
      business: Boolean(profile?.address && DAYS.some(([day]) => hours[day]?.enabled)),
      catalog: (knowledge || 0) > 0,
      style: parseStyle(profile?.service_instructions) !== null,
      questions: (ai.needs || []).some((n) => n.required),
      handoff: Boolean(profile?.handoff_enabled),
      messages: Boolean(ai.opening_reply),
      whatsapp: (channels || []).some((c) => c.status === "active"),
    };
  }

  // Questions to show: the bot's own first (checked), then the chosen template's others.
  function questionRows(ai, template) {
    const own = (ai.needs || []).map((n) => ({key: n.key, question: n.question, required: Boolean(n.required), checked: true}));
    const keys = new Set(own.map((n) => n.key));
    const suggested = (template?.questions || []).filter((q) => !keys.has(q.key)).map((q) => ({key: q.key, question: q.question, required: false, checked: false}));
    return own.concat(suggested);
  }

  // Meta's Embedded Signup popup posts its result from a facebook.com page.
  function isMetaOrigin(origin) {
    try {
      const url = new URL(origin);
      return url.protocol === "https:" && (url.hostname === "facebook.com" || url.hostname.endsWith(".facebook.com"));
    } catch { return false; }
  }
  // Accepts session info v4 (waba_id) and v5 (messaging_account_ids, is_on_biz_app).
  function signupSession(raw) {
    let message = raw;
    if (typeof raw === "string") { try { message = JSON.parse(raw); } catch { return null; } }
    if (!message || message.type !== "WA_EMBEDDED_SIGNUP") return null;
    const data = message.data || {};
    return {
      event: String(message.event || ""),
      waba_id: data.waba_id || (Array.isArray(data.messaging_account_ids) ? data.messaging_account_ids[0] : null) || null,
      phone_number_id: data.phone_number_id || null,
      coexistence: message.event === "FINISH_WHATSAPP_BUSINESS_APP_ONBOARDING" || data.is_on_biz_app === true,
      error: data.error_message || null,
    };
  }
  function signupPayload(code, session, pin) {
    if (!session || session.event === "CANCEL") throw new Error("Cerraste la ventana de Meta antes de terminar. Vuelve a pulsar «Conectar mi WhatsApp».");
    if (session.event === "ERROR") throw new Error("Meta mostró un error: " + (session.error || "inténtalo de nuevo") + ".");
    if (!code || !session.waba_id) throw new Error("Meta no terminó la conexión. Vuelve a pulsar «Conectar mi WhatsApp».");
    const body = {code, whatsapp_business_account_id: String(session.waba_id), coexistence: session.coexistence};
    if (session.phone_number_id) body.phone_number_id = String(session.phone_number_id);
    if (!session.coexistence) {
      if (!/^[0-9]{6}$/.test(pin || "")) throw new Error("Meta conectó un número nuevo: elige «Es un número nuevo», escribe un PIN de 6 dígitos y vuelve a conectar.");
      body.pin = pin;
    }
    return body;
  }

  const pure = {DAYS, questionsSnapshot, messagesSnapshot, mergeStyle, stripStyle, parseStyle, stepsDone, questionRows, list, isMetaOrigin, signupSession, signupPayload};
  if (typeof module !== "undefined" && module.exports) {
    module.exports = pure;
    return;
  }

  const STEPS = [
    ["business", "Tu negocio"], ["catalog", "Qué vendes"], ["style", "Cómo hablas"], ["questions", "Qué debe averiguar Luri"],
    ["handoff", "Cuándo te lo pasa"], ["messages", "Mensajes fijos"], ["whatsapp", "WhatsApp"],
  ];
  const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#039;"})[c]);
  let ctx = null;
  let current = null;
  // Kept across redraws of the questions step until it is saved.
  let template = "";
  let custom = [];

  async function render(org, deps) {
    const safe = (path) => deps.api(path).catch((error) => ({error: error.message}));
    const bots = ((await safe("/bots")).bots || []).filter((bot) => bot.organization_id === org);
    const bot = bots.find((item) => item.id === deps.botId) || bots[0];
    const head = '<div class="view-heading"><div><h3>Cuestionario de alta</h3><p class="muted">Contesta unas preguntas y Luri queda listo para atender a tus clientes. Cada paso se guarda solo.</p></div></div>';
    if (!bot) return head + '<p class="empty">Esta empresa aún no tiene un asistente. El equipo de Luri lo crea primero.</p>';
    const botPath = "/bots/" + encodeURIComponent(bot.id);
    const orgBotPath = "/organizations/" + encodeURIComponent(org) + botPath;
    const [profileResult, templatesResult, knowledge, channels, signup] = await Promise.all([
      safe(botPath + "/business-configuration"),
      safe("/ai-question-templates"),
      safe(orgBotPath + "/knowledge?page=1&page_size=1"),
      safe(orgBotPath + "/whatsapp-configurations?page=1&page_size=20"),
      safe("/whatsapp/embedded-signup/settings"),
    ]);
    ctx = {org, deps, bot, botPath, orgBotPath, profile: profileResult.business_configuration || null, templates: templatesResult.templates || {}, knowledge: knowledge.total || 0,
      channels: channels.items || [], signup: signup.enabled ? signup : null};
    const done = stepsDone({profile: ctx.profile, ai: ai(), knowledge: ctx.knowledge, channels: ctx.channels});
    if (current === null) current = Math.max(0, STEPS.findIndex(([key]) => !done[key]));
    return head + body(done);
  }

  const ai = () => ctx.bot.settings?.generative_ai || {};
  const can = (permission) => ctx.deps.permissions.includes(permission);

  function body(done) {
    const [key, label] = STEPS[current];
    const percent = Math.round(STEPS.filter(([k]) => done[k]).length / STEPS.length * 100);
    return '<article class="panel onboarding-panel">' +
      '<div class="onboarding-top"><span>Paso ' + (current + 1) + " de " + STEPS.length + "</span><span>" + percent + "% completado</span></div>" +
      '<div class="onboarding-bar" role="progressbar" aria-valuenow="' + percent + '" aria-valuemin="0" aria-valuemax="100"><span style="width:' + percent + '%"></span></div>' +
      '<ol class="onboarding-steps">' + STEPS.map(([k, name], index) => '<li><button type="button" class="' + (index === current ? "current" : done[k] ? "done" : "") + '" data-onboarding-step="' + index + '">' +
        (done[k] ? "✓ " : "") + esc(name) + "</button></li>").join("") + "</ol>" +
      '<form id="onboarding-form" data-step="' + key + '"><h4>' + esc(title(key)) + "</h4>" + fields(key) +
      '<p class="form-error" role="alert"></p><div class="onboarding-actions">' +
      (current ? '<button type="button" class="text-button" data-onboarding-back>← Atrás</button>' : "<span></span>") +
      '<button class="primary-button compact-button">' + (key === "whatsapp" ? "Terminar" : "Guardar y seguir →") + "</button></div></form></article>";
  }

  function title(key) {
    return {
      business: "Cuéntanos de tu negocio", catalog: "¿Qué vendes?", style: "¿Cómo le hablas a tus clientes?",
      questions: "¿Qué debe averiguar Luri antes de pasarte al cliente?", handoff: "¿Cuándo te pasa Luri al cliente?",
      messages: "Mensajes fijos", whatsapp: "Tu WhatsApp",
    }[key];
  }

  const noProfile = '<p class="empty">El equipo de Luri crea primero tu perfil del negocio. Mientras tanto puedes avanzar con las preguntas y los mensajes.</p>';

  function fields(key) {
    const p = ctx.profile;
    if (key === "business") {
      if (!p) return noProfile;
      const hours = p.business_hours || {};
      return '<label>Nombre comercial<input name="business_name" required maxlength="200" value="' + esc(p.business_name) + '"></label>' +
        '<label>¿A qué se dedica tu negocio?<textarea name="description" required maxlength="1000" rows="3">' + esc(p.description) + "</textarea></label>" +
        '<label>Dirección o ciudad<input name="address" maxlength="500" value="' + esc(p.address || "") + '"></label>' +
        '<label>Medios de pago (separados por comas)<input name="payment_methods" required value="' + esc((p.payment_methods || []).join(", ")) + '" placeholder="Yape, Plin, transferencia"></label>' +
        "<fieldset><legend>Horario de atención</legend>" + DAYS.map(([day, name]) => {
          const h = hours[day] || {};
          return '<div class="onboarding-day"><label class="crm-check"><input type="checkbox" name="open_' + day + '"' + (h.enabled ? " checked" : "") + "> " + name + "</label>" +
            '<input type="time" name="from_' + day + '" aria-label="' + name + ' desde" value="' + esc(h.open_time || "09:00") + '">' +
            '<input type="time" name="to_' + day + '" aria-label="' + name + ' hasta" value="' + esc(h.close_time || "18:00") + '"></div>';
        }).join("") + "</fieldset>";
    }
    if (key === "catalog") {
      return "<p>" + (ctx.knowledge ? "Ya tienes " + ctx.knowledge + " ficha" + (ctx.knowledge === 1 ? "" : "s") + " de información para Luri." : "Todavía no cargas tu lista de servicios o productos.") + "</p>" +
        '<p class="field-hint">Copia tu lista desde Excel o Google Sheets (servicio, precio, duración y cómo lo piden tus clientes) y pégala en Configuración.</p>' +
        '<button type="button" class="secondary-button compact-button" data-onboarding-go="configuration">Ir a cargar mi catálogo</button>';
    }
    if (key === "style") {
      if (!p) return noProfile;
      const s = parseStyle(p.service_instructions) || {formal: false, emojis: true, examples: "", never: ""};
      return '<fieldset><legend>Trato</legend><label class="crm-check"><input type="radio" name="formal" value="no"' + (s.formal ? "" : " checked") + "> De tú</label>" +
        '<label class="crm-check"><input type="radio" name="formal" value="yes"' + (s.formal ? " checked" : "") + "> De usted</label></fieldset>" +
        '<label class="crm-check"><input type="checkbox" name="emojis"' + (s.emojis ? " checked" : "") + "> Puede usar algún emoji</label>" +
        '<label>2 o 3 respuestas tuyas que te gusten (una por línea)<textarea name="examples" rows="4" maxlength="1500">' + esc(s.examples) + "</textarea></label>" +
        '<label>Lo que Luri nunca debe decir o prometer (una cosa por línea)<textarea name="never" rows="3" maxlength="1000" placeholder="Descuentos que no estén en la lista">' + esc(s.never) + "</textarea></label>";
    }
    if (key === "questions") {
      const options = Object.entries(ctx.templates).map(([k, t]) => '<option value="' + esc(k) + '"' + (k === template ? " selected" : "") + ">" + esc(t.label) + "</option>").join("");
      const rows = questionRows(ai(), ctx.templates[template]).concat(custom);
      return '<label>Tu rubro<select id="onboarding-template"><option value="">Elige tu rubro para ver preguntas sugeridas…</option>' + options + "</select></label>" +
        '<div class="onboarding-questions"><div class="onboarding-qhead"><span>Pregunta</span><span>Obligatoria</span></div>' +
        (rows.length ? rows.map((row, index) => '<div class="onboarding-q"><label class="crm-check"><input type="checkbox" name="use_' + index + '"' + (row.checked ? " checked" : "") + "> " + esc(row.question) + "</label>" +
          '<input type="checkbox" name="req_' + index + '" aria-label="Obligatoria"' + (row.required ? " checked" : "") + "></div>").join("") : '<p class="empty">Elige tu rubro o agrega tus propias preguntas.</p>') + "</div>" +
        '<div class="onboarding-add"><input id="onboarding-custom" maxlength="200" placeholder="¿Tienes alguna alergia o condición?" aria-label="Pregunta propia"><button type="button" class="secondary-button compact-button" data-onboarding-add>+ Agregar</button></div>' +
        '<p class="field-hint">Luri marca al cliente como Calificado cuando responde todas las obligatorias y al menos la mitad de las preguntas.</p>' +
        '<label>¿Quién atiende cuando Luri te pasa al cliente? (nombre)<input name="adviser_name" maxlength="60" value="' + esc(ai().handoff_adviser_name || "") + '" placeholder="Angela"></label>';
    }
    if (key === "handoff") {
      if (!p) return noProfile;
      const words = (p.handoff_keywords || []).length ? p.handoff_keywords : ["asesor", "persona", "humano", "reclamo", "queja"];
      return '<label class="crm-check"><input type="checkbox" name="handoff_enabled"' + (p.handoff_enabled ? " checked" : "") + "> Pásame el cliente cuando pida hablar con una persona o se queje</label>" +
        '<label>Palabras que lo activan (separadas por comas)<input name="handoff_keywords" value="' + esc(words.join(", ")) + '"></label>' +
        '<label class="crm-check"><input type="checkbox" name="handoff_outside_business_hours"' + (p.handoff_outside_business_hours ? " checked" : "") + "> Avísame también fuera del horario de atención</label>" +
        '<label>Mensaje para el cliente al pasarlo (opcional)<textarea name="handoff_message" maxlength="1000" rows="2">' + esc(p.handoff_message || "") + "</textarea></label>";
    }
    if (key === "messages") {
      const m = messagesSnapshot(ai());
      return '<label>Textos sugeridos<select id="onboarding-messages-template"><option value="">Elige tu rubro para rellenar los textos…</option>' +
        Object.entries(root.LuriSetup.TEMPLATES).map(([k, t]) => '<option value="' + esc(k) + '">' + esc(t.label) + "</option>").join("") + "</select></label>" +
        '<label>Bienvenida (primer mensaje)<textarea name="opening_reply" maxlength="1000" rows="3">' + esc(m.opening_reply || "") + "</textarea></label>" +
        '<label>Seguimiento si no responde (a las 4 h)<textarea name="follow_up_1" maxlength="1000" rows="2">' + esc(m.follow_up_replies[0] || "") + "</textarea></label>" +
        '<label>Segundo seguimiento (a las 12 h)<textarea name="follow_up_2" maxlength="1000" rows="2">' + esc(m.follow_up_replies[1] || "") + "</textarea></label>" +
        (ai().whatsapp_ads_only ? "" : '<p class="field-hint">Los seguimientos solo se envían a quienes llegan desde anuncios; el equipo de Luri activa esa opción.</p>');
    }
    const appHint = '<p class="field-hint">Si sigues respondiendo desde la app WhatsApp Business del celular, Luri se pausa en esa conversación cuando tú respondes.</p>';
    const active = ctx.channels.filter((c) => c.status === "active");
    if (active.length) return "<p>✓ Tu WhatsApp está conectado: <strong>" + active.map((c) => esc(c.display_name)).join(", ") + "</strong>.</p>" + appHint;
    if (!ctx.signup) return "<p>Conectar tu número de WhatsApp con Meta lo hace el equipo de Luri, junto con el paquete de créditos y la activación de la IA.</p>" + appHint;
    if (!["whatsapp_config.create", "whatsapp_config.rotate_secrets", "whatsapp_config.activate"].every(can)) return '<p class="empty">Solo el dueño de la cuenta puede conectar el número de WhatsApp.</p>';
    return "<p>Conecta tu número en un par de minutos. Se abrirá una ventana de Meta: entra con tu Facebook, elige tu negocio y tu número.</p>" +
      '<fieldset><legend>Tu número</legend><label class="crm-check"><input type="radio" name="wa_mode" value="app" checked> Ya atiendo con la app WhatsApp Business en este número (recomendado: tus chats y la app siguen funcionando)</label>' +
      '<label class="crm-check"><input type="radio" name="wa_mode" value="new"> Es un número nuevo, sin WhatsApp</label></fieldset>' +
      '<label>PIN de 6 dígitos (solo número nuevo; guárdalo, Meta lo pide para proteger tu número)<input name="wa_pin" inputmode="numeric" maxlength="6" pattern="[0-9]{6}" autocomplete="off"></label>' +
      '<button type="button" class="primary-button compact-button" data-onboarding-connect>Conectar mi WhatsApp</button>' + appHint;
  }

  // Builds the request for the current step; null means "nothing to save, just move on".
  function request(key, form) {
    const data = new FormData(form);
    const p = ctx.profile;
    if (key === "business" && p) {
      const payment = list(data.get("payment_methods"));
      if (!payment.length) throw new Error("Escribe al menos un medio de pago.");
      const hours = Object.fromEntries(DAYS.map(([day]) => {
        const enabled = data.get("open_" + day) === "on";
        return [day, enabled ? {enabled, open_time: data.get("from_" + day), close_time: data.get("to_" + day)} : {enabled: false, open_time: null, close_time: null}];
      }));
      return [ctx.botPath + "/business-configuration", "PATCH", {business_name: data.get("business_name"), description: data.get("description"), address: String(data.get("address") || "").trim() || null, payment_methods: payment, business_hours: hours}];
    }
    if (key === "style" && p) {
      const text = mergeStyle(p.service_instructions, {formal: data.get("formal") === "yes", emojis: data.get("emojis") === "on", examples: data.get("examples"), never: data.get("never")});
      if (text.length > 4000) throw new Error("Las instrucciones quedan muy largas (más de 4000 caracteres). Acorta los ejemplos.");
      return [ctx.botPath + "/business-configuration", "PATCH", {service_instructions: text}];
    }
    if (key === "questions") {
      const rows = questionRows(ai(), ctx.templates[template]).concat(custom);
      const questions = rows.map((row, index) => ({row, use: data.get("use_" + index) === "on", required: data.get("req_" + index) === "on"}))
        .filter((item) => item.use).map(({row, required}) => (row.key ? {key: row.key, question: row.question, required} : {question: row.question, required}));
      return [ctx.botPath + "/ai-questions", "PUT", {questions, adviser_name: String(data.get("adviser_name") || "").trim() || null, expected: questionsSnapshot(ai())}];
    }
    if (key === "handoff" && p) {
      return [ctx.botPath + "/business-configuration", "PATCH", {handoff_enabled: data.get("handoff_enabled") === "on", handoff_keywords: list(data.get("handoff_keywords")).slice(0, 30),
        handoff_outside_business_hours: data.get("handoff_outside_business_hours") === "on", handoff_message: String(data.get("handoff_message") || "").trim() || null}];
    }
    if (key === "messages") {
      const m = messagesSnapshot(ai());
      return [ctx.botPath + "/ai-messages", "PATCH", {opening_reply: data.get("opening_reply"), follow_up_replies: [data.get("follow_up_1"), data.get("follow_up_2")].filter((t) => String(t || "").trim()),
        required_needs: m.required_needs, expected: m}];
    }
    return null;
  }

  function mount(content) {
    const form = content.querySelector("#onboarding-form");
    if (!form) return;
    const rerender = () => ctx.deps.refresh();
    content.querySelectorAll("[data-onboarding-step]").forEach((button) => button.addEventListener("click", () => { current = Number(button.dataset.onboardingStep); rerender(); }));
    content.querySelector("[data-onboarding-back]")?.addEventListener("click", () => { current = Math.max(0, current - 1); rerender(); });
    content.querySelectorAll("[data-onboarding-go]").forEach((button) => button.addEventListener("click", () => ctx.deps.go(button.dataset.onboardingGo)));
    content.querySelector("#onboarding-template")?.addEventListener("change", (event) => { template = event.target.value; rerender(); });
    content.querySelector("[data-onboarding-add]")?.addEventListener("click", () => {
      const input = content.querySelector("#onboarding-custom");
      const text = input.value.trim();
      if (!text) { form.querySelector(".form-error").textContent = "Escribe la pregunta antes de agregarla."; return; }
      // Appended in place so the boxes already ticked keep their state; indexes follow questionRows + custom.
      const index = questionRows(ai(), ctx.templates[template]).length + custom.length;
      custom.push({question: text, required: false, checked: true});
      const box = content.querySelector(".onboarding-questions");
      box.querySelector(".empty")?.remove();
      box.insertAdjacentHTML("beforeend", '<div class="onboarding-q"><label class="crm-check"><input type="checkbox" name="use_' + index + '" checked> ' + esc(text) + "</label>" +
        '<input type="checkbox" name="req_' + index + '" aria-label="Obligatoria"></div>');
      input.value = "";
      form.querySelector(".form-error").textContent = "";
    });
    content.querySelector("#onboarding-messages-template")?.addEventListener("change", (event) => {
      const t = root.LuriSetup.TEMPLATES[event.target.value];
      if (!t) return;
      const filled = ["opening_reply", "follow_up_1", "follow_up_2"].some((name) => form.elements[name].value.trim());
      if (filled && !root.confirm("¿Reemplazar los textos que ya escribiste por los sugeridos?")) { event.target.value = ""; return; }
      form.elements.opening_reply.value = t.opening;
      form.elements.follow_up_1.value = t.follow_ups[0] || "";
      form.elements.follow_up_2.value = t.follow_ups[1] || "";
    });
    content.querySelector("[data-onboarding-connect]")?.addEventListener("click", (event) => connectWhatsApp(form, event.currentTarget));
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const error = form.querySelector(".form-error");
      const button = form.querySelector(".primary-button");
      error.textContent = "";
      const key = form.dataset.step;
      try {
        const needed = ["business", "style", "handoff"].includes(key) ? "business_configuration.update" : ["questions", "messages"].includes(key) ? "bots.update" : null;
        if (needed && !can(needed)) {
          throw new Error("Tu usuario no puede cambiar esta parte. Pídeselo al dueño de la cuenta.");
        }
        const call = request(key, form);
        button.disabled = true;
        if (call) {
          const [path, method, payload] = call;
          await ctx.deps.api(path, {method, body: JSON.stringify(payload)});
        }
        if (key === "questions") custom = [];
        if (key === "whatsapp") { current = null; ctx.deps.go("overview"); return; }
        current = Math.min(STEPS.length - 1, current + 1);
        rerender();
      } catch (failure) {
        error.textContent = failure.message || "No se pudo guardar. Inténtalo de nuevo.";
        button.disabled = false;
      }
    });
  }

  let sdk = null;
  function loadSdk(appId, version) {
    if (sdk) return sdk;
    sdk = new Promise((resolve, reject) => {
      root.fbAsyncInit = () => { root.FB.init({appId, autoLogAppEvents: true, xfbml: false, version}); resolve(root.FB); };
      const script = document.createElement("script");
      script.src = "https://connect.facebook.net/es_LA/sdk.js";
      script.async = true;
      script.crossOrigin = "anonymous";
      script.onerror = () => { sdk = null; reject(new Error("No se pudo abrir Meta. Revisa tu conexión o desactiva el bloqueador de anuncios.")); };
      document.head.appendChild(script);
    });
    return sdk;
  }

  async function connectWhatsApp(form, button) {
    const error = form.querySelector(".form-error");
    error.textContent = "";
    const newNumber = form.elements.wa_mode.value === "new";
    const pin = String(form.elements.wa_pin.value || "").trim();
    if (newNumber && !/^[0-9]{6}$/.test(pin)) { error.textContent = "Escribe un PIN de 6 dígitos para tu número nuevo."; return; }
    button.disabled = true;
    let session = null;
    const listener = (event) => { if (isMetaOrigin(event.origin)) session = signupSession(event.data) || session; };
    root.addEventListener("message", listener);
    try {
      const FB = await loadSdk(ctx.signup.app_id, ctx.signup.graph_api_version);
      const extras = {setup: {}, sessionInfoVersion: "3"};
      if (!newNumber) extras.featureType = "whatsapp_business_app_onboarding";
      // FB.login wants a plain callback, so wrap it in a promise.
      const code = await new Promise((resolve) => FB.login((response) => resolve(response?.authResponse?.code || null),
        {config_id: ctx.signup.config_id, response_type: "code", override_default_response_type: true, extras}));
      // The session message can arrive just after the login callback.
      for (let i = 0; i < 20 && code && !session; i++) await new Promise((r) => setTimeout(r, 250));
      const body = signupPayload(code, session, pin);
      button.textContent = "Conectando…";
      await ctx.deps.api(ctx.orgBotPath + "/whatsapp-configurations/embedded-signup", {method: "POST", body: JSON.stringify(body)});
      ctx.deps.refresh();
    } catch (failure) {
      error.textContent = failure.message || "No se pudo conectar. Inténtalo de nuevo.";
      button.disabled = false;
      button.textContent = "Conectar mi WhatsApp";
    } finally {
      root.removeEventListener("message", listener);
    }
  }

  root.LuriOnboarding = {...pure, render, mount, reset() { current = null; ctx = null; template = ""; custom = []; }};
})(typeof window !== "undefined" ? window : globalThis);
