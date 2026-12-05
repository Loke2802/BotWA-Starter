/* "Pon en marcha a Luri": setup steps and suggested texts by business type. */
(function (root) {
  const TEMPLATES = {
    salon: {
      label: "Salón, spa o barbería",
      opening: "¡Hola! ¿Qué servicio te gustaría reservar? Si ya tienes un día y horario en mente (mañana o tarde), cuéntamelo también.",
      follow_ups: [
        "¿Seguimos con tu cita? Dime qué servicio quieres y qué día te acomoda, y le paso tus datos al equipo para que la confirme.",
        "Dejo tu consulta abierta por aquí. Cuando quieras retomarla, escríbeme el servicio y el día que prefieras.",
      ],
    },
    services: {
      label: "Agencia o servicios profesionales",
      opening: "¡Hola! Cuéntame un poco de tu negocio y qué te gustaría lograr, así te oriento con la opción que mejor te sirve.",
      follow_ups: [
        "¿Pudiste ver mi mensaje? Si me cuentas a qué se dedica tu negocio y qué buscas, te digo cómo podemos ayudarte.",
        "Dejo tu consulta abierta. Cuando quieras retomarla, escríbeme y seguimos desde aquí.",
      ],
    },
    store: {
      label: "Tienda o productos",
      opening: "¡Hola! ¿Qué producto estás buscando? Si tienes una talla, color o modelo en mente, cuéntamelo y te confirmo disponibilidad y precio.",
      follow_ups: [
        "¿Sigues interesado? Dime qué producto buscas y te paso el precio y las formas de entrega.",
        "Dejo tu consulta abierta. Cuando quieras retomarla, escríbeme el producto y te ayudo.",
      ],
    },
  };

  // owner "you" = the business does it in the portal; "luri" = the Luri team does it.
  function steps({onboarding, bot, credits}) {
    const status = Object.fromEntries((onboarding?.steps || []).map((s) => [s.code, s]));
    const ready = (code) => status[code]?.status === "ready" || status[code]?.status === "not_applicable";
    const ai = bot?.settings?.generative_ai || {};
    const list = [
      {key: "profile", label: "Perfil del negocio y forma de hablar", owner: "you", view: "configuration", done: ready("business_configuration")},
      {key: "catalog", label: "Catálogo de servicios publicado", owner: "you", view: "configuration", done: ready("knowledge")},
      {key: "messages", label: "Bienvenida y seguimientos", owner: "you", view: "configuration", done: Boolean(ai.opening_reply)},
      {key: "questions", label: "Preguntas obligatorias para calificar", owner: "you", view: "configuration", done: (ai.needs || []).some((n) => n.required)},
      {key: "team", label: "Dueño con acceso al portal", owner: "you", view: "team", done: ready("owner_ready")},
      {key: "whatsapp", label: "WhatsApp conectado", owner: "luri", done: ready("whatsapp")},
    ];
    // Without billing access the package step is not shown rather than shown as pending.
    if (credits && !credits.error) list.push({key: "credits", label: "Paquete de créditos asignado", owner: "luri", done: Boolean(credits.plan)});
    list.push({key: "ai", label: "IA activada", owner: "luri", done: Boolean(ai.enabled)});
    return list;
  }

  function progress(list) {
    const done = list.filter((step) => step.done).length;
    // The business' own pending steps come first: those are the ones they can act on.
    const pending = list.filter((step) => !step.done);
    const next = pending.find((step) => step.owner === "you") || pending[0] || null;
    return {done, total: list.length, left: list.length - done, percent: list.length ? Math.round(done / list.length * 100) : 100, next};
  }

  const api = {TEMPLATES, steps, progress};
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.LuriSetup = api;
})(typeof window !== "undefined" ? window : globalThis);
