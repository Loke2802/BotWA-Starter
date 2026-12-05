/* Inicio: turns the dashboard, CRM and credits endpoints into what the owner needs to see. */
(function (root) {
  const ok = (result) => result && !result.error;

  function summarize({dashboard, crm, activity, credits}) {
    const kpis = [];
    if (ok(activity)) {
      const diff = activity.conversations - activity.previous;
      kpis.push({key: "new", label: "Conversaciones nuevas", value: activity.conversations,
        hint: diff === 0 ? "Igual que la semana anterior" : (diff > 0 ? "+" : "") + diff + " vs. semana anterior", trend: Math.sign(diff)});
      const share = activity.conversations ? Math.round(activity.luri_only / activity.conversations * 100) : 0;
      kpis.push({key: "luri", label: "Atendidas solo por Luri", value: activity.conversations ? share + "%" : "—",
        hint: activity.luri_only + " de " + activity.conversations + " sin ayuda de tu equipo"});
    }
    if (ok(crm)) kpis.push({key: "qualified", label: "Clientes calificados", value: crm.stages?.qualified ?? 0, hint: "Listos para recibir propuesta"});
    if (ok(credits)) {
      const week = credits.week;
      kpis.push({key: "credits", label: "Créditos usados", value: week.used,
        hint: week.allowance === null ? "Esta semana · " + week.responses + " respuestas" : "de " + week.allowance + " esta semana",
        percent: week.allowance ? Math.min(100, Math.round(week.used / week.allowance * 100)) : null});
    }

    const todo = [];
    const waiting = ok(dashboard) ? dashboard.handoffs?.pending || 0 : 0;
    if (waiting) todo.push({key: "handoffs", count: waiting, label: waiting === 1 ? "cliente espera respuesta de tu equipo" : "clientes esperan respuesta de tu equipo", view: "conversations"});
    if (ok(crm) && crm.follow_ups_due) todo.push({key: "due", count: crm.follow_ups_due, label: crm.follow_ups_due === 1 ? "seguimiento vencido" : "seguimientos vencidos", view: "contacts", filters: {due: true}});
    if (ok(crm) && crm.suggestions) todo.push({key: "suggestions", count: crm.suggestions, label: crm.suggestions === 1 ? "sugerencia de Luri por confirmar" : "sugerencias de Luri por confirmar", view: "contacts"});

    const funnel = ok(crm) ? [
      ["curious", "Curiosos", crm.stages?.curious || 0],
      ["interested", "Interesados", crm.stages?.interested || 0],
      ["qualified", "Calificados", crm.stages?.qualified || 0],
      ["proposal", "Propuesta enviada", crm.proposals || 0],
      ["customer", "Clientes", crm.customers || 0],
    ].map(([stage, label, count]) => ({stage, label, count})) : [];
    const days = ok(activity) ? activity.days : [];
    return {kpis, todo, funnel, days};
  }

  const api = {summarize};
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.LuriHome = api;
})(typeof window !== "undefined" ? window : globalThis);
