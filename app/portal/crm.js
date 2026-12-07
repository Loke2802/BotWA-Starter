/* The CRM stores all records through the authenticated, tenant-scoped API. */
window.LuriCRM = (() => {
  const stages = {lead: "Prospecto (Luri decide la etapa)", proposal: "Propuesta enviada", customer: "Cliente", inactive: "Inactivo / perdido"};
  // Effective funnel: manual classification wins, plain leads take Luri's stage.
  const pipeline = {curious: "Curioso", interested: "Interesado", qualified: "Calificado", proposal: "Propuesta enviada", customer: "Cliente", inactive: "Inactivo"};
  const stageOf = item => item.classification !== "lead" ? item.classification : (item.lead_stage || "curious");
  const services = {undecided: "Por definir", luri: "Luri", site: "Kalivur Site", marketing: "Marketing", other: "Otro"};
  const esc = value => String(value ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#039;"})[c]);
  const date = value => value ? new Intl.DateTimeFormat("es-PE", {dateStyle:"medium", timeStyle:"short"}).format(new Date(value)) : "Sin programar";
  // PRD-026: why Luri did not send a follow-up, in the owner's words.
  const reasons = {
    CRM_CUSTOMER_REPLIED: "El cliente escribió después de programarlo. Revisa la conversación.",
    CRM_TEMPLATE_MISSING: "Pasaron más de 24 h desde su último mensaje y tu línea no tiene plantilla de seguimiento.",
    CRM_DO_NOT_CONTACT: "El contacto pidió no recibir mensajes.",
    CRM_CONTACT_INACTIVE: "El contacto está archivado o inactivo.",
    CRM_LINE_CHANGED: "El contacto escribió por otra línea. Vuelve a programarlo.",
    CRM_LINE_UNAVAILABLE: "La línea de WhatsApp no está activa.",
    CRM_FOLLOW_UP_REPLACED: "Se reemplazó por una programación nueva.",
    DELIVERY_UNKNOWN: "No sabemos si WhatsApp lo entregó. Revisa la conversación antes de reintentar.",
    RECIPIENT_NOT_ALLOWED: "Este número no está habilitado para envíos en este entorno.",
  };
  const reasonText = code => reasons[code] || "WhatsApp no aceptó el envío. Revisa la plantilla y la línea.";
  function followUpLabel(item) {
    if (item.follow_up_mode !== "whatsapp") return "";
    if (item.follow_up_status === "scheduled") return " · Luri lo enviará";
    if (item.follow_up_status === "sent") return " · Enviado por WhatsApp";
    if (item.follow_up_status === "cancelled" || item.follow_up_status === "failed") return " · No se envió";
    return " · Envío por WhatsApp";
  }
  let context, generation = 0, dialog;
  const DEFAULTS = {stage:"", status:"active", due:false, suggested:false, failed:false, page:1};
  let filters = {...DEFAULTS};
  function close() { generation++; if (dialog) {dialog.close(); dialog.remove(); dialog = null;} }
  function reset() { close(); filters = {...DEFAULTS}; }
  function preset(partial) { filters = {...DEFAULTS, ...partial}; }
  function options(values, selected) { return Object.entries(values).map(([key, value]) => `<option value="${esc(key)}" ${key === selected ? "selected" : ""}>${esc(value)}</option>`).join(""); }
  async function render(org, api, refresh, permissions = []) {
    close();
    const ticket = generation;
    const base = `/organizations/${org}/crm`;
    const query = new URLSearchParams({status:filters.status, page:String(filters.page), page_size:"20", due:String(filters.due)});
    if (filters.stage) query.set("stage", filters.stage);
    if (filters.suggested) query.set("suggested", "true");
    if (filters.failed) query.set("failed", "true");
    const [summary, result, assignees, lines] = await Promise.all([api(`${base}/summary`), api(`${base}/customers?${query}`), api(`${base}/assignees`), loadLines(org, api, permissions)]);
    if (ticket !== generation) return "";
    context = {org, base, api, refresh, summary, assignees, result, lines};
    const names = Object.fromEntries(assignees.map(x=>[x.id,x.name]));
    return `<div class="view-heading"><div><p class="eyebrow">RELACIONES QUE CRECEN</p><h3>Clientes y oportunidades</h3><p class="muted">Toda la información de tus contactos, en un solo lugar.</p></div>${summary.can_create ? '<button class="primary-button compact-button" data-crm="new">+ Nuevo contacto</button>' : ''}</div>
      <div class="metric-grid crm-metrics">
        ${[["curious",summary.stages.curious,"Saludaron o preguntaron algo general"],["interested",summary.stages.interested,"Dijeron qué buscan; faltan datos"],["qualified",summary.stages.qualified,"Listos para propuesta"],["proposal",summary.proposals,"Marcados por tu equipo"],["customer",summary.customers,"Relaciones comerciales activas"]].map(([key,count,hint])=>`<article class="metric-card stage-card"><span>${esc(pipeline[key])}</span><strong>${count ?? 0}</strong><small>${esc(hint)}</small><button class="crm-link" data-crm="stage" data-stage="${key}">Ver →</button></article>`).join('')}
        <article class="metric-card follow-up"><span>Seguimientos pendientes</span><strong>${summary.follow_ups_due}</strong><button class="crm-link" data-crm="due">Ver pendientes →</button></article>
        ${summary.follow_ups_failed ? `<article class="metric-card follow-up"><span>Seguimientos que no salieron</span><strong>${summary.follow_ups_failed}</strong><small>Ábrelos para ver el motivo</small><button class="crm-link" data-crm="failed">Ver cuáles →</button></article>` : ''}
        <article class="metric-card suggested"><span>Sugerencias de Luri</span><strong>${summary.suggestions ?? 0}</strong><small>Por confirmar con un clic</small><button class="crm-link" data-crm="suggested">Ver sugerencias →</button></article>
      </div>
      <article class="panel"><form id="crm-filters" class="crm-filters">
        <label>Etapa<select name="stage">${options({"":"Todas",...pipeline},filters.stage)}</select></label>
        <label>Mostrar<select name="status">${options({active:"Contactos activos",archived:"Archivados"},filters.status)}</select></label>
        <label class="crm-check"><input type="checkbox" name="due" ${filters.due?'checked':''}> Solo seguimientos pendientes</label>
        <label class="crm-check"><input type="checkbox" name="suggested" ${filters.suggested?'checked':''}> Solo con sugerencia de Luri</label>
        <label class="crm-check"><input type="checkbox" name="failed" ${filters.failed?'checked':''}> Solo seguimientos que no salieron</label>
        <button class="secondary-button">Aplicar filtros</button>
      </form><div class="crm-list-heading"><p>${result.total} contactos · Página ${result.page}</p><label>Buscar nombre en esta página<input id="crm-name-filter" type="search" placeholder="Escribe un nombre" maxlength="200"></label></div>
      <div class="crm-cards">${result.items.length ? result.items.map(item=>`<button class="crm-contact" data-crm="open" data-id="${esc(item.id)}" data-name="${esc(item.display_name || 'Sin nombre')}"><span class="crm-avatar" aria-hidden="true">${esc((item.display_name || '?').slice(0,1).toUpperCase())}</span><span class="crm-contact-main"><strong>${esc(item.display_name || 'Sin nombre')}</strong><span>${esc(services[item.service_interest] || item.service_interest)} · ${esc(item.channel_type)}</span><span>Responsable: ${esc(names[item.assigned_user_id] || 'Sin asignar')}</span></span><span class="crm-contact-meta"><span class="status ${esc(stageOf(item))}">${esc(pipeline[stageOf(item)])}</span>${item.lead_handed_off ? '<small>Derivado a tu equipo</small>' : ''}${item.lead_suggestion ? `<small class="crm-suggestion">Sugerencia: ${esc(pipeline[item.lead_suggestion])}</small>` : ''}${item.classification === "lead" && item.lead_reason ? `<small>${esc(item.lead_reason)}</small>` : ''}<span>Seguimiento: ${esc(date(item.next_follow_up_at))}${esc(followUpLabel(item))}</span>${item.do_not_contact ? '<small>No contactar</small>' : ''}<span class="crm-link">Abrir ficha →</span></span></button>`).join('') : '<div class="crm-empty"><h4>No hay contactos con estos filtros</h4><p>Prueba otra clasificación o registra tu primer contacto.</p></div>'}</div>
      <p id="crm-no-match" class="empty" hidden>No hay coincidencias en esta página.</p>
      <div class="crm-pagination"><button class="secondary-button" data-crm="previous" ${result.page<=1?'disabled':''}>← Anterior</button><span>${result.total ? (result.page-1)*20+1 : 0}–${Math.min(result.page*20,result.total)} de ${result.total}</span><button class="secondary-button" data-crm="next" ${!result.has_next?'disabled':''}>Siguiente →</button></div></article>
      ${lines.length ? templatePanel(lines) : ''}`;
  }
  async function loadLines(org, api, permissions) {
    // Only people who can change a WhatsApp line set its follow-up template.
    if (!permissions.includes("whatsapp_config.update") || !permissions.includes("bots.read")) return [];
    try {
      const result = await api("/bots");
      const lines = [];
      for (const bot of (result.bots || []).filter(b => b.organization_id === org)) {
        const page = await api(`/organizations/${org}/bots/${bot.id}/whatsapp-configurations?page=1&page_size=100`);
        for (const item of page.items || []) lines.push({...item, bot_id: bot.id});
      }
      return lines;
    } catch (_error) { return []; }
  }
  function templatePanel(lines) {
    return `<article class="panel" id="crm-template-panel"><h4>Plantilla para seguimientos por WhatsApp</h4>
      <p class="muted">WhatsApp solo permite texto libre si el cliente escribió en las últimas 24 h. Después, Luri envía una plantilla aprobada por Meta. Créala en el Administrador de WhatsApp de Meta con dos variables: {{1}} nombre del cliente y {{2}} tu mensaje. Ejemplo: «Hola {{1}}, te escribimos para dar seguimiento: {{2}}». Cada mensaje enviado tiene costo de Meta.</p>
      ${lines.map(line => `<form class="crm-template-form form-grid" data-line="${esc(line.id)}" data-bot="${esc(line.bot_id)}">
        <p class="full-width"><strong>${esc(line.display_name)}</strong></p>
        <label>Nombre de la plantilla<input name="name" value="${esc(line.follow_up_template_name || '')}" pattern="[a-z0-9_]{1,128}" maxlength="128" placeholder="seguimiento_crm"></label>
        <label>Idioma<input name="language" value="${esc(line.follow_up_template_language || '')}" pattern="[a-z]{2,3}(_[A-Z]{2})?" maxlength="10" placeholder="es"></label>
        <p class="form-error full-width" role="alert"></p>
        <div class="modal-actions full-width"><button class="secondary-button">Guardar plantilla</button></div>
      </form>`).join('')}</article>`;
  }
  function mount(root) {
    root.querySelectorAll('.crm-template-form').forEach(form => form.addEventListener('submit', async event => {
      event.preventDefault();
      const f = new FormData(form), name = f.get('name').trim(), language = f.get('language').trim();
      const error = form.querySelector('.form-error'); error.textContent = '';
      if (Boolean(name) !== Boolean(language)) { error.textContent = 'Escribe el nombre y el idioma, o deja ambos vacíos para quitarla.'; return; }
      const button = form.querySelector('button'); button.disabled = true;
      try {
        await context.api(`/organizations/${context.org}/bots/${form.dataset.bot}/whatsapp-configurations/${form.dataset.line}`, {method:'PATCH', body:JSON.stringify({follow_up_template_name:name || null, follow_up_template_language:language || null})});
        const notice = document.querySelector('#portal-notice'); notice.textContent = 'Plantilla guardada.'; notice.hidden = false;
      } catch (failure) { error.textContent = failure.message; }
      finally { button.disabled = false; }
    }));
    root.querySelector('#crm-filters')?.addEventListener('submit', event=>{
      event.preventDefault(); const f = new FormData(event.currentTarget);
      filters={...DEFAULTS,stage:f.get('stage'),status:f.get('status'),due:f.has('due'),suggested:f.has('suggested'),failed:f.has('failed')};context.refresh();
    });
    root.querySelector('#crm-name-filter')?.addEventListener('input', event=>{
      let matches=0; const term=event.target.value.toLocaleLowerCase('es').trim();
      root.querySelectorAll('.crm-contact').forEach(card=>{card.hidden=!card.dataset.name.toLocaleLowerCase('es').includes(term);if(!card.hidden)matches++;});
      root.querySelector('#crm-no-match').hidden=matches>0 || !context.result.items.length;
    });
    root.querySelectorAll('[data-crm]').forEach(button=>button.addEventListener('click',async()=>{
      const action=button.dataset.crm;
      if(action==='previous'||action==='next'){filters.page+=action==='next'?1:-1;return context.refresh();}
      if(action==='due'){filters={...DEFAULTS,due:true};return context.refresh();}
      if(action==='suggested'){filters={...DEFAULTS,suggested:true};return context.refresh();}
      if(action==='failed'){filters={...DEFAULTS,failed:true};return context.refresh();}
      if(action==='stage'){filters={...DEFAULTS,stage:button.dataset.stage};return context.refresh();}
      button.disabled=true;
      try { await open(button.dataset.id || null); }
      catch(error){ const notice=document.querySelector('#portal-notice');notice.textContent=error.message;notice.hidden=false; }
      finally {button.disabled=false;}
    }));
  }
  function followUpFields(item) {
    const mode = item?.follow_up_mode || 'reminder';
    const status = item?.follow_up_mode === 'whatsapp' && item.follow_up_status ? ({
      scheduled: 'Programado: Luri lo enviará entre 8:00 y 21:00.',
      sent: 'Enviado por WhatsApp. Lo verás en la conversación.',
      cancelled: `No se envió. ${reasonText(item.follow_up_reason)}`,
      failed: `No se envió. ${reasonText(item.follow_up_reason)}`,
    })[item.follow_up_status] : '';
    const notes = [];
    if (item && !item.follow_up_line_ready) notes.push('Este contacto aún no le escribió a tu línea de WhatsApp, así que solo puedes usar «Solo recordarme».');
    else if (item && !item.follow_up_template_ready) notes.push('Tu línea no tiene plantilla de seguimiento: Luri solo podrá enviarlo si el cliente escribió en las últimas 24 h.');
    return `<fieldset class="full-width crm-follow-up"><legend>¿Qué hacemos en esa fecha?</legend>
      <label>Seguimiento<select name="follow_up_mode">${options({reminder:'Solo recordarme', whatsapp:'Enviar por WhatsApp automáticamente'}, mode)}</select></label>
      <label class="full-width" data-follow-up-text ${mode === 'whatsapp' ? '' : 'hidden'}>Mensaje que enviará Luri<textarea name="follow_up_message" rows="3" maxlength="1000" placeholder="Hola, ¿pudiste revisar la propuesta que te enviamos?">${esc(item?.follow_up_message || '')}</textarea><small>Se envía una sola vez, entre 8:00 y 21:00. No sale si el cliente te escribe antes, si pidió no recibir mensajes o si archivas el contacto. Cada envío tiene costo de Meta.</small></label>
      ${notes.map(n => `<p class="muted full-width">${esc(n)}</p>`).join('')}
      ${status ? `<p class="full-width" role="status"><strong>${esc(status)}</strong></p>` : ''}
      <label class="crm-check"><input type="checkbox" name="do_not_contact" ${item?.do_not_contact ? 'checked' : ''}> No contactar (pidió no recibir mensajes)</label>
    </fieldset>`;
  }
  async function open(id) {
    const current = context, ticket=generation;
    const item=id?await current.api(`${current.base}/customers/${id}`):null;
    if(ticket!==generation) return;
    const editable=item?item.can_edit:true;
    const sensitive=item?item.can_read_sensitive:true;
    dialog=document.createElement('dialog');dialog.className='crm-dialog';dialog.setAttribute('aria-labelledby','crm-title');
    const localDate=item?.next_follow_up_at ? new Date(new Date(item.next_follow_up_at).getTime()-new Date(item.next_follow_up_at).getTimezoneOffset()*60000).toISOString().slice(0,16) : '';
    dialog.innerHTML=`<div class="modal-heading"><div><p class="eyebrow">${id?'FICHA DEL CONTACTO':'CRECE TU CARTERA'}</p><h3 id="crm-title">${id?esc(item.display_name || 'Contacto'):'Nuevo contacto'}</h3></div><button type="button" class="icon-button" id="crm-close" aria-label="Cerrar ficha">×</button></div>
      <p class="muted">${id?'Consulta y organiza la relación con este contacto.':'Empieza con su nombre y WhatsApp. Podrás completar la ficha después.'}</p>
      ${item?.conversation_id ? '<p><button type="button" class="secondary-button" id="crm-open-conversation">Ver conversación →</button></p>' : ''}
      ${item?.lead_stage ? `<section class="panel lead-insight"><h4>Lo que Luri averiguó · ${esc(pipeline[item.lead_stage])}</h4><p class="muted">${esc(item.lead_reason)}${item.lead_handed_off ? ' Ya fue derivado a tu equipo.' : ''}</p>${item.lead_needs.length ? `<dl>${item.lead_needs.map(n=>`<dt>${esc(n.label)}</dt><dd>${esc(n.value)}</dd>`).join('')}</dl>` : (sensitive ? '' : '<p class="muted">Tu rol no permite ver lo que dijo el contacto.</p>')}${item.lead_missing.length ? `<p><strong>Falta preguntar:</strong> ${esc(item.lead_missing.join(', '))}</p>` : ''}${item.classification !== 'lead' ? '<p class="muted">Tu clasificación manual manda sobre la etapa de Luri.</p>' : ''}</section>` : ''}
      ${item?.lead_suggestion && editable ? `<section class="panel crm-suggestion-panel"><p><strong>Luri sugiere: ${esc(pipeline[item.lead_suggestion])}</strong></p><p class="muted">${esc(item.lead_suggestion_reason)} Confírmalo solo si es correcto.</p><button type="button" class="primary-button compact-button" id="crm-accept-suggestion">Confirmar ${esc(pipeline[item.lead_suggestion])}</button></section>` : ''}
      <form id="crm-edit"><fieldset ${!editable?'disabled':''}><div class="form-grid">
        <label>Nombre<input name="display_name" value="${esc(item?.display_name)}" minlength="2" maxlength="200" required></label>
        <label>WhatsApp ${id?'':'con código de país'}<input name="whatsapp" type="tel" value="${esc(item?.external_identifier ? '+'+item.external_identifier : '')}" ${id?'disabled': 'required pattern="\\+[1-9][0-9]{7,14}"'} placeholder="${id&&!sensitive?'Restringido por tu rol':'+51955491097'}"></label>
        <label>Clasificación<select name="classification">${options(stages,item?.classification || 'lead')}</select></label>
        <label>Servicio de interés<select name="service_interest">${options(services,item?.service_interest || 'undecided')}</select></label>
        <label>Responsable<select name="assigned_user_id"><option value="">Sin asignar</option>${current.assignees.map(u=>`<option value="${esc(u.id)}" ${u.id===item?.assigned_user_id?'selected':''}>${esc(u.name)}</option>`).join('')}</select></label>
        <label>Próximo seguimiento<input name="next_follow_up_at" type="datetime-local" value="${localDate}"><small>Hora local de tu dispositivo. Vacío = sin programar.</small></label>
        ${sensitive ? followUpFields(item) : ''}
        ${sensitive?`<label class="full-width">Notas de atención<textarea name="notes" rows="5" maxlength="4000" placeholder="Contexto, acuerdos y siguiente paso">${esc(item?.notes || '')}</textarea></label>`:'<p class="muted full-width">Tu rol no permite ver ni editar teléfono y notas.</p>'}
      </div></fieldset><p id="crm-error" class="form-error" role="alert"></p><p id="crm-saved" role="status"></p>
      <div class="modal-actions">${id&&current.summary.can_archive?`<button type="button" class="secondary-button" id="crm-archive">${item.status==='archived'?'Reactivar contacto':'Archivar contacto'}</button>`:''}<button type="button" class="secondary-button" id="crm-cancel">Cerrar</button>${editable?'<button class="primary-button compact-button" type="submit">Guardar contacto</button>':''}</div></form>`;
    document.body.append(dialog);const modal=dialog;modal.showModal();
    const dismiss=()=>{if(dialog===modal)close();};
    modal.querySelector('#crm-close').onclick=dismiss;modal.querySelector('#crm-cancel').onclick=dismiss;
    let busy=false;
    modal.addEventListener('cancel',event=>{if(busy)event.preventDefault();else dismiss();});
    const setBusy=value=>{busy=value;modal.querySelectorAll('button').forEach(b=>b.disabled=value);};
    modal.querySelector('#crm-edit').onsubmit=async event=>{
      event.preventDefault();if(busy||!editable)return;
      const f=new FormData(event.currentTarget);
      const payload={display_name:f.get('display_name'),classification:f.get('classification'),service_interest:f.get('service_interest'),assigned_user_id:f.get('assigned_user_id')||null,next_follow_up_at:f.get('next_follow_up_at')?new Date(f.get('next_follow_up_at')).toISOString():null};
      if(sensitive){payload.notes=f.get('notes');payload.follow_up_mode=f.get('follow_up_mode');payload.follow_up_message=f.get('follow_up_message')||'';payload.do_not_contact=f.has('do_not_contact');}
      if(id)payload.version=item.version;else payload.whatsapp=f.get('whatsapp');
      modal.querySelector('#crm-error').textContent='';setBusy(true);
      try {await current.api(`${current.base}/customers${id?'/'+id:''}`,{method:id?'PUT':'POST',body:JSON.stringify(payload)});
        dismiss();await current.refresh();const notice=document.querySelector('#portal-notice');notice.textContent='Contacto guardado correctamente.';notice.hidden=false;
      }catch(error){modal.querySelector('#crm-error').textContent=error.message;}
      finally{setBusy(false);}
    };
    modal.querySelector('select[name="follow_up_mode"]')?.addEventListener('change',event=>{modal.querySelector('[data-follow-up-text]').hidden=event.target.value!=='whatsapp';});
    modal.querySelector('#crm-open-conversation')?.addEventListener('click',()=>window.LuriPortal.openConversation(item.conversation_id));
    modal.querySelector('#crm-accept-suggestion')?.addEventListener('click',()=>{
      const form=modal.querySelector('#crm-edit');
      form.elements.classification.value=item.lead_suggestion;
      form.requestSubmit();
    });
    modal.querySelector('#crm-archive')?.addEventListener('click',async()=>{
      const action=item.status==='archived'?'reactivate':'archive';
      if(!window.confirm(action==='archive'?'¿Archivar este contacto? Se conservarán sus datos y podrás reactivarlo.':'¿Reactivar este contacto?'))return;
      setBusy(true);
      try {await current.api(`/organizations/${current.org}/contacts/${id}/${action}`,{method:'POST'});dismiss();await current.refresh();}
      catch(error){modal.querySelector('#crm-error').textContent=error.message;}
      finally{setBusy(false);}
    });
  }
  return {render,mount,close,reset,preset};
})();
