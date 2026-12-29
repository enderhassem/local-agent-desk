"use strict";

const $ = s => document.querySelector(s);
const safe = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"}[c]));
const md = typeof Markdown==="undefined" ? {
  compact:safe, render:(text,cls="")=>`<div class="${cls}">${safe(text)}</div>`,
  code:text=>`<pre>${safe(text)}</pre>`, diagrams:()=>{}
} : Markdown;
const icons = {
  star: '<path d="m12 2 3.05 6.24 6.89 1-4.99 4.86 1.18 6.87L12 17.73l-6.13 3.24 1.18-6.87-4.99-4.86 6.89-1Z"/>',
  calendar: '<rect x="3" y="5" width="18" height="16" rx="3"/><path d="M3 10h18M8 3v4m8-4v4M8 15h2m4 0h2"/>',
  radar: '<circle cx="12" cy="12" r="9"/><path d="M12 7a5 5 0 1 0 5 5M12 12l8-8"/><circle cx="12" cy="12" r="1"/>',
  decision: '<path d="M10 3h4l7 7v4l-7 7h-4l-7-7v-4zM12 8v5m0 3v.1"/>',
  working: '<circle cx="12" cy="12" r="9" stroke-dasharray="3 4"/><path d="M12 7v5l3 2"/>',
  done: '<circle cx="12" cy="12" r="9"/><path d="m8 12 3 3 5-6"/>',
  dag: '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/><path d="M6.5 10v5a2.5 2.5 0 0 0 2.5 2.5h5M14 6h7m-3.5-3.5v7"/>',
  lag: '<circle cx="12" cy="12" r="9"/><path d="M12 6v6l4 2"/>',
  pd: '<path d="M18 9a6 6 0 0 0-12 0c0 7-3 6-3 8h18c0-2-3-1-3-8M10 20q2 2 4 0M4 3 2 6m18-3 2 3"/>',
  issue: '<path d="M3 5h18v5a2 2 0 0 0 0 4v5H3v-5a2 2 0 0 0 0-4zM15 5v3m0 3v2m0 3v3"/>',
  pr: '<circle cx="6" cy="5" r="2"/><circle cx="6" cy="19" r="2"/><circle cx="18" cy="19" r="2"/><path d="M6 7v10M18 17V9a4 4 0 0 0-4-4h-3m3-3-3 3 3 3"/>',
  agent: '<rect x="3" y="6" width="18" height="13" rx="3"/><path d="m7 11 3 2-3 2m6 0h4M12 6V3"/>',
  lock: '<rect x="5" y="10" width="14" height="11" rx="2"/><path d="M8 10V7a4 4 0 1 1 8 0v3m-4 5v2"/>',
  shield: '<path d="M12 3 4 6v5q0 7 8 10 8-3 8-10V6z"/><path d="m8.5 12 2.5 2.5 4.5-5"/>',
  flask: '<path d="M9 3h6m-5 0v7L4 19a1.4 1.4 0 0 0 1 2h14a1.4 1.4 0 0 0 1-2l-6-9V3M8 14h8"/>',
  refresh: '<path d="M3 11a9 9 0 0 1 16-5l2 3M21 4v5h-5M21 13A9 9 0 0 1 5 18l-2-3m0 5v-5h5"/>',
  search: '<circle cx="10" cy="10" r="6.7"/><path d="m15 15 6 6"/>',
  sort: '<path d="M4 5h16M4 12h11M4 19h6"/>',
  right: '<path d="m9 6 6 6-6 6"/>', left: '<path d="m15 6-6 6 6 6"/>',
  down: '<path d="m6 9 6 6 6-6"/>', close: '<path d="M6 6l12 12M6 18 18 6"/>',
  open: '<path d="M14 4h6v6m0-6L10 14m0-9H5a1 1 0 0 0-1 1v13a1 1 0 0 0 1 1h13a1 1 0 0 0 1-1v-5"/>',
  data: '<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v14c0 4 16 4 16 0V5M4 12c0 4 16 4 16 0"/>',
  play: '<path d="m6 4 13 8-13 8z" fill="currentColor"/>', stop: '<rect x="6" y="6" width="12" height="12" rx="2"/>',
  check: '<path d="m5 12 4 4L19 6"/>'
};
const icon = name => `<svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round">${icons[name]}</svg>`;
document.querySelectorAll("[data-icon]").forEach(el => el.innerHTML = icon(el.dataset.icon));
icons.support=icons.issue;
const views = [["Guardia","radar"],["Necesita decisión","decision","Decisión"],["En progreso","working","En curso"],
  ["Terminado","done","Listos"],["Nuevas","issue"],["Seguimiento","star","Seguidos"],["Reviews","pr"]];
const DECISIONS = 1, FOLLOWING = 5, REVIEWS = 6;
const kinds = {support:"Soporte",dag:"DAG", lag:"Atraso", pd:"PagerDuty", issue:"Ticket", pr:"Pull request"};
const sources = {manual:"Registro manual",slack:"Slack",claude:"Claude",codex:"Codex",composer:"Composer", pagerduty:"PagerDuty", github:"GitHub", linear:"Linear", monitor:"Monitor", observer:"Observer", ci:"CI"};
const stages = {detected:"Detectado", investigating:"Investigando", plan:"Plan", implementation:"Implementación", review:"Review", merge:"Merge", deploy:"Deploy", validated:"Validado"};
const states = {
  failed:["Falló","red"], late:["Con atraso","orange"], alert:["Alerta","violet"], decision:["Decisión","orange"],
  working:["En progreso","blue"], validated:["Validado","green"], active:["Activo","blue"], starting:["Iniciando","blue"],
  running:["En curso","blue"], unknown:["Desconocido","orange"], blocked:["Bloqueado","red"],
  cancelled:["Cancelado","gray"], completed:["Turno finalizado","green"], passed:["CI verde","green"],
  history:["Histórico","gray"], pending:["Pendiente","gray"], past:["Superada","green"],
  unconfirmed:["Sin actividad confirmada","gray"]
};
const actions = {take:["Tomar","check"], take_investigate:["Tomar e investigar","play"], restart:["Iniciar otro chat","play"], prepare_claim:["Preparar toma externa","check"],investigate:["Investigar","play"], inspect:["Verificar ID","refresh"], resume:["Continuar chat","play"], cancel:["Cancelar turno","stop"]};
const metrics = [
  ["dag","DAGs fallidos","red"], ["lag","Atrasos","orange"], ["pd","PagerDuty","violet"]
];
const utc = value => new Date(typeof value === "number" ? value*1000 : value).toISOString().slice(0,19).replace("T"," ") + " UTC";
const relative = value => {
  const minutes = Math.max(0, Math.floor((Date.now() - new Date(value)) / 60000));
  if (!minutes) return "Ahora";
  if (minutes < 60) return "Hace " + minutes + " min";
  if (minutes < 1440) return "Hace " + Math.floor(minutes / 60) + " h";
  return "Hace " + Math.floor(minutes/1440) + " d";
};
const tag = (state, label) => `<span class="tag ${states[state][1]}"><i class="dot"></i>${label || states[state][0]}</span>`;
const priority = c => c.priority === "unknown" ? '<span class="priority gray" title="Sin prioridad informada">S/P</span>'
  : `<span class="priority ${({P1:"red",P2:"orange",P3:"gray"})[c.priority]}">${c.priority}</span>`;
const caseTag = (c, current) => c.historical ? tag("history", c.status==="failed" ? "Fallo histórico" : "Histórico")
  : c.workflow && c.scope.kind==="dag" && c.status==="failed" ? tag("failed", "DAG fallido")
  : c.status === "working" ? tag(current.state, current.label) : tag(c.status);
const active = c => ["active","starting","running"].includes(c.chat?.state);
const reviewing = c => ["starting","running"].includes(c.review?.history[0]?.state);
const waiting = c => c.pending || c.claims?.some(s=>s.state==="blocked") || c.status === "decision";
const needs = c => c.permission || waiting(c) || c.workflow?.state === "incomplete" || ["unknown","failed","blocked","cancelled"].includes(c.chat?.state);
const checkName = attempt => attempt?.action?.startsWith("check_") ? stages[attempt.action.slice(6)] : "";
const phase = c => c.workflow && c.workflow.state !== "stale" ? c.workflow.stage
  : active(c) && !checkName(c.attempts[0]) && c.stage === "detected" ? "investigating" : c.stage;
const atCutoff = c => c.historical && (!c.workflow || c.workflow.state === "stale");
const stageLabel = c => atCutoff(c) ? "Etapa al corte" : ["decision","authorized"].includes(c.workflow?.state) ? "Etapa pendiente" : "Etapa actual";
function stageState(c) {
  if (c.permission) return "blocked";
  if (c.stage === "validated") return "validated";
  if (reviewing(c) && phase(c)==="review") return "running";
  if (atCutoff(c) || c.support?.closed) return "unconfirmed";
  if (["authorized","review"].includes(c.workflow?.state)) return "pending";
  if (c.workflow?.state === "incomplete") return "blocked";
  if (active(c)) return "running";
  if (waiting(c) || c.chat?.state === "blocked") return "blocked";
  if (c.chat?.state === "failed" || c.ci === "failed") return "failed";
  if (c.ci === "running") return "running";
  if (c.chat) return "unconfirmed";
  if (isNew(c) || c.stage === "detected") return "pending";
  return c.status === "working" ? "running" : "pending";
}
function stageProgress(c) {
  const keys = Object.keys(stages), at = keys.indexOf(phase(c));
  const steps = keys.map((key, i) => {
    const state = i < at ? "past" : i === at ? stageState(c) : "pending";
    const [note, color] = states[state];
    return {label:stages[key], state, color, title:`${stages[key]} · ${note}`};
  });
  const current = steps[at];
  const line = `<span class="steps" role="img" aria-label="${current.title}">${steps.map(step =>
    `<i class="${step.color}" title="${step.title}"${step === current ? ' aria-current="step"' : ""}></i>`).join("")}</span>`;
  return {current, steps, line};
}
function rowProgress(c, current) {
  const badge = tag(current.state, current.label);
  let status = "";
  if (isNew(c)) status = tag("pending", c.support.notice ? "Aviso privado" : "Sin asignar");
  else if (c.historical || !["working", "validated"].includes(c.status)) status = caseTag(c, current);
  return `<span class="row-stage">${stageLabel(c)} ${badge}</span>${status}`;
}
function followButton(c) {
  if (!data.interactive) return "";
  const action = c.following ? "Quitar de Seguimiento" : "Añadir a Seguimiento";
  return `<button class="follow" data-follow="${c.id}" aria-pressed="${c.following}"
    title="${action}" aria-label="${action} · ${safe(c.title)}">${icon("star")}</button>`;
}
function followedCases(cases) {
  // The ledger returns the newest observations first. Show just one row per PR.
  const seen = new Set();
  return cases.filter(c => {
    if (!c.following || c.support?.superseded) return false;
    if (c.scope.kind !== "pr") return true;
    const key = c.key.slice(0, c.key.lastIndexOf("/"));
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}
function inView(c, view) {
  if (view === REVIEWS) return Boolean(c.review && (c.stage==="review" || reviewing(c)));
  if (view === 4) return isNew(c);
  if (view === 3) return c.stage === "validated";
  if (c.stage === "validated") return (view === DECISIONS && needs(c)) || (view === 2 && active(c));
  if (view === 0) return ["dag","pd","lag"].includes(c.scope.kind);
  if (view === DECISIONS) return needs(c) || c.support?.closed;
  if (view === 2 && c.workflow?.state === "decision") return false;
  if (view === 2 && ["authorized","review"].includes(c.workflow?.state)) return true;
  if (view === 2) return active(c) || (c.support && !c.support.closed && !isNew(c)) || (!c.support && (!c.historical && !needs(c) && (c.status === "working" || c.stage !== "detected")));
  return false;
}
const norm = str => str.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
const linearDefaults = ["Blocked","In Progress","In Review","Stakeholder Review"];
let linearSelection = new Set(linearDefaults.map(norm));
function linearStatus(c) {
  const name = c.linear_status || c.support?.linear_state?.replaceAll("_"," ") || "Sin verificar";
  return linearDefaults.find(label=>norm(label)===norm(name)) || name;
}
const matchesLinear = c => c.scope.kind!=="issue" || linearSelection.has(norm(linearStatus(c)));
function linearBadge(c) {
  if (c.scope.kind!=="issue") return "";
  const name=linearStatus(c), color=["red","orange","green","violet"][linearDefaults.indexOf(name)] || "gray";
  return `<span class="tag ${color}" title="Linear${c.linear_status_at?" · "+utc(c.linear_status_at):""}">${safe(name)}</span>`;
}
function chooseLinear() {
  const options = new Map(linearDefaults.map(name=>[norm(name),{name,count:0}]));
  for (const c of data.cases.filter(c=>c.scope.kind==="issue")) {
    const name=linearStatus(c), key=norm(name);
    if (!options.has(key)) options.set(key,{name,count:0});
    options.get(key).count++;
  }
  dialog("Estados de Linear", `<p>Los permisos pendientes siempre aparecen en Necesita decisión. El filtro solo afecta a los tickets de Linear.</p>
    <div class="linear-presets"><button class="text" data-preset="default">Predeterminados</button>
      <button class="text" data-preset="all">Todos</button><button class="text" data-preset="none">Ninguno</button></div>
    <div class="linear-options">${[...options].map(([key,item])=>`<label>
      <input type="checkbox" value="${safe(key)}" ${linearSelection.has(key)?"checked":""}>
      <span>${safe(item.name)}</span><small>${item.count}</small></label>`).join("")}</div>
    <div class="actions"><button class="secondary" data-dismiss>Cancelar</button>
      <button class="primary" data-apply-linear>Aplicar filtro</button></div>`);
  const boxes=[...modal.querySelectorAll(".linear-options input")];
  for (const b of modal.querySelectorAll("[data-preset]")) b.onclick=()=>{
    const preset=b.dataset.preset;
    for (const box of boxes) box.checked=preset==="all" || (preset==="default" && linearDefaults.map(norm).includes(box.value));
  };
  modal.querySelector("[data-apply-linear]").onclick=()=>{
    linearSelection=new Set(boxes.filter(box=>box.checked).map(box=>box.value));
    modal.close();
    render();
  };
}
let data, view = 0, filter = "", selected, sending = false, loading = false, nextPoll, toastTimer, lastMinute = 0;
// Clear obsolete access links in tabs left open before the upgrade.
sessionStorage.removeItem("panel");
if (location.hash.startsWith("#key=")) history.replaceState(null, "", "/");
let pendingLink = true;
const compact = matchMedia("(max-width: 775px)");
const dateGroups = {today:"Hoy", yesterday:"Ayer", week:"Esta semana", last_week:"Semana pasada", older:"Anteriores", unknown:"Sin fecha"};
const decisionGroups = {permissions:"Esperando tu permiso",linear:"Linear",github:"GitHub",slack:"Slack",airflow:"Airflow",pagerduty:"PagerDuty",other:"Otros"};
const decisionSource = {issue:"linear",pr:"github",support:"slack",dag:"airflow",lag:"airflow",pd:"pagerduty"};
function bucketFor(c) {
  if (view!==DECISIONS) return c.origin_group || "unknown";
  return c.permission ? "permissions" : decisionSource[c.scope.kind] || "other";
}
const zone = "Etc/GMT+6";
const localDate = new Intl.DateTimeFormat("es-MX", {timeZone:zone,day:"numeric",month:"short",year:"numeric",hour:"2-digit",minute:"2-digit",hourCycle:"h23"});
const attention = c => active(c) || reviewing(c) || c.priority === "P1";
let grouped = localStorage.getItem("desk.group") === "yes";
const folded = new Set((localStorage.getItem("desk.folds") || "").split(",").filter(Boolean));
const searchFolds = new Set();
function originLabel(c) {
  if (!c.origin_at) return '<span class="origin missing">Fecha de origen no verificada</span>';
  const label = c.origin_source==="slack" ? "Solicitud" : ({dag:"Falla",support:"Solicitud",pr:"PR creado",pd:"Incidente"})[c.scope.kind] || "Creación";
  return `<time class="origin" datetime="${safe(c.origin_at)}" title="${utc(c.origin_at)}">${label} · ${localDate.format(new Date(c.origin_at))}</time>`;
}
function foldKey(bucket) { return view+"."+bucket; }
function renderGroups(cards, row, searching) {
  const decisions = view===DECISIONS;
  if (!decisions && !grouped) return cards.map(row).join("");
  const folds = searching ? searchFolds : folded;
  if (!searching) {
    const storageKey = "desk.urgent."+view;
    const previous = new Set((sessionStorage.getItem(storageKey) || "").split(","));
    const current = cards.filter(attention).map(c=>{
      const key = foldKey(bucketFor(c));
      const signal = key+"."+c.id+"."+c.priority+"."+(active(c) || reviewing(c));
      if (!previous.has(signal)) folded.delete(key);
      return signal;
    });
    sessionStorage.setItem(storageKey, current.join(","));
    localStorage.setItem("desk.folds", [...folded].join(","));
  }
  return Object.entries(decisions ? decisionGroups : dateGroups).map(([bucket,label])=>{
    const subset=cards.filter(c=>bucketFor(c)===bucket);
    if (!subset.length) return "";
    const count = `<span class="bucket-count">${subset.length}</span>`;
    if (bucket==="permissions") return `<div class="date-section" data-decision-group="permissions">
      <h3 class="bucket permission-heading">${icon("lock")} ${label} ${count}</h3>
      ${subset.map(row).join("")}</div>`;
    const key=foldKey(bucket);
    const p1=subset.filter(c=>c.priority==="P1").length, running=subset.filter(c=>active(c) || reviewing(c)).length;
    const flags=[p1 && p1+" P1", running && running+" en curso"].filter(Boolean).join(" · ");
    const hide=folds.has(key);
    return `<div class="date-section" ${decisions ? `data-decision-group="${bucket}"` : ""}>
      <button class="bucket" data-bucket="${bucket}" aria-expanded="${!hide}" aria-controls="group-${bucket}">
        ${icon(hide?"right":"down")} ${label} ${count}
        ${flags ? `<span class="attention">${flags}</span>` : ""}
      </button>
      <div id="group-${bucket}" ${hide?"hidden":""}>${subset.map(row).join("")}</div></div>`;
  }).join("");
}
function notify(text) {
  clearTimeout(toastTimer);
  $("#toast").hidden = false;
  $("#toast").textContent = text;
  toastTimer = setTimeout(() => $("#toast").hidden = true, 3800);
}
function permissionBanner(c, inline=false, listed=false) {
  const {provider,tool,token} = c.permission;
  return `<div class="permission-banner${listed ? " in-queue" : ""}">
    <div><strong>${safe(providerNames[provider])} solicita permiso</strong>
      <div>${inline ? "" : safe(c.title)+" · "}<code>${safe(tool)}</code></div></div>
    <button class="secondary" data-permission="${safe(token)}">Revisar permiso</button>
  </div>`;
}
function render() {
  if (!data) return;
  $("#loader").hidden = true;
  $("#board").hidden = false;
  $("#heading").textContent = views[view][0];
  document.title = views[view][0] + " · Agent Desk";
  const today = new Intl.DateTimeFormat("es-MX",{timeZone:zone,weekday:"long",day:"numeric",month:"long",year:"numeric"}).format(new Date());
  $("#date").textContent = today[0].toUpperCase() + today.slice(1);
  const codex = data.checked?.includes("codex") ? tag("completed", data.check?.workspace ? "Espacio verificado" : "Cuenta verificada") :
    data.connecting ? "Verificación en Terminal" : data.check?.state==="completed" ? "Pendiente de comprobar" : "Sin verificar";
  const claude = data.claudeCode ? "Claude Code · Instalado" : data.checked?.includes("claude") ? "Claude · " + tag("completed", "API verificada") : "Claude · Sin conectar";
  $("#account").hidden = false;
  $("#account").innerHTML = `${icon("shield")}<div class="launch-info">
    <strong>${data.interactive ? "Agentes locales" : data.passive ? "Solo consulta" : "Casos autorizados"}</strong>
    <div class="connections"><span>Codex · ${codex}</span><span>${claude}</span></div></div>
    <div class="launch-buttons">
    ${data.native ? '<button class="secondary" data-skills>Skills</button>' : ""}
    <button class="secondary" data-access>Conexiones</button>
    ${data.interactive ? '<button class="primary" data-report>+ Registrar fallo</button>' : ""}</div>`;
  const permissions = data.cases.filter(c=>c.permission);
  const followed = followedCases(data.cases);
  const cardsFor = i => i===FOLLOWING ? followed : data.cases.filter(c =>
    (i===DECISIONS && c.permission) || (matchesLinear(c) && inView(c,i)));
  $("nav").innerHTML = views.map(([name,symbol,short],i) => {
    const count = cardsFor(i).length;
    const pending = i===DECISIONS && permissions.length ? `Permisos pendientes · ${permissions.length}` : "";
    return `<button data-view="${i}" aria-label="${name} · ${count}${pending ? " · "+pending : ""}" ${i === view ? 'aria-current="page"' : ""}>
      ${icon(symbol)}${short ? `<span class="full-label">${name}</span><span class="short-label">${short}</span>` : name}<b${pending ? ` class="has-permissions" title="${pending}"` : ""}>${count}</b></button>`;
  }).join("");
  const free = Math.max(0, data.capacity - data.used);
  $("#capacity").innerHTML = `<div class="agent-top">${icon("agent")} Agentes <span>${data.used} / ${data.capacity}</span></div>
    <div class="meter">${Array.from({length:data.capacity},(_,i) => i<data.used ? '<i class="used"></i>' : '<i></i>').join("")}</div>
    <small>${free} ${free === 1 ? "plaza disponible" : "plazas disponibles"}</small>`;
  const decisions = view===DECISIONS;
  const tickets = data.cases.filter(c => c.scope.kind==="issue" && inView(c,view) && !(decisions && c.permission));
  const linear=$("#linearFilter");
  linear.hidden=!tickets.length;
  linear.innerHTML=`${icon("issue")} Estados de Linear · ${tickets.filter(matchesLinear).length}/${tickets.length} ${icon("down")}`;
  let cards = cardsFor(view);
  $("#metrics").hidden = view !== 0;
  $("#metrics").innerHTML = metrics.map(([kind,label,color]) =>
    `<button data-filter="${kind}" aria-pressed="${filter===kind}"><span class="tile ${kind==="dag" && !data.demo ? "blue" : color}">${icon(kind)}</span>
      <span class="metric-label">${kind==="dag" && !data.demo ? "DAGs registrados" : label}</span><strong>${cards.filter(c=>c.scope.kind===kind).length}</strong></button>`).join("");
  const term = norm($("#search").value.trim());
  cards = cards.filter(c => (!filter || c.scope.kind === filter) &&
    norm([c.title,c.key,c.evidence,c.summary?.fields.problem,c.linear_status,sources[c.source],c.chat?.id,specLabel(c.assignment),c.support?.queue].join(" ")).includes(term));
  $("#permissions").innerHTML = permissions.map(c=>permissionBanner(c,false,decisions && cards.includes(c))).join("");
  $("#groupDates").hidden = decisions;
  $("#groupDates").setAttribute("aria-pressed", String(grouped));
  if ($("#sort").value !== "time") {
    cards.sort((a,b)=>(Date.parse(b.origin_at)||0)-(Date.parse(a.origin_at)||0));
    if ($("#sort").value === "priority") cards.sort((a,b) => a.priority.localeCompare(b.priority));
  }
  if (decisions) {
    const order = Object.keys(decisionGroups);
    cards.sort((a,b)=>a.permission && b.permission ? a.permission.expires-b.permission.expires :
      order.indexOf(bucketFor(a))-order.indexOf(bucketFor(b)));
  }
  $("#count").textContent = cards.length;
  if (!cards.some(c=>c.id===selected)) {
    const last = sessionStorage.getItem("desk.selected."+view);
    const available = c => !(decisions || grouped) || !folded.has(foldKey(bucketFor(c))) || attention(c);
    selected = (decisions && cards.find(c=>c.permission)?.id) || cards.find(c=>c.id===last && available(c))?.id ||
      cards.find(available)?.id || cards[0]?.id;
    document.body.classList.remove("focused");
  }
  if (selected && !term && !filter) sessionStorage.setItem("desk.selected."+view,selected);
  $("#list").innerHTML = renderGroups(cards, c => {
    const {current, line} = stageProgress(c);
    const review = externalPending(c.review?.external) && !reviewing(c) ? null : c.review?.history[0];
    const permission = decisions && c.permission;
    return `
    <div class="case-row"><button class="row" data-case="${c.id}" aria-pressed="${c.id===selected}">
      <span class="row-top">${priority(c)}<strong>${md.compact(c.title)}</strong>${linearBadge(c)}</span>
      <span class="row-dates">${originLabel(c)}<time title="${utc(c.observed_at)}">Observación · ${relative(c.observed_at)}</time></span>
      ${permission ? "" : `<span class="excerpt">${md.compact((view===REVIEWS && review?.report?.verdict) || flowSummary(c) || c.summary?.fields.problem || c.evidence)}</span>`}
      <span class="row-foot">
        ${rowProgress(c, current)}
        <span class="row-meta">
          ${c.support && !isNew(c) ? safe(owners[c.support.owner]) : ""}
          <span class="source">${icon(c.scope.kind)}${sources[c.source]}</span>
          ${view===REVIEWS || c.review?.external ? currentReviewBadge(c) : c.chat ? `<span class="live ${states[c.chat.state][1]}">${icon("agent")}${states[c.chat.state][0]}</span>` : ""}
        </span>
      </span>
      ${line}
      ${view===REVIEWS ? `<small class="assigned">${icon("pr")}${safe(c.scope.repo)} #${c.scope.number} · ${review?.head ? "Review" : "Observado"} <code>${safe((review?.head || c.scope.sha).slice(0,8))}</code></small>` :
        !permission && c.assignment ? `<small class="assigned">${icon("agent")}${c.locked || c.workflow?.plan ? "Chat · "+safe(specLabel(c.chat?.assignment)) : "Próximo · "+safe(specLabel(selectedSpec(c)))}</small>` : ""}${icon("right")}
    </button>${followButton(c)}${permission ? permissionBanner(c,true) : ""}</div>`;
  }, Boolean(term || filter)) || `<div class="empty">${icon(view===FOLLOWING && !term ? "star" : "search")}${
    term || filter ? 'Sin coincidencias. <button class="text" data-clear>Limpiar búsqueda</button>' :
    view===FOLLOWING && data.interactive ? 'Marca la estrella de un caso para verlo aquí.' :
    view===REVIEWS ? 'No hay PR en etapa de review.' :
    tickets.length ? 'Hay tickets ocultos. <button class="text" data-choose-linear>Cambiar estados de Linear</button>' :
    'No hay casos en esta vista.'}</div>`;
  const current = cards.find(c => c.id === selected);
  const host = $("#detail");
  host.hidden = !current;
  if (current) {
    const keep = host.dataset.id === selected ? [...host.querySelectorAll("details[open]")].map(d => d.className) : [];
    host.dataset.id = selected;
    host.innerHTML = detail(current);
    md.diagrams(host);
    for (const name of keep) {
      const target=host.querySelector("." + name.split(" ").join("."));
      if (target) target.open=true;
    }
  }
}
function fields(items) {
  return '<dl class="meta">' + items.map(([label,value]) => `<dt>${label}</dt><dd><code>${safe(value)}</code></dd>`).join("") + '</dl>';
}
const providerNames = {codex:"OpenAI",claude:"Claude"};
const owners = {unassigned:"Sin asignar",operator:"Usuario local",other:"Otro responsable"};
const purposes = {implementation:"Implementar",review:"Revisar",merge:"Merge",deploy:"Deploy",clear:"Clear"};
const launches = ["investigate","resume","take_investigate","restart"];
const supportsPlan = () => data.workflow === "investigate_plan";
const planActions = {investigate:"Investigar y planificar",take_investigate:"Tomar, investigar y planificar",
  resume:"Continuar y preparar plan", restart:"Investigar y planificar en otro chat"};
const actionLabel = a => (supportsPlan() && planActions[a]) || actions[a][0];
const specLabel = s => s ? [providerNames[s.provider],s.model,s.effort].join(" · ") : "Configuración no informada";
const isNew = c => c.support && c.support.owner==="unassigned" && !c.support.closed && c.stage!=="validated";
const same = (a,b) => specLabel(a)===specLabel(b);
let draft;
const selectedSpec = c => draft?.id===c.id && draft.revision===c.revision ? draft.spec : c.assignment;
const launchInfo = c => {
  const choice = selectedSpec(c);
  return (!same(choice,c.assignment) && c.launch_options?.[choice?.provider]) || c;
};
const useSelection = c => supportsPlan() && !c.chat?.id && launchInfo(c).actions.some(a=>launches.includes(a));
const inCatalog = spec => data.catalog?.[spec.provider]?.[spec.model]?.includes(spec.effort);
const modelName = id => id.replace(/^claude-(opus|sonnet)-(\d+)(?:-(\d+))?$/,
  (_, family, major, minor) => (family==="opus" ? "Opus " : "Sonnet ") + major + (minor ? "."+minor : ""));
function modelSelector(chosen, frozen) {
  const models = data.catalog[chosen.provider] || {};
  const levels = models[chosen.model] || [];
  const known = inCatalog(chosen);
  function options(items,value,name=v=>v) {
    return [...new Set([...items,value])].map(v=>`<option value="${safe(v)}" ${v===value?"selected":""} ${items.includes(v)?"":"disabled"}>${safe(name(v))}</option>`).join("");
  }
  const status = !known ? "Selección fuera del catálogo. Elige otra." :
    chosen.provider==="claude" && data.claudeCode ? "Al iniciar, Claude Code usará tu sesión del Mac (Llavero)." :
    data.checked.includes(chosen.provider) ? "Catálogo de cuenta" : data.passive ? "Solo preferencias · modo consulta" :
      "Modelos de referencia · falta verificar el acceso de " + providerNames[chosen.provider];
  return `<fieldset ${frozen?"disabled":""}>
      <label>Proveedor<select data-pick="provider">${options(Object.keys(data.catalog).filter(k=>Object.keys(data.catalog[k]).length), chosen.provider,k=>providerNames[k])}</select></label>
      <label>Modelo<select data-pick="model">${options(Object.keys(models),chosen.model,modelName)}</select></label>
      <label>Thinking effort<select data-pick="effort">${options(levels,chosen.effort)}</select></label>
    </fieldset>
    <small>${safe(status)}</small>`;
}
function picker(c) {
  if (!c.assignment || !data.catalog || !["issue","pr","support","dag"].includes(c.scope.kind)) return "";
  if (c.workflow && (c.locked || ["decision","authorized"].includes(c.workflow.state))) return "";
  const current = c.assignment;
  const chosen = selectedSpec(c);
  const frozen = c.locked || c.support?.notice || c.support?.closed || sending;
  const known = inCatalog(chosen);
  return `<div class="picker">
    <div class="spread"><h3>${supportsPlan()?"Investigación y plan":"Próximo intento"}</h3><small>${same(chosen,data.default) ? "Predeterminado":"Personalizado"}</small></div>
    ${modelSelector(chosen,frozen)}
    ${c.locked ? '<small>Chat activo o incierto. Selección bloqueada.</small>' : ""}
    ${!same(chosen,current) && !useSelection(c) ? `<div class="actions"><button class="secondary" data-discard>Descartar</button><button class="primary" data-save ${!known || frozen?"disabled":""}>Guardar selección</button></div><small>Solo guarda la preferencia para este caso.</small>` : ""}
  </div>`;
}
function readSelection(field) {
  const val = k => field.closest("fieldset").querySelector(`[data-pick="${k}"]`).value;
  const provider=val("provider"), models=data.catalog[provider] || {};
  const model=field.dataset.pick==="provider" ? Object.keys(models)[0] : val("model");
  const levels=models[model] || [];
  return {provider,model,effort:levels.includes(val("effort")) ? val("effort") : levels[0]};
}
$("#detail").addEventListener("change",event=>{
  if (!event.target.dataset.pick) return;
  const c = data.cases.find(x=>x.id===selected);
  draft={id:c.id,revision:c.revision,spec:readSelection(event.target)};
  render();
  $("#detail").querySelector(`[data-pick="${event.target.dataset.pick}"]`)?.focus({preventScroll:true});
});
function claimStatus(c) {
  const statuses = {multiple:"Varios PR · sin reacción",other:"Otro responsable",observed:"Verificado en origen",blocked:"Bloqueado · falta conector autorizado",available:"Sin confirmar"};
  const steps = c.claims || [];
  const partial = steps.some(s=>s.state==="observed") && steps.some(s=>s.state!=="observed");
  return steps.length ? `<div class="claim-status"><h3>Acciones externas${partial?" · parcial":""}</h3>
    ${steps.map(s=>`<p><a href="${safe(s.url)}" target="_blank" rel="noreferrer noopener">${s.step==="Slack"?"Slack 👀":"Linear · Usuario"}</a> · ${statuses[s.state]}
    ${s.state==="observed" && s.observed ? `<small>${utc(s.observed)}</small>`:""}</p>`).join("")}</div>` : "";
}
async function save(c, path, extra) {
  if (sending) return;
  sending = true;
  try {
    await api(path,{id:c.id,revision:c.revision,...extra});
    if (path==="/api/review") return notify("Review solicitado");
    if (path==="/api/review/cancel") return notify("Cancelación del review solicitada");
    draft=undefined;
    if (path === "/api/decision") {
      if (selected === c.id) { view=2; filter=""; $("#search").value=""; }
      notify(extra.execute ? "Implementación reservada en el mismo chat" : "Autorización registrada localmente");
    } else notify(extra.assignment ? "Selección guardada para el próximo intento" : "Solicitud local pendiente de autorización");
  } catch(error) { notify(error.message); }
  finally { sending=false; await refresh(true); }
}

function flowSummary(c) {
  if (c.permission) return "Permiso pendiente · " + c.permission.tool;
  const check = checkName(c.attempts[0]);
  if (check && active(c)) return "Comprobando · " + check;
  const w = c.workflow;
  if (!w || c.stage==="validated") return "";
  if (w.state === "decision") return "Plan listo · Falta tu autorización para implementar";
  if (w.state === "authorized") return "Autorización registrada · Implementación sin iniciar";
  if (w.state === "review") return "Cambios locales detectados · Pendiente de revisión";
  if (w.implementation && active(c)) return "Implementando en el mismo chat";
  if (w.implementation && w.state==="incomplete") return "El turno terminó sin cambios de Git confirmados";
  if (w.state === "incomplete") return "Respuesta incompleta · Revisa el historial antes de continuar";
  if (w.state === "stale") return "La observación cambió · Revisa la evidencia";
  if (w.state === "stopped") return "Se solicitó detener el flujo";
  if (active(c)) return w.planning ? "Preparando el plan en el mismo chat" : "Investigando la observación";
  return "";
}
function planText(plan, title="Plan propuesto") {
  return `<h3>${title}</h3>${md.render(plan.objetivo)}
    <ol>${plan.pasos.map(step=>`<li>${md.render(step)}</li>`).join("")}</ol>
    <h3>Validación</h3>${md.render(plan.validacion)}
    <h3>Riesgos y reversión</h3>${md.render(plan.riesgos)}`;
}
function partialAnswer(text) {
  let reply;
  try { reply = JSON.parse(text); } catch { return md.render(text); }
  if (typeof reply?.diagnosis === "string") {
    return md.render(reply.diagnosis) +
      `<details class="raw-answer"><summary>Respuesta completa en JSON</summary>${md.code(text,"json")}</details>`;
  }
  if (Array.isArray(reply?.pasos) && [reply.objetivo, ...reply.pasos, reply.validacion, reply.riesgos]
      .every(field=>typeof field==="string")) return planText(reply,"Borrador de plan");
  return md.code(text,"json");
}
function permissionReport(attempt, resume=false) {
  if (attempt?.state !== "blocked") return "";
  const tools = attempt.denied_tools || [];
  const answer = attempt.partial_answer;
  if (!tools.length && !answer) return "";
  return `<div class="permission-report">
    ${tools.length ? `<strong>${tools.length===1 ? "Permiso denegado" : "Permisos denegados"}</strong>
      ${tools.map(tool=>`<code>${safe(tool)}</code>`).join("")}` : ""}
    ${resume ? "<small>Al continuar se usará el mismo chat. Revisa las nuevas solicitudes de permiso en el panel.</small>" : ""}
    ${answer ? `<details class="partial-answer"><summary>Respuesta parcial · Intento #${attempt.id}</summary>
      ${partialAnswer(answer)}</details>` : ""}
  </div>`;
}
function flowPanel(c) {
  const w = c.workflow;
  if (!w) return "";
  const first = c.attempts.find(a=>a.id===w.investigation);
  const plan = w.plan;
  const execute = data.native && ["decision","authorized"].includes(w.state);
  const result = c.attempts.find(a=>a.id===w.implementation);
  return `<section class="flow">
    <div class="spread"><h3>${w.implementation ? "Implementación" : w.state==="decision" ? "Necesita decisión" : "Investigación y plan"}</h3>
      <small>Turno ${w.implementation ? "3" : w.planning ? "2" : "1"}</small></div>
    <small>${safe(specLabel(first?.assignment))} · ${utc((result || c.attempts.find(a=>a.id===w.planning) || first).updated)}</small>
    ${flowSummary(c) ? `<p class="flow-status">${safe(flowSummary(c))}</p>` : ""}
    ${first?.verified && first.state==="completed" ? `<h3>Diagnóstico</h3>${md.render(first.note)}` : ""}
    ${plan ? planText(plan,w.state==="stale"?"Plan anterior":"Plan propuesto") : ""}
    ${result?.state==="completed" ? `<h3>Informe del agente</h3>${md.render(result.note,"result")}` : ""}
    ${execute ? `<small>El agente editará la copia del caso y ejecutará pruebas en este chat.</small>
      <div class="actions"><button class="primary" data-authorize ${sending?"disabled":""}>${icon("check")}Autorizar e implementar</button></div>` :
      w.state==="decision" ? `<small>Solo se registra tu decisión en este Mac. No se modifica código ni se envían mensajes.</small>
      <div class="actions"><button class="primary" data-authorize ${sending?"disabled":""}>${icon("check")}Registrar autorización</button></div>` : ""}
    ${w.authorized ? `<small>Decisión registrada · ${utc(w.authorized)}</small>` : ""}
  </section>`;
}

const summaryLabels = {
  problem:"Qué pasó", status:"Estado actual", blocked:"Bloqueo", waiting:"Qué esperamos",
  remaining:"Qué falta", result:"Resultado"
};
function caseText(c) {
  const saved = c.summary?.fields || {};
  const first = c.attempts.find(a=>a.id===c.workflow?.investigation);
  const diagnosis = first?.verified && first.state==="completed" && c.workflow.state!=="stale" &&
    !first.note.trim().startsWith("{") ? first.note : "";
  const result = c.stage==="validated" ? c.validation : "";
  const reason = c.chat?.state==="blocked" ? c.attempts[0]?.note : "";
  let status = "";
  if (result) status="La fuente confirmó el resultado.";
  else if (c.historical) status="El estado actual sigue sin confirmar.";
  else if (c.support?.closed) status=c.support.superseded ? "Hay una revisión más reciente del PR." : "La solicitud se cerró.";
  else if (c.stage==="merge") status="El cambio se integró. Queda por confirmar su efecto.";
  else if (c.ci==="failed") status="Fallaron las comprobaciones de este cambio.";
  else if (c.ci==="running") status="Las comprobaciones siguen en curso.";
  else if (c.support?.linear_state) status=({triage:"Pendiente de clasificación.", backlog:"En la lista de pendientes.",
    open:"El ticket sigue abierto.", in_progress:"El equipo está trabajando en el ticket."})[c.support.linear_state];
  else if (isNew(c)) status="Se espera que alguien tome la solicitud.";
  else if (c.status==="failed") status="Falta comprobar la recuperación.";
  else if (c.status==="alert") status="La alerta sigue sin resolución confirmada.";
  else if (c.status==="late") status="La entrega está atrasada.";
  else if (c.status==="decision") status="Hace falta una decisión para continuar.";
  else if (c.scope.kind==="pr") status=c.evidence;
  else if (c.stage!=="detected") status=stages[c.stage];
  else if (c.status==="working") status="El caso sigue abierto.";
  const problem = diagnosis || (c.scope.kind==="pr" ? "Aún falta la descripción del cambio que propone el PR." : c.evidence);
  return {problem, status, blocked:reason, result, ...saved};
}

function summaryPanel(c, text) {
  const brief = c.summary || {events:[],edited:[]};
  const progress = flowSummary(c);
  const source = brief.edited.length ? "Edición local" : sources[brief.source] || sources[c.source];
  const event = e => {
    const name = ({local:"Nota local", decision:"Decisión"})[e.source] || sources[e.source];
    return `<li class="event"><div class="event-origin">${e.url ? `<a href="${safe(e.url)}" target="_blank" rel="noreferrer noopener">${safe(name)}${icon("open")}</a>` : safe(name)}
      <time datetime="${safe(e.at)}" title="${utc(e.at)}">${localDate.format(new Date(e.at))}</time></div>
      ${md.render(e.text)}</li>`;
  };
  const events = brief.events;
  const labels = c.stage==="validated" ? ["status","result","remaining"] :
    ["status","blocked","waiting","remaining","result"];
  return `<section class="case-summary" aria-label="Resumen">
    <div class="spread"><h3>Resumen</h3><small>${safe(source)}</small>
      ${data.interactive && c.summary ? '<button class="text" data-edit-summary>Editar</button>' : ""}</div>
    ${md.render(text.problem,"overview")}
    ${labels.filter(k=>text[k] && text[k]!==text.problem).map(k=>
      `<div class="summary-line ${k}"><strong>${k==="status" && c.historical ? "Estado al corte" : summaryLabels[k]}</strong> ${md.render(text[k])}</div>`).join("")}
    ${progress && progress!==text.status ? `<p class="summary-line"><strong>Agente</strong> ${safe(progress)}</p>` : ""}
    ${text.parameters?.length ? `<table class="options"><caption>Opciones y parámetros</caption>
      <tbody>${text.parameters.map(p=>`<tr><th scope="row">${md.render(p.name)}</th><td>${md.render(p.value)}</td></tr>`).join("")}</tbody></table>` : ""}
    ${events.length ? `<h4>Comentarios y decisiones</h4>
      ${events.length>2 ? `<details class="previous-events"><summary>Ver anteriores (${events.length-2})</summary>
        <ol class="timeline">${events.slice(0,-2).map(event).join("")}</ol></details>` : ""}
      <ol class="timeline">${events.slice(-2).map(event).join("")}</ol>` : ""}
  </section>`;
}

function editSummary(c) {
  const {version, fields:original, edited} = c.summary;
  const hints = caseText(c);
  const labels = {...summaryLabels, problem:c.scope.kind==="pr" ? "Qué cambia el PR y por qué" : "Problema o fallo"};
  const param = (p={}) => `<div class="parameter">
    <textarea aria-label="Parámetro" rows="2" placeholder="Opción" required>${safe(p.name)}</textarea>
    <textarea aria-label="Valor" rows="2" placeholder="Valor o efecto" required>${safe(p.value)}</textarea>
    <button class="icon" type="button" aria-label="Quitar parámetro" data-remove>${icon("close")}</button></div>`;
  dialog("Editar resumen", `<p>Escribe en Markdown. Puedes incluir tablas, bloques de código y diagramas Mermaid. Deja un campo vacío para volver al texto automático.</p>
    <div class="editor-tabs"><button type="button" aria-pressed="true">Escribir</button><button type="button" aria-pressed="false">Vista previa</button></div>
    <form class="summary-form">
      <div class="editor-fields">
      ${Object.entries(labels).map(([key,label])=>`<label>${label}
        <textarea name="${key}" rows="${key==="problem"?3:2}"
          placeholder="${safe(hints[key] || "Opcional")}">${safe(original[key])}</textarea></label>`).join("")}
      <div class="spread"><h4>Opciones y parámetros</h4><button type="button" class="text" data-add-param>+ Añadir</button></div>
      <div class="parameters">${(original.parameters || []).map(param).join("")}</div>
      <label>Añadir una nota a la cronología<textarea name="note" rows="2" placeholder="Decisión, comentario o evento relevante"></textarea></label>
      </div><div class="preview" hidden></div>
      <p role="alert" hidden></p>
      <div class="actions"><button class="secondary" type="button" data-dismiss>Cancelar</button>
      <button class="primary" type="submit">Guardar resumen</button></div>
    </form>`);
  const form = modal.querySelector("form"), rows = form.querySelector(".parameters");
  const add = form.querySelector("[data-add-param]");
  add.onclick = () => {
    rows.insertAdjacentHTML("beforeend",param());
    rows.lastElementChild.querySelector("textarea").focus();
  };
  rows.onclick = e => {
    const remove = e.target.closest("[data-remove]");
    if (remove) remove.parentElement.remove();
  };
  const parameters = () => [...rows.children].map(row=>({name:row.children[0].value.trim(),value:row.children[1].value.trim()}));
  const tabs = [...modal.querySelectorAll(".editor-tabs button")];
  const preview = form.querySelector(".preview");
  function showPreview(show) {
    tabs.forEach((b,i)=>b.setAttribute("aria-pressed",String(i===Number(show))));
    form.querySelector(".editor-fields").hidden=show;
    preview.hidden=!show;
    if (!show) return;
    preview.innerHTML=Object.entries({...labels,note:"Nota"}).map(([key,label])=>{
      const value=form.elements[key].value.trim();
      return value ? `<h3>${label}</h3>${md.render(value)}` : "";
    }).join("") + parameters().map(p=>`<div class="preview-param">${md.render(p.name)}${md.render(p.value)}</div>`).join("");
    if (!preview.innerHTML) preview.textContent="Escribe algo para ver el formato.";
    md.diagrams(preview);
  }
  tabs[0].onclick=()=>showPreview(false);
  tabs[1].onclick=()=>showPreview(true);
  form.addEventListener("invalid",()=>showPreview(false),true);
  form.onsubmit = async e => {
    e.preventDefault();
    const button = form.querySelector("[type=submit]");
    if (button.disabled) return;
    const fields = {};
    for (const k of Object.keys(labels)) {
      const value = form.elements[k].value.trim();
      if (value && (edited.includes(k) || value!==original[k])) fields[k]=value;
    }
    const params = parameters();
    if (params.length && (edited.includes("parameters") || JSON.stringify(params)!==JSON.stringify(original.parameters)))
      fields.parameters=params;
    button.disabled=true;
    try {
      await api("/api/summary",{id:c.id,revision:c.revision,version,fields,note:form.elements.note.value.trim()});
      if (form.isConnected) modal.close();
      notify("Resumen guardado en este Mac");
    } catch (error) {
      const alert=form.querySelector("[role=alert]");
      alert.hidden=false; alert.textContent=error.message;
    } finally { button.disabled=false; await refresh(true); }
  };
}

function openButton(c, attempt) {
  if (!data.native || !attempt?.chat || c.chat?.owner==="monitor") return "";
  // The server resolves the latest attempt for this chat, even on an older history row.
  const session = c.attempts.find(a=>a.chat===attempt.chat);
  if (active(c) && session.chat===c.chat.id) return watchButton(session, c.live);
  return desktopButton(session, c.locked, active(c));
}

function watchButton(session, live) {
  return `<div class="actions watch-actions">
    <button class="primary" data-watch="${safe(session.chat)}">${icon("agent")}Ver en vivo</button>
    ${live?.desktop && session.assignment.provider==="codex" ?
      `<a href="codex://threads/${safe(session.chat)}">Abrir en Codex ${icon("open")}</a>` : ""}
  </div>`;
}

function desktopButton(session, locked, running) {
  const app = session.assignment.provider==="claude" ? "Claude Desktop" : "Codex";
  let reason = "";
  if (locked) reason = running ? "Disponible cuando termine el turno del caso." : "Falta confirmar si el turno terminó.";
  else if (!session.verified) reason = "Falta verificar este chat.";
  else if (!session.desktop) reason = "Este chat se guardó en un perfil separado. Puedes leer los resultados en el historial.";
  return `<button class="secondary open-desktop" data-desktop="${safe(session.chat)}" data-owner="${session.problem}"
    ${reason ? "disabled" : ""}>${icon("open")}Abrir en ${app}</button>
    ${reason ? `<small class="applied">${reason}</small>` : ""}`;
}

function watchedCase(id) {
  return data.cases.find(c=>(c.chat?.owner==="local" && c.chat.id===id) ||
    c.review?.history.some(a=>a.chat===id));
}

function watchChat(id, external=null) {
  const c = external || watchedCase(id);
  if (!c) return notify("El chat ya no está disponible.");
  history.replaceState(null,"","#live/"+id);
  dialog(external ? "Actividad del review externo" : "Actividad en vivo",`<div class="watch" data-session="${safe(id)}" ${external ? `data-external="${safe(c.id)}"` : ""}>
    <strong>${safe(c.title)}</strong><code class="history-id">${safe(id)}</code>
    <div class="watch-status" role="status"></div>
    <ol class="watch-events" aria-label="Actividad reciente" tabindex="0"></ol>
    <div class="watch-footer"></div>
    ${external ? "" : `<button class="text" data-record="${safe(id)}">Historial de sesiones ${icon("right")}</button>`}
  </div>`);
  updateWatch();
}

function updateEvents(list,events,empty) {
  const html=events.map(e=>`<li><div><b>${safe(e.label)}</b>
    ${e.at ? `<time>${utc(e.at).slice(11)}</time>` : ""}</div>${e.text ? `<p>${safe(e.text)}</p>` : ""}</li>`).join("") || `<li>${empty}</li>`;
  if (list.lastFeed!==html) {
    const follow=list.scrollHeight-list.scrollTop-list.clientHeight<36;
    list.innerHTML=html;
    list.lastFeed=html;
    if (follow) list.scrollTop=list.scrollHeight;
  }
}

function updateWatch(offline=false) {
  const panel=modal.querySelector(".watch");
  if (!modal.open || !panel) return;
  const {session:id,external}=panel.dataset;
  const c=external ? data.cases.find(item=>item.id===external && item.review?.external?.chat===id) : watchedCase(id);
  const status=panel.querySelector(".watch-status"), footer=panel.querySelector(".watch-footer");
  if (offline || !c) {
    status.textContent=offline ? "Sin conexión · Última actividad recibida" : "El chat ya no está activo en este caso.";
    footer.replaceChildren();
    return;
  }
  const list=panel.querySelector(".watch-events");
  if (external) {
    const session=c.review.external;
    status.innerHTML=`${externalBadge(session)} ${externalInfo(session)} ${externalLink(session)}`;
    updateEvents(list,session.events,"Sin actividad registrada para este turno.");
    footer.textContent=session.state==="active" ? "Se actualiza automáticamente. Cerrar esta ventana no detiene el review." :
      session.state==="unknown" ? "Falta confirmar el estado de esta sesión." :
      "El turno terminó. Cierra esta ventana para ver las opciones de review.";
    return;
  }
  const review=c.review?.history.find(a=>a.chat===id);
  const last=review || c.attempts[0], pending=c.permission?.chat===id ? c.permission : null;
  const running=["starting","running"].includes(last.state);
  status.innerHTML=`${tag(pending?"blocked":last.state,pending?"Permiso pendiente":undefined)}
    ${safe(providerNames[last.assignment.provider])} · ${safe(review ? stages.review : stages[phase(c)])} · #${last.id}`;
  if (running) {
    const events=[...(c.live?.events || [])];
    const text=c.live?.draft || pending?.partial;
    if (text && !events.some(e=>e.text===text)) events.push({label:providerNames[last.assignment.provider],text});
    if (pending) events.push({label:"Esperando tu decisión",text:pending.tool});
    updateEvents(list,events,"Esperando el siguiente mensaje del agente…");
    footer.innerHTML=pending ? `<button class="primary" data-permission="${pending.token}">Revisar permiso</button>` :
      c.live ? "<small>La vista se actualiza automáticamente. Puedes cerrarla sin detener al agente.</small>" :
        "<small>Este turno comenzó antes de la actualización. Solo se muestran su estado y las solicitudes de permiso.</small>";
  } else {
    footer.innerHTML=review ? reviewResult(last,false,false) :
      `<p>Consulta el último estado y el resultado en el historial.</p>${openButton(c,last)}`;
  }
}

async function openDesktop(button) {
  const {owner:id,desktop:chat} = button.dataset;
  button.disabled = true;
  try {
    await api("/api/desktop",{id,chat});
    notify("Se solicitó abrir el chat en la aplicación del Mac.");
  } catch (error) { notify(error.message); }
  finally { button.disabled = false; }
}

function reviewPermission(token) {
  const c = data.cases.find(item=>item.permission?.token===token);
  if (!c) return notify("La solicitud ya no está activa.");
  const {id,attempt,chat,provider,tool,arguments:args,expires,partial} = c.permission;
  const scope = provider==="codex" && tool==="Permisos para este turno" ? "Autorizar este turno" : "Autorizar una vez";
  dialog("Permiso pendiente", `<div class="permission-review">
    <p><b>${safe(c.title)}</b><br>${safe(providerNames[provider])} · Intento #${attempt} · Hasta ${utc(expires)}</p>
    <code class="history-id">${safe(chat)}</code>
    ${partial ? `<details><summary>Avance del agente</summary><pre>${safe(partial)}</pre></details>` : ""}
    <h3>${safe(tool)}</h3><pre dir="ltr">${safe(JSON.stringify(args,null,2))}</pre>
    <p>Revisa la operación completa. Tu decisión se envía al turno en espera de este chat. No cambia los permisos guardados.</p>
    <div class="actions"><button class="secondary" data-deny>Denegar</button>
      <button class="primary" data-allow>${scope}</button></div>
    <p role="alert"></p></div>`);
  const box=modal.querySelector(".permission-review");
  async function decide(allow) {
    box.querySelectorAll("button").forEach(b=>b.disabled=true);
    try {
      await api("/api/permission",{id,attempt,chat,token,allow});
      if (box.isConnected) modal.close();
      notify(allow ? "Autorización enviada al mismo chat" : "Permiso denegado");
    } catch (error) {
      box.querySelector("[role=alert]").textContent=error.message;
    } finally { await refresh(true); }
  }
  box.querySelector("[data-allow]").onclick=()=>decide(true);
  box.querySelector("[data-deny]").onclick=()=>decide(false);
}

function externalBadge(session) {
  const labels={active:"Review externo en curso",unknown:"Review externo sin confirmar",
    completed:"Review externo finalizado",failed:"Review externo fallido",cancelled:"Review externo cancelado"};
  return tag(session.state,labels[session.state]);
}
function externalInfo(session) {
  if (!session.turn && !session.assignment) return "Monitor · Sesión sin verificar";
  return `Codex${session.assignment ? " · "+safe(specLabel(session.assignment)) : ""}${session.updated ? " · "+utc(session.updated) : ""}`;
}
function externalLink(session) {
  return session.turn || session.assignment?.provider==="codex" ?
    `<a href="codex://threads/${safe(session.chat)}">Abrir en Codex ${icon("open")}</a>` : "";
}
const externalPending = session => ["active","unknown"].includes(session?.state);
function currentReviewBadge(c) {
  const {external,history}=c.review;
  if (external && (!history.length || (externalPending(external) && !reviewing(c)))) return externalBadge(external);
  return reviewBadge(history[0]);
}
function reviewBadge(attempt) {
  if (!attempt) return tag("pending","Sin review local");
  if (attempt.stale) return tag("unknown","Por revalidar");
  if (attempt.state!=="completed") return tag(attempt.state);
  if (!attempt.report) return tag("unknown","Sin informe verificado");
  const n=attempt.report.findings.length;
  return tag(n ? "decision" : "completed", n ? n+" hallazgo"+(n===1?"":"s") : "Sin hallazgos");
}
function reviewResult(a, canDraft=false, linked=true) {
  const report=a.report;
  return `<div class="review-result">
    <small>${safe(specLabel(a.assignment))} · ${utc(a.updated)}</small>
    ${a.head ? `<small>Base <code title="${safe(a.base)}">${safe(a.base?.slice(0,8))}</code> → HEAD <code title="${safe(a.head)}">${safe(a.head.slice(0,8))}</code></small>` : ""}
    ${a.chat ? `<small>Chat · ${linked ? `<a href="#chat/${safe(a.chat)}"><code>${safe(a.chat)}</code></a>` : `<code>${safe(a.chat)}</code>`}</small>` : ""}
    ${a.chat && ["starting","running"].includes(a.state) ? watchButton(a,watchedCase(a.chat)?.live) :
      a.desktop ? desktopButton(a,false,false) : ""}
    ${a.status_note ? md.render(a.status_note,"result") : ""}
    ${report ? `${md.render(report.verdict,"review-verdict")}
      <h4>Qué hace el PR</h4>${md.render(report.summary)}
      ${report.findings.map((finding,i)=>`<article>
        <h4>${i+1}. ${md.compact(finding.title)}</h4>${md.render(finding.body)}
        ${canDraft && finding.draft ? `<button class="text" data-finding="${i}">Revisar borrador para GitHub ${icon("right")}</button>` : ""}
      </article>`).join("")}
      ${report.limitations ? `<h4>Alcance y límites</h4>${md.render(report.limitations)}` : ""}` :
      a.note ? md.render(a.note,"result") : ""}
    ${permissionReport(a)}
  </div>`;
}
function reviewActions(c) {
  if (reviewing(c)) return `<div class="actions">
    <button class="secondary" data-cancel-review ${sending?"disabled":""}>${icon("stop")}Cancelar review</button>
    </div><small>El informe aparecerá aquí.</small>`;
  const {external,reason,history}=c.review;
  if (externalPending(external)) return `<small>${external.state==="active" ?
    "Podrás iniciar otro review cuando termine este turno." : safe(reason || "Falta confirmar que el turno terminó.")}</small>`;
  const blocked=reason || (!data.catalog && "No se pudo cargar el catálogo de modelos.");
  const reusable=external?.reusable && external.assignment && external.turn;
  const why=external && !reusable && (external.reason || "Falta verificar la sesión para reutilizarla.");
  const label=external ? "Nuevo review en otro chat" : history.length ? "Repetir review" : "Hacer review";
  return `<div class="actions">
      <button class="primary" data-review ${blocked || sending?"disabled":""}>${icon("play")}${label}</button>
      ${external ? `<button class="secondary" data-reuse-review ${blocked || sending || !reusable?"disabled":""}>Repetir en la misma sesión</button>` : ""}
    </div>
    <small>${safe(blocked || why || "Se comprueba la revisión actual en GitHub. Tú eliges qué publicar.")}</small>`;
}
function reviewPanel(c) {
  if (!c.review) return "";
  const [latest,...prior]=c.review.history;
  const external=!reviewing(c) && c.review.external;
  const watching=externalPending(external);
  const canDraft=latest?.state==="completed" && latest.verified && !latest.stale && c.destinations?.GitHub;
  return `<section class="pr-review">
    <div class="spread"><h3>${icon("pr")} Review privado</h3>${currentReviewBadge(c)}</div>
    ${external ? `<small>${externalInfo(external)}</small>
      <a class="thread-id" href="#live/${safe(external.chat)}">${safe(external.chat)}</a>
      <div class="actions watch-actions">
        <button class="${watching?"primary":"secondary"}" data-watch-external="${safe(external.chat)}">${icon("agent")}${external.state==="active"?"Ver en vivo":latest?"Ver review externo":"Ver actividad"}</button>
        ${externalLink(external)}
      </div>` : ""}
    ${reviewActions(c)}
    ${external && latest ? `<div class="spread local-review"><h4>Último review local</h4>${watching ? reviewBadge(latest) : ""}</div>` : ""}
    ${latest ? reviewResult(latest,canDraft) : ""}
    ${reviewing(c) && c.review.external ? `<button class="text" data-watch-external="${safe(c.review.external.chat)}">Ver review externo ${icon("right")}</button>` : ""}
    ${prior.map(a=>`<details class="review-${a.id}">
        <summary>Review #${a.id} · ${safe(a.head?.slice(0,8)) || "Sin SHA"} · ${states[a.state][0]}</summary>
        ${reviewResult(a)}</details>`).join("")}
  </section>`;
}
function requestReview(c,cancel,reuse=false) {
  const {external,history:[last]}=c.review;
  const target=`<p>${md.compact(c.title)}</p><code>${safe(c.scope.repo)} #${c.scope.number}</code>`;
  if (cancel) return dialog("Cancelar review",target+`<p>Se detendrá solo el review #${last.id}.</p>`,
    ()=>save(c,"/api/review/cancel",{confirmed:true,attempt:last.id}));
  if (reuse) {
    const {assignment,chat,turn}=external;
    dialog("Repetir en la misma sesión",target+`
      <p>${safe(specLabel(assignment))}</p><code class="history-id">${safe(chat)}</code>
      <p>Codex continuará este chat con <code>ender-pr-review</code> para revisar la base y el HEAD actuales. Los hallazgos quedarán privados.</p>`,
      ()=>save(c,"/api/review",{confirmed:true,assignment,reuse:{chat,turn}}));
    $("#confirm").textContent="Repetir review";
    return;
  }
  let assignment=last?.assignment || c.assignment || data.default;
  dialog(last?"Repetir review":"Hacer review",target+`
    <div class="picker review-picker">${modelSelector(assignment,false)}</div>
    <p>El agente usará <code>ender-pr-review</code> para revisar la base y el HEAD actuales en un chat independiente. Los hallazgos y borradores quedarán privados. No se aprobará el PR.</p>`,
    ()=>save(c,"/api/review",{confirmed:true,assignment}));
  const confirm=$("#confirm");
  confirm.textContent="Iniciar review";
  confirm.disabled=!inCatalog(assignment);
  const picker=modal.querySelector(".review-picker");
  picker.onchange=event=>{
    const field=event.target.dataset.pick;
    assignment=readSelection(event.target);
    picker.innerHTML=modelSelector(assignment,false);
    picker.querySelector(`[data-pick="${field}"]`).focus();
    confirm.disabled=!inCatalog(assignment);
  };
}

function detail(c) {
  const s = c.scope, last = c.attempts[0];
  const brief = caseText(c);
  const available = launchInfo(c);
  const monitor=c.chat?.owner==="monitor" && c.review?.external?.chat===c.chat.id;
  const reason = monitor ? "" : c.review && c.chat?.owner==="monitor" ? "El chat del monitor se conserva aparte de los reviews." : available.reason;
  const manual = supportsPlan() ? c.manual_request : c.pending;
  const {current, steps, line} = stageProgress(c);
  let info;
  if (s.kind === "dag") info = [["DAG",s.dag],["Tarea",s.task],["Run ID",s.run]];
  else if (s.kind === "lag") info = [["DAG",s.dag],["Ventana",s.window]];
  else if (s.kind === "pr") info = [["PR",s.repo+" #"+s.number],["SHA",s.sha],["CI",({passed:"Verde",failed:"Falló",running:"En curso"})[c.ci] || "Sin datos"]];
  else info = [[kinds[s.kind],s.id]];
  if (c.support) {
    const v=c.support;
    const audience = {operator:"Usuario local",pipeline:"Pipeline",support_team:"Support",backend:"Backend",oncall:"Guardia"};
    info.push([v.group==="review"?"Review para":"Equipo",audience[v.queue] || v.queue],["Responsable",owners[v.owner]],
              ["Orígenes",v.sources.join(" · ")]);
    if(v.taken) info.push(["Toma local",utc(v.taken)]);
    if(v.linear_state) info.push(["Linear",v.linear_state+" · "+owners[v.linear_owner]]);
    if(v.notice) info.push(["Privacidad","DM · solo aviso"]);
    if(v.closed) info.push(["Estado",v.superseded?"HEAD anterior":"Solicitud cerrada"]);
  }
  const dirty = (!useSelection(c) && !same(selectedSpec(c),c.assignment)) ||
    (data.catalog && c.assignment && !inCatalog(selectedSpec(c)));
  const launch = available.actions.find(a=>launches.includes(a));
  const quick = data.interactive && (launch || Object.values(c.launch_options || {}).some(
    option=>option.actions.some(a=>launches.includes(a))));
  const button = a => `<button class="${launches.includes(a)?"primary":"secondary"}" data-action="${a}" ${sending || (dirty && launches.includes(a)) ?"disabled":""}>${icon(actions[a][1])}${actionLabel(a)}</button>`;
  const canCheck = data.native && ["investigate","resume"].includes(launch) &&
    !["decision","authorized"].includes(c.workflow?.state);
  const controls = quick ? available.actions.filter(a=>a!==launch) : available.actions;
  const problem = last?.note && ["blocked","failed","unknown"].includes(last.state);
  const links = Object.entries(c.links || {}).map(([name,url]) =>
    `<a href="${safe(url)}" target="_blank" rel="noreferrer noopener">${safe(name)}${icon("open")}</a>`).join("");
  return `<button class="text back" data-back>${icon("left")}Volver a la lista</button>
    <section class="detail-head">
      <div class="spread"><div class="section-title">${icon(s.kind)} ${kinds[s.kind]} ${s.env ? " · "+safe(s.env.toUpperCase()) : ""}</div>
        <div class="spread">${priority(c)}${followButton(c)}</div></div>
      <h2>${md.compact(c.title)}</h2>
      <div class="line">${caseTag(c, current)}${linearBadge(c)}${sources[c.source]}<i class="sep"></i><time>Observación · ${utc(c.observed_at)}</time></div>
      <div class="detail-origin">${originLabel(c)}${c.origin_at?" · UTC−6":""}</div>
      ${reviewPanel(c)}
      ${summaryPanel(c, brief)}
      ${view!==REVIEWS && c.repo && ["pr","dag","issue","support"].includes(s.kind) ?
        `<div class="work-copy"><strong>${icon("agent")} ${safe(c.project)}</strong>
        <small>Shell y MCP del perfil local · Copia por caso</small><code>${safe(c.repo)}</code></div>` : ""}
      ${problem && last.note!==brief.blocked ? `<div class="result red" role="status">${md.render(last.note)}</div>` : ""}
      ${c.permission ? `<button class="primary" data-permission="${c.permission.token}">Revisar permiso</button>` : ""}
      ${permissionReport(last, launch==="resume" && !dirty)}
      ${canCheck && launch==="resume" && last?.assignment.provider==="claude" && last.partial_answer && [...launches,"plan"].includes(last.action) ?
        `<button class="secondary" data-action="resume" data-evidence-only ${dirty || sending?"disabled":""}>
          ${icon("play")}Continuar con la evidencia reunida</button>
        <small>Claude consolidará el diagnóstico y preparará el plan en el mismo chat, sin ejecutar comandos ni consultas nuevas.</small>` : ""}
      ${quick && view!==REVIEWS ? `<div class="quick-start">
        ${picker(c)}
        ${launch ? `<div class="actions">${button(launch)}
          ${canCheck ? `<button class="secondary" data-check="${launch}" ${dirty || sending?"disabled":""}>Comprobar etapa</button>` : ""}</div>
          <small>Investigar y planificar usa dos turnos de ${providerNames[selectedSpec(c).provider]}. Se detiene antes de implementar.</small>
          ${data.native ? "<small>El agente recibe el caso con su resumen, notas e historial. Puede consultar el shell y los MCP.</small>" : ""}` :
          `<p class="agent-info">${safe(available.reason)}</p>`}
      </div>` : ""}
      ${c.historical ? '<p class="historical">La evidencia corresponde a la fecha indicada. Estado actual sin confirmar.</p>' : ""}
      ${fields(info)}
      <details class="progress"><summary>${stageLabel(c)} <span class="${current.color}">${current.label}${icon("down")}</span></summary>
        <ol>${steps.map(step=>`<li class="${step.color}" title="${step.title}"${step === current ? ' aria-current="step"' : ""}>${step.label}</li>`).join("")}</ol>
        <small>Solo «Validado» confirma recuperación.</small>
      </details>
      ${line}
      ${(brief.problem!==c.evidence && brief.status!==c.evidence) || (c.validation && brief.result!==c.validation) ?
        `<div class="evidence"><h3>Evidencia</h3>${md.render(c.evidence)}
        ${c.validation ? `<div class="proof">${icon("done")}${md.render(c.validation)}</div>` : ""}</div>` : ""}
      <div class="links"><button class="text" data-source>${icon("data")}Ver observación</button>${links}</div>
      ${Object.keys(c.destinations || {}).length ? `<div class="case-post"><h3>Publicar comentario</h3>
        <div class="actions">${Object.keys(c.destinations).map(service=>`<button class="secondary" data-comment="${safe(service)}">${safe(service)} ${icon("right")}</button>`).join("")}</div>
        <small>Revisa el destino y el texto antes de enviar.</small></div>` : ""}
    </section>
    ${checkName(last) ? `<section class="stage-report"><div class="spread"><h3>Comprobación · ${checkName(last)}</h3>${tag(last.state)}</div>
      <small>${utc(last.updated)} · La etapa se conserva</small>
      ${last.state==="completed" ? md.render(last.note,"result") : ""}</section>` : ""}
    ${flowPanel(c)}
    <section class="case-chat">
      ${quick || view===REVIEWS ? "" : picker(c)}
      ${monitor ? "" : `<div class="chat-head">${icon("agent")} ${safe(providerNames[c.chat?.assignment?.provider] || (c.chat?"Chat":"Agente"))} ${c.chat ? tag(c.chat.state) : '<span class="tag gray">Sin sesión</span>'}</div>
      ${c.chat ? `<small class="applied">${c.chat.owner==="monitor"?"Fuente":last?.effective?"Verificado":"Solicitado"} · ${safe(specLabel(c.chat.assignment))}</small>` : ""}
      ${c.chat?.id ? `<a class="thread-id" href="#chat/${c.chat.id}" data-chat>${safe(c.chat.id)}${icon("open")}</a>` : ""}
      ${openButton(c,last)}`}
      ${last?.verified ? `<div class="proof">${icon("done")}ID y turno verificados · ${utc(last.verified).slice(11)}</div>` : ""}
      ${!problem && last?.note && !((c.workflow || checkName(last)) && last.state==="completed") ? md.render(last.note,"result") : ""}
      ${!quick && reason ? `<p class="agent-info">${safe(reason)}</p>` : ""}
      ${!quick && launch ? `<div class="agent-info">${icon("shield")}${safe(specLabel(selectedSpec(c)))}</div>` : ""}
      <div class="actions">${controls.map(button).join("")}</div>
      ${claimStatus(c)}
      ${manual ? `<p class="historical">Solicitud manual pendiente · ${safe(purposes[manual.kind])} · ${utc(manual.requested)}</p>` : ""}
      ${c.attempts.length ? `<div class="links"><button class="text" data-chat>Historial de sesiones · ${c.attempts.length} ${c.attempts.length===1?"intento":"intentos"}${icon("right")}</button></div>` : ""}
    </section>
    ${data.catalog && !c.pending && !c.locked && c.workflow?.state!=="authorized" && !c.historical && !c.support?.notice && !c.support?.closed && c.stage!=="validated" ?
       `<details class="gates requests"><summary>Solicitar autorización local</summary>
       <div>${["implementation",...(c.review?[]:["review"]),"merge","deploy",...(s.kind==="dag"?["clear"]:[])].map(k=>`<button data-propose="${k}">${purposes[k]}</button>`).join("")}</div>
       Queda en Necesita decisión. No se ejecuta ni se publica.</details>` : ""}
    <details class="gates future"><summary>Permisos y acciones futuras</summary>
      <div>${["Acknowledge","Clear","Retry","Aprobar","Merge","Deploy"].map(a=>`<button disabled>${a}</button>`).join("")}</div>
      Estas operaciones no están habilitadas.
    </details>`;
}
const modal = $("#modal");
function dialog(title, body, accept) {
  modal.onchange=null;
  modal.innerHTML = `<div class="spread"><h2 id="dialog-title">${title}</h2>
    <button class="icon" aria-label="Cerrar" data-dismiss>${icon("close")}</button></div>${body}`;
  if (accept) {
    modal.insertAdjacentHTML("beforeend", `<div class="actions"><button class="secondary" data-dismiss>Volver</button>
      <button class="primary" id="confirm">Confirmar</button></div>`);
    $("#confirm").onclick = () => { modal.close(); accept(); };
  }
  modal.showModal();
  md.diagrams(modal);
}
function historyFor(c, id = c.chat?.id) {
  if (id) history.replaceState(null, "", "#chat/" + id);
  const notice = c.chat?.owner === "monitor" ? "Chat observado por el monitor. No se ha consultado ni reanudado desde este panel."
    : "Historial del registro local. Verificar el ID relee el turno sin enviar mensajes.";
  dialog("Historial de sesiones", `<p>${md.compact(c.title)}</p><code class="history-id">${safe(id || "ID no confirmado")}</code>
    <p>${notice}</p>${c.attempts.map(a=>`<div class="attempt"><div class="spread">
      <h3>${checkName(a) ? "Comprobación · "+checkName(a) : a.action==="implement"?"Implementación":a.action==="plan"?"Plan":a.action==="resume"?"Continuación":"Investigación"} · #${a.id}</h3>${tag(a.state)}</div>
      <small>${a.effective?"Verificado":"Solicitado"} · ${safe(specLabel(a.assignment))}</small>
      <small>Chat · ${a.chat ? `<a href="#chat/${safe(a.chat)}" data-history="${safe(a.chat)}"><code>${safe(a.chat)}</code></a>` : "Sin ID"}</small>
      <small>Inicio · ${utc(a.started)}</small><small>Último cambio · ${utc(a.updated)}</small>
      ${a.turn ? `<small>Turno · <code>${safe(a.turn)}</code></small>` : ""}
      ${a.verified ? `<small>Lectura verificada · ${utc(a.verified)}</small>` : ""}
      ${openButton(c,a)}
      ${a.plan ? planText(a.plan) : a.note ? md.render(a.note,"result") : ""}
      ${permissionReport(a)}</div>`).join("")}`);
}
modal.onclose = () => { if (/^#(chat|live)\//.test(location.hash)) history.replaceState(null,"","/"); };
function observation(c) {
  const {attempts, actions, reason, permission, review, live, ...snapshot} = c;
  dialog("Observación local", `<p>${sources[c.source]} · ${utc(c.observed_at)}</p>
    ${fields([["Primera señal",utc(c.first_seen)],["Identidad",c.key]])}
    ${md.code(JSON.stringify(snapshot,null,2),"json")}`);
}
function openLink() {
  const chat = location.hash.slice(1);
  if (data && chat==="decisions") {
    $(`[data-view="${DECISIONS}"]`).click();
    history.replaceState(null,"","/");
    return;
  }
  if (data && (chat==="reviews" || chat.startsWith("reviews/"))) {
    view=REVIEWS;
    selected=data.cases.find(c=>inView(c,REVIEWS) && c.id===chat.slice(8))?.id;
    document.body.classList.toggle("focused",Boolean(selected));
    filter=""; $("#search").value="";
    render();
    history.replaceState(null,"","/");
    return;
  }
  if (!data || !/^(chat|live)\//.test(chat)) return;
  const byChat=a=>a.chat===chat.slice(5);
  const c = data.cases.find(item=>item.chat?.id===chat.slice(5) || item.attempts.some(byChat) || item.review?.history.some(byChat) || item.review?.external?.chat===chat.slice(5));
  if (!c) return notify("El chat no está vinculado a este panel.");
  if (!matchesLinear(c)) linearSelection.add(norm(linearStatus(c)));
  const review=c.review?.history.find(byChat);
  const external=c.review?.external?.chat===chat.slice(5) && !(review && reviewing(c));
  view = (review || external) && inView(c,REVIEWS) ? REVIEWS : views.findIndex((_,i)=>inView(c,i));
  filter = ""; $("#search").value = ""; selected = c.id;
  render();
  document.body.classList.add("focused");
  if (external && (!review || chat.startsWith("live/"))) return watchChat(chat.slice(5),c);
  if (chat.startsWith("live/") && (review || (c.chat?.owner==="local" && c.chat.id===chat.slice(5) && active(c)))) {
    return watchChat(chat.slice(5));
  }
  if (review) return dialog("Review #"+review.id,reviewBadge(review)+reviewResult(review,false,false));
  historyFor(c,chat.slice(5));
}
window.addEventListener("hashchange", openLink);

async function api(path, body) {
  const response = await fetch(path, {
    method:body ? "POST" : "GET", cache:"no-store",
    headers:body ? {"Content-Type":"application/json"} : undefined,
    body:body ? JSON.stringify(body) : undefined
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || "No se recibió confirmación.");
  return result;
}
async function skillDialog(c, action) {
  let skills;
  try { skills = await api("/api/skills"); }
  catch (error) { return notify(error.message); }
  if (modal.open) return;
  const options = skills.filter(s=>!c || s.check).map(s=>
    `<option value="${s.stage}" ${c && phase(c)===s.stage?"selected":""}>${stages[s.stage]}</option>`).join("");
  const selector = `<label>Etapa<select id="skill-stage">${options}</select></label>`;
  if (c) {
    const spec = selectedSpec(c);
    dialog("Comprobar etapa", `<p>${md.compact(c.title)}</p>
      <div class="skill-editor">${selector}</div>
      <p>Un turno de consulta con ${safe(specLabel(spec))}. El agente recibe el contexto y el historial del caso.
      La comprobación no avanza la etapa ni ejecuta un merge o un deploy.</p>
      <div class="preview" id="skill-preview"></div>`,
      ()=>send(c,action,true,undefined,spec,$("#skill-stage").value));
    $("#confirm").textContent = "Comprobar etapa";
    const select = $("#skill-stage");
    select.onchange = () => {
      $("#skill-preview").innerHTML = md.render(skills.find(s=>s.stage===select.value).body);
      md.diagrams($("#skill-preview"));
    };
    select.onchange();
    return;
  }
  dialog("Skills por etapa", `<div class="skill-editor summary-form">
    <p>Las ediciones se guardan en este Mac y se aplican a los próximos turnos de todos los casos.
    Los permisos y el formato de respuesta los controla el panel.</p>
    <div class="spread">${selector}<small id="skill-version"></small></div>
    <small id="skill-use"></small>
    <div class="editor-tabs"><button aria-pressed="true">Escribir</button><button aria-pressed="false">Vista previa</button></div>
    <textarea aria-label="Instrucciones en Markdown" rows="13" spellcheck="false"></textarea>
    <div class="preview" hidden></div>
    <p role="status"></p>
    <div class="actions"><button class="secondary" data-reset-skill>Restaurar original</button>
      <button class="primary" data-save-skill>Guardar skill</button></div>
  </div>`);
  const editor = modal.querySelector(".skill-editor");
  const select = editor.querySelector("select"), input = editor.querySelector("textarea");
  const status = editor.querySelector("[role=status]"), preview = editor.querySelector(".preview");
  const tabs = [...editor.querySelectorAll(".editor-tabs button")];
  const reset = editor.querySelector("[data-reset-skill]"), save = editor.querySelector("[data-save-skill]");
  const current = () => skills.find(s=>s.stage===select.value);
  function showPreview(show) {
    input.hidden = show;
    preview.hidden = !show;
    tabs.forEach((tab,i)=>tab.setAttribute("aria-pressed", String(i===Number(show))));
    if (show) {
      preview.innerHTML=md.render(input.value);
      md.diagrams(preview);
    }
  }
  function sync() {
    const dirty = input.value !== current().body;
    select.disabled = dirty;
    save.disabled = !dirty || !input.value.trim();
    reset.disabled = !current().custom && !dirty;
    status.textContent = dirty ? "Guarda o restaura antes de cambiar de etapa." : "";
  }
  function loadSkill() {
    const skill = current();
    editor.querySelector("#skill-version").textContent = skill.custom ? "Personalizada · v"+skill.version : "Original";
    editor.querySelector("#skill-use").textContent = skill.check ? "Desde Comprobar etapa · Un turno de consulta." :
      skill.stage==="implementation" ? "Se usa al autorizar el plan para esta copia local." :
      skill.stage==="plan" ? "Segundo turno del mismo chat · Puede consultar el shell y los MCP." :
      "Primer turno de Investigar y planificar.";
    input.value = skill.body;
    showPreview(false);
    sync();
  }
  async function persist(body) {
    const skill = current();
    select.disabled = save.disabled = reset.disabled = input.disabled = true;
    try {
      const saved = await api("/api/skills", {stage:skill.stage, version:skill.version, body});
      Object.assign(skill, saved);
      loadSkill();
      status.textContent = body===null ? "Skill original restaurada." : "Skill guardada en este Mac.";
    } catch (error) {
      sync();
      status.textContent = error.message;
    } finally { input.disabled=false; }
  }
  tabs.forEach((tab,i)=>tab.onclick=()=>showPreview(i===1));
  input.oninput = sync;
  select.onchange = loadSkill;
  save.onclick = ()=>persist(input.value);
  reset.onclick = ()=>{
    if (confirm("¿Restaurar la skill original de "+stages[select.value]+" y descartar las ediciones?")) persist(null);
  };
  loadSkill();
}

function accessHelp() {
  const checked = data.checked || [];
  dialog("Conexiones", `
    <h3>OpenAI · Codex</h3><p>${checked.includes("codex") ?
      "El panel usa tu perfil verificado de Codex." :
      data.connecting ? "Sigue las instrucciones de la Terminal para terminar la conexión." :
      data.native ? "Comprueba que Codex CLI tenga una sesión abierta y acceso al modelo seleccionado." : "Abre Conectar Codex.command en el Mac para verificar el perfil del panel. La comprobación consume cuota."}</p>
    ${data.check?.chat ? `<p>Última comprobación · ${safe(data.check.state==="completed" ? "Completada" : data.check.note)}</p><code>${safe(data.check.chat)}</code>` : ""}
    <h3>Claude</h3><p>${data.claudeCode ?
      "Claude Code está instalado. Selecciona Claude en el caso. La CLI usará su sesión del Mac al iniciar y comprobará el acceso al modelo elegido." :
      checked.includes("claude") ? "Espacio de API habilitado." : "Claude Code no está disponible en este panel."}</p>
    ${data.passive ? '<p>Este servidor está en modo consulta.</p>' :
      '<h3>Cómo iniciar</h3><p>Elige un caso y pulsa <b>Investigar y planificar</b>. El agente investiga el caso y se detiene en <b>Necesita decisión</b>. Los dos turnos consumen cuota del proveedor elegido.</p>'}`);
}
function reportDag() {
  const select = (field,label,options) => `<label>${label}<select name="${field}" required>${Object.entries(options).map(([v,t])=>`<option value="${v}">${t}</option>`).join("")}</select></label>`;
  const input = (name,label,length) => `<label>${label}<input name="${name}" required maxlength="${length}" autocomplete="off" spellcheck="false"></label>`;
  dialog("Registrar fallo de DAG", `<p>Solo para una tarea nueva que acabas de comprobar en la fuente. Se guarda en este Mac con la hora actual. No inicia agentes.</p>
    <form id="report" class="report">
      ${select("env","Entorno",{"":"Selecciona…",staging:"Staging",prod:"Producción"})}
      ${select("state","Estado",{"":"Selecciona…",failed:"Fallo",upstream_failed:"Falló una dependencia",timed_out:"Timeout"})}
      ${input("dag","DAG",150)}${input("task","Tarea",150)}${input("run","Run ID completo",200)}
      ${select("pod","Pod",{unknown:"Sin confirmar",running:"En curso",succeeded:"Finalizado con éxito",failed:"Falló",missing:"No encontrado"})}
      ${select("checkpoint","Datos",{unknown:"Sin confirmar",advanced:"Avanzaron",unchanged:"Sin cambios",partial:"Parciales"})}
      <p role="alert" hidden></p><button class="primary">Guardar observación</button>
    </form>`);
  const form = $("#report");
  form.onsubmit = async e => {
    e.preventDefault();
    if (sending) return;
    const {env,dag,task,run,state,pod,checkpoint} = Object.fromEntries(new FormData(form));
    sending=true; form.querySelector("button").disabled=true;
    try {
      const result = await api("/api/report-dag", {scope:{kind:"dag",env,dag,task,run},
        signals:{task:state,pod,checkpoint},confirmed:true});
      selected=result.id; view=0; draft=undefined; filter=""; $("#search").value="";
      document.body.classList.add("focused");
      modal.close(); window.scrollTo(0,0);
      notify("Observación guardada. Pulsa Investigar y planificar para iniciar el agente.");
    } catch(error) {
      const message=form.querySelector("[role=alert]");
      message.textContent=error.message; message.hidden=false;
    } finally { sending=false; form.querySelector("button").disabled=false; await refresh(true); }
  };
}
let pendingRefresh = false;
async function refresh(force=false) {
  if (loading) { pendingRefresh ||= force; return; }
  clearTimeout(nextPoll);
  loading = true;
  try {
    const fresh = await api("/api/board");
    if (fresh.demo) throw new Error("Solo se admite el panel de trabajo.");
    const minute = Math.floor(Date.now()/60000);
    const changed = force || lastMinute!==minute || JSON.stringify(data) !== JSON.stringify(fresh);
    const selectedCase = fresh.cases.find(c=>c.id===selected);
    const flow = selectedCase?.workflow;
    const previous = data?.cases.find(c=>c.id===selected);
    if (view===2 && flow && !active(selectedCase) && needs(selectedCase) && flow.state!=="authorized"
        && (previous?.workflow?.state!==flow.state || previous?.workflow?.investigation!==flow.investigation)) {
      view=DECISIONS; filter=""; $("#search").value="";
      notify(flow.state==="decision" ? "Plan listo. Revisa la propuesta antes de autorizar." : "El flujo se detuvo. Revisa el último turno.");
    }
    data = fresh; lastMinute = minute;
    const restored = !$("#alert").hidden;
    $("#alert").hidden = true;
    $("#updated").textContent = "Panel actualizado " + utc(Date.now()/1000).slice(11);
    if (changed || restored) { render(); updateWatch(); }
    if (pendingLink) { pendingLink = false; openLink(); }
  } catch (err) {
    $("#loader").hidden = true;
    updateWatch(true);
    $("#alert").textContent = "Sin conexión al panel. Si el servidor está detenido, haz doble clic en Abrir.command en el Mac.";
    $("#alert").hidden = false;
    document.querySelectorAll("[data-review],[data-reuse-review],[data-cancel-review],[data-action],[data-authorize],[data-report],[data-follow],[data-check],[data-skills],[data-permission],[data-desktop]").forEach(b=>b.disabled=true);
  } finally {
    loading = false;
    if (pendingRefresh) { pendingRefresh = false; refresh(true); }
    else nextPoll = setTimeout(refresh, data?.cases.some(c => reviewing(c) || c.review?.external?.state==="active" || ["starting","running"].includes(c.chat?.state)) ? (data.demo?200:900) : 12000);
  }
}
async function toggleFollow(button) {
  const id = button.dataset.follow;
  const following = button.getAttribute("aria-pressed") !== "true";
  const target = button.closest("#detail") ? "#detail" : "#list";
  const selector = `[data-follow="${id}"]`;
  document.querySelectorAll(selector).forEach(b=>b.disabled=true);
  try {
    await api("/api/following", {id, following});
    notify(following ? "Añadido a Seguimiento" : "Quitado de Seguimiento");
  } catch (error) { notify(error.message); }
  await refresh(true);
  if (document.activeElement === document.body) {
    ($(`${target} ${selector}`) || $("nav [aria-current]"))?.focus({preventScroll:true});
  }
}
async function send(c, action, confirmed, steps, assignment, check, evidenceOnly) {
  if (sending) return;
  sending = true;
  document.querySelectorAll("[data-action],[data-check]").forEach(b=>b.disabled=true);
  try {
    const workflow = supportsPlan() && launches.includes(action) ? "investigate_plan" : undefined;
    await api("/api/action", {id:c.id, revision:c.revision, chat:c.chat?.id || null, action, confirmed,steps,workflow,assignment,check,
      evidence_only:evidenceOnly});
    if (workflow) draft=undefined;
    if (!check && selected===c.id && (workflow || ["take","take_investigate"].includes(action))) {
      view=2; filter=""; $("#search").value="";
    }
    notify(check ? "Comprobación solicitada · " + stages[check] : ({investigate:"Investigación iniciada", resume:"Continuación solicitada", cancel:"Cancelación solicitada",
      inspect:"ID y turno verificados", take:"Tomada localmente", take_investigate:"Tomada localmente · investigación reservada",
      restart:"Nuevo chat solicitado",prepare_claim:"Solicitud registrada · falta conector autorizado"})[action]);
  } catch (error) { notify(error.message); }
  finally { sending = false; await refresh(true); }
}
async function act(c, action) {
  const assignment = supportsPlan() && launches.includes(action) ? selectedSpec(c) : undefined;
  if (action==="inspect") return send(c,action,false,undefined,assignment);
  if (assignment && data.interactive) return send(c,action,true,undefined,assignment);
  const claim=["take","take_investigate","prepare_claim"].includes(action);
  const external=claim ? c.claims.filter(x=>x.state==="available") : [];
  const message = action === "cancel" ? "Solo se interrumpirá el turno local del panel."
    : (action === "restart" ? "Se creará un chat distinto y se conservará el anterior. No se transferirá su conversación. " :
       action==="resume" || (action==="take_investigate" && c.chat?.id) ? "Se comprobará y continuará el mismo chat. " : "") +
      (claim ? "Usuario local figurará como responsable local. " : "") +
      (assignment ? "Dos turnos de investigación y plan en el mismo chat. Se detendrá antes de implementar. " : "") +
      (launches.includes(action) ? `<b>${safe(specLabel(assignment || c.assignment))}</b> · Solo señales estructuradas. Sin logs, nombres de cliente ni acceso al origen.` : "");
  const steps = external.map(x=>`<label class="confirm-step"><input type="checkbox" value="${x.step}">
      <span>${x.step==="Slack" ? "Preparar 👀 (eyes) de Usuario en #"+safe(c.support.channel)+" · mensaje original" :
        "Preparar asignación de "+safe(c.scope.id)+" en Linear a Usuario local"}
      <a href="${safe(x.url)}" target="_blank" rel="noopener noreferrer">${safe(x.url)}</a></span></label>`).join("");
  dialog(actionLabel(action), `<p>${md.compact(c.title)}</p><code>${safe(c.key)}</code><p>${message}</p>
      ${c.chat?.id ? `<code>${safe(c.chat.id)}</code>` : ""}
      ${steps ? "<p>Sin conector de escritura autorizado. Cada opción solo registra una solicitud local para Observer. Requiere releer identidad, destino y estado antes de actuar.</p>"+steps : ""}
      ${claim ? claimStatus(c) : ""}`,
      () => send(c,action,true,claim ? [...modal.querySelectorAll("input[value]:checked")].map(el=>el.value) : undefined,assignment));
  if(action==="prepare_claim") {
    $("#confirm").disabled=true;
    modal.onchange=()=>$("#confirm").disabled=!modal.querySelector("input:checked");
  } else modal.onchange=null;
}
document.addEventListener("click", event => {
  if (data?.demo && event.target.closest('a[target="_blank"]')) { event.preventDefault(); return notify("Enlace ficticio de la demo"); }
  const el = event.target.closest("button, a[data-chat], a[data-history]");
  if (!el || el.disabled) return;
  const d = el.dataset, c = data?.cases.find(item=>item.id===selected);
  if (d.follow) return toggleFollow(el);
  if (el.id==="linearFilter" || "chooseLinear" in d) return chooseLinear();
  if (el.id==="groupDates") {
    grouped=!grouped;
    localStorage.setItem("desk.group",grouped?"yes":"no");
    return render();
  }
  if (d.bucket) {
    const key=foldKey(d.bucket);
    const folds=filter || $("#search").value.trim() ? searchFolds : folded;
    if (folds.has(key)) folds.delete(key); else folds.add(key);
    render();
    $(`[data-bucket="${d.bucket}"]`)?.focus({preventScroll:true});
    return;
  }
  if (d.watchExternal) return watchChat(d.watchExternal,c);
  if ("review" in d || "cancelReview" in d || "reuseReview" in d) return requestReview(c,"cancelReview" in d,"reuseReview" in d);
  if ("finding" in d) {
    const attempt=c.review.history[0];
    return composeComment(c,"GitHub",attempt.report.findings[d.finding].draft,attempt.id);
  }
  if (d.comment) return composeComment(c, d.comment);
  if ("editSummary" in d) return editSummary(c);
  if ("skills" in d) return skillDialog();
  if (d.check) return skillDialog(c, d.check);
  if (d.watch) return watchChat(d.watch);
  if (d.record) {
    const owner=watchedCase(d.record);
    if (owner) {
      const review=owner.review?.history.find(a=>a.chat===d.record);
      if (review) return dialog("Review #"+review.id,reviewBadge(review)+reviewResult(review,false,false));
      historyFor(owner,d.record);
    }
    return;
  }
  if (d.desktop) return openDesktop(el);
  if (d.permission) return reviewPermission(d.permission);
  if ("access" in d) return accessHelp();
  if ("report" in d) return reportDag();
  if ("dismiss" in d) return modal.close();
  if (d.history) {
    event.preventDefault();
    history.replaceState(null,"","#chat/"+d.history);
    modal.querySelector(".history-id").textContent=d.history;
    return;
  }
  if (el.id==="refresh") return refresh(true);
  if ("chat" in d) { event.preventDefault(); return historyFor(c); }
  if ("source" in d) return observation(c);
  if ("discard" in d) { draft=undefined; return render(); }
  if ("save" in d) return save(c,"/api/assignment",{assignment:draft.spec});
  if ("authorize" in d && data.native && ["decision","authorized"].includes(c.workflow?.state)) {
    dialog("Autorizar e implementar", `<p>${md.compact(c.title)}</p>
      <p>${safe(specLabel(c.chat.assignment))}</p><code class="history-id">${safe(c.chat.id)}</code>
      <p>Se modificarán archivos y se ejecutarán pruebas en la copia local del caso.</p>
      <code class="history-id">${safe(c.repo)}</code>
      ${planText(c.workflow.plan,"Plan #"+c.workflow.planning)}
      <p>Esta acción no autoriza publicaciones, cambios en producción ni despliegues.</p>`,
      ()=>save(c,"/api/decision",{planning:c.workflow.planning, chat:c.chat.id, confirmed:true, execute:true}));
    $("#confirm").textContent="Autorizar e implementar";
    return;
  }
  if ("authorize" in d && c.workflow?.state==="decision") {
    return dialog("Registrar autorización", `<p>${md.compact(c.title)}</p><code>${safe(c.key)}</code>
      <h3>Plan #${c.workflow.planning}</h3>${md.render(c.workflow.plan.objetivo)}
      <p>La autorización de implementación se guarda solo para este plan en tu Mac. No se ejecutará ninguna acción ni se enviará una aprobación externa.</p>`,
      ()=>save(c,"/api/decision",{planning:c.workflow.planning, confirmed:true}));
  }
  if (d.propose) return dialog("Solicitar "+safe(purposes[d.propose]),`<p>${md.compact(c.title)}</p><code>${safe(c.key)}</code><p>Solo registra una decisión pendiente en tu Mac. Ningún agente ejecutará esta acción.</p>`,
    ()=>save(c,"/api/request",{kind:d.propose}));
  if ("evidenceOnly" in d) return send(c,"resume",true,undefined,selectedSpec(c),undefined,true);
  if (d.action) return act(c,d.action);
  if (d.case) {
    selected = d.case;
    render();
    document.body.classList.add("focused");
    if (compact.matches) { window.scrollTo(0,0); $("#detail").focus({preventScroll:true}); }
    else $("button[aria-pressed=true].row")?.focus({preventScroll:true});
    return;
  }
  if ("back" in d) {
    document.body.classList.remove("focused");
    $("button[aria-pressed=true].row")?.focus();
    return;
  }
  if ("view" in d || "clear" in d) {
    if ("view" in d) view = Number(d.view);
    filter = ""; $("#search").value = "";
  } else if (d.filter) filter = filter===d.filter ? "" : d.filter;
  else return;
  searchFolds.clear();
  selected = undefined;
  document.body.classList.remove("focused");
  window.scrollTo(0,0);
  render();
});
$("#search").oninput = () => { searchFolds.clear(); render(); };
$("#sort").onchange = render;
refresh();

// Drafts are literal text. Bind the final click to the verified account, text and destination.
function composeComment(c, service, draftText="", reviewAttempt) {
  const url = c.destinations[service];
  dialog("Comentar en "+service, `<a class="history-id" href="${safe(url)}" target="_blank" rel="noopener noreferrer">${safe(url)}</a>
    <form class="comment-form">
      <label>Comentario<textarea name="text" maxlength="4000" rows="7" required autofocus></textarea></label>
      <p role="status"></p>
      <div class="actions"><button type="button" class="secondary" data-dismiss>Cancelar</button>
      <button type="submit" class="primary">Revisar envío</button></div>
    </form>`);
  const form=modal.querySelector("form");
  const input=form.elements.text, status=form.querySelector('[role="status"]');
  const next=form.querySelector('[type="submit"]');
  input.value=draftText;
  let preview;
  input.oninput=()=>{
    preview=undefined;
    next.textContent="Revisar envío";
    status.textContent="";
  };
  form.onsubmit=async event=>{
    event.preventDefault();
    if (next.disabled || !input.value.trim()) return;
    const post=Boolean(preview);
    const body={id:c.id,revision:c.revision,service,text:input.value,review_attempt:reviewAttempt};
    if (post) Object.assign(body,{token:preview.token,confirmed:true});
    next.disabled=input.readOnly=true;
    status.textContent=post ? "Enviando…" : "Comprobando cuenta y destino…";
    try {
      const result=await api("/api/comment", body);
      if (post) {
        if (!result.sent) throw new Error("Envío sin confirmar. Comprueba el destino.");
        if (!form.isConnected || !modal.open) return notify("Comentario publicado en "+service);
        form.innerHTML=`<p>Comentario publicado.</p><a class="history-id" target="_blank" rel="noopener noreferrer" href="${safe(result.url)}">Ver en ${safe(service)} ${icon("open")}</a>`;
        return;
      }
      if (result.url!==url || result.service!==service || result.text!==input.value) throw new Error("El destino cambió. Revisa el caso.");
      preview=result;
      status.textContent="Enviarás este texto como "+result.account+" al destino indicado. Editarlo requiere otra revisión.";
      next.textContent="Enviar a "+service;
    } catch (error) {
      input.oninput();
      status.textContent=error.message;
    } finally {
      next.disabled=input.readOnly=false;
    }
  };
  input.focus();
}
