// PdM 설비보전 데모 화면. 조회 API와 액션 API만 부르고, 권한 판단은 모두 서버에 맡긴다.
// 사용자를 바꾸면 X-User-Id만 바뀐다. 화면은 같은 버튼을 보여 주고, 막는 것은 서버다.

const NOW = new Date("2016-01-01T06:00:00");
const COMPS = ["comp1", "comp2", "comp3", "comp4"];
const ROLE = { MANAGER: "설비관리자", MECHANIC: "정비사", FIELD_WORKER: "현장 작업자", VENDOR: "협력사" };
const STATUS = { RUNNING: "가동", DOWN: "정지", MAINTENANCE: "정비 중", READY: "재가동 대기" };
const ACTION = { restartMachine: "재가동", createWorkOrder: "작업지시 생성", completeReplacement: "교체 완료", requestInspection: "점검 요청" };
const RESULT = { ALLOWED: "허용", DENIED: "거부", ERROR: "오류" };
const WO_TYPE = { CORRECTIVE: "고장 수리", PREVENTIVE: "예방 정비" };
const WO_STATUS = { OPEN: "진행 중", DONE: "완료", CANCELED: "취소" };
const IR_STATUS = { REQUESTED: "요청", CONVERTED: "작업지시 전환", CLOSED: "종료" };
const RULE = { RECENT_ERROR_NOT_REPLACED: "이상 에러 뒤 미교체", REPLACED_OVER_90_DAYS: "교체 후 90일 초과" };
const SENSORS = [["vibration", "진동", ""], ["volt", "전압", "V"], ["rotate", "회전", "rpm"], ["pressure", "압력", ""]];
// 화면에 보이는 이름. 데이터(raw.users)는 그대로 두고, 데모에서 역할이 바로 읽히도록 여기서만 바꾼다
const DISPLAY_NAME = { fw1: "김현장", mgr1: "이관리", mech1: "박정비", mech2: "최정비", venA: "한벤더" };
const VENDOR_MODELS = { model1: 1, model2: 1, model3: 2, model4: 2 };

const state = { user: localStorage.getItem("pdm.user") || "mgr1", users: [], me: null, notice: null };
const view = document.getElementById("view");

// ---------------------------------------------------------------------------
// 공통

const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const fmt = (iso, short = false) => (iso ? (short ? iso.slice(5, 16) : iso.slice(0, 16)).replace("T", " ") : "-");
const days = (iso) => Math.floor((NOW - new Date(iso)) / 86400000);
const icon = (d) => `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">${d}</svg>`;
const dot = (s) => `<span class="st ${esc(s)}"><i></i></span>`;
const st = (s) => `<span class="st ${esc(s)}"><i></i>${esc(STATUS[s] || s)}</span>`;
const risk = (r) => `<span class="risk ${esc(r)}">${esc(r)}</span>`;
const tag = (code, label) => `<span class="tag ${esc(code)}">${esc(label || code)}</span>`;
const userName = (id) => { const u = state.users.find((x) => x.id === id); return u ? `${u.properties.name}` : id || "-"; };
// 감사 로그의 기록 시각(실제 시각)은 보는 사람의 시간대로 보여 준다. 업무 시각은 기준 시각 그대로다
const localTime = (iso, full = false) => {
  if (!iso) return "-";
  const d = new Date(iso), p = (n) => String(n).padStart(2, "0");
  const t = `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
  return full ? `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${t}` : t;
};
const lockIcon = icon('<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>');
const lock = `<span class="masked">${icon('<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>')}비공개</span>`;

// 화면 조회는 그 화면의 signal로 묶는다. 새 화면이 열리면 route()가 이전 화면의 요청을 끊어서,
// 늦게 온 이전 사용자의 응답이 새 화면을 덮지 못한다 (액션 POST는 끊지 않는다)
async function api(path, { method = "GET", body, user = state.user, signal = method === "GET" ? state.signal : undefined } = {}) {
  const res = await fetch(path, {
    method,
    signal,
    headers: { "X-User-Id": user, ...(body ? { "Content-Type": "application/json" } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  return { ok: res.ok, status: res.status, data };
}
const items = async (path) => { const r = await api(path); return r.ok ? r.data.items : []; };
const total = async (path) => { const r = await api(path); return r.ok ? r.data.total : 0; };
const isVendor = () => state.me?.properties.role === "VENDOR";
const reasons = (rs) => (rs || []).map((r) => r.rule === "REPLACED_OVER_90_DAYS"
  ? `${r.comp} 교체 후 ${r.days}일`
  : `${r.comp} 이상 에러(${r.errorType}, ${fmt(r.errorAt, true)}) 뒤 미교체`).join(" · ");

function toast(text) {
  const el = document.createElement("div");
  el.className = "toast"; el.setAttribute("role", "status"); el.textContent = text;
  document.body.append(el); setTimeout(() => el.remove(), 2600);
}

// 주소를 바꾸면 hashchange가 화면을 그린다. 주소가 같을 때만 직접 그린다 (두 번 그리면 알림이 사라진다)
function go(hash) {
  if (hash && location.hash !== hash) location.hash = hash;
  else route();
}

// 액션을 보내고 결과를 다음 화면 위에 띄운다. 거부도 감사 로그 번호가 있다
async function act(name, body, back) {
  const r = await api(`/actions/${name}`, { method: "POST", body });
  const d = r.data;
  state.notice = {
    good: d.result === "ALLOWED",
    title: d.result === "ALLOWED"
      ? `${ACTION[name]} 완료`
      : `${ACTION[name]} 요청이 거부되었습니다 · ${d.reasonCode || r.status}`,
    text: d.result === "ALLOWED" ? (d.message || "") : (d.message || ""),
    actionId: d.actionId,
  };
  closeDialog();
  go(back);
}

function noticeHtml() {
  const n = state.notice; state.notice = null;
  if (!n) return "";
  const link = n.actionId ? `<a href="#/audit/${n.actionId}">감사 로그 #${n.actionId}</a>` : "";
  return `<div class="notice ${n.good ? "good" : "bad"}" role="${n.good ? "status" : "alert"}">
    <div><b>${esc(n.title)}</b>${esc(n.text)} ${link}</div>
    <button class="close" aria-label="알림 닫기" onclick="this.parentElement.remove()">${icon('<path d="M6 6l12 12M18 6 6 18"/>')}</button></div>`;
}

// ---------------------------------------------------------------------------
// 대화상자

function dialog(title, bodyHtml, submitLabel, onSubmit) {
  const root = document.getElementById("dialog-root");
  root.innerHTML = `<div class="scrim"><form class="dialog" role="dialog" aria-modal="true" aria-labelledby="dlg-title">
    <h2 id="dlg-title">${esc(title)}</h2><div class="body">${bodyHtml}</div>
    <div class="actions"><button type="button" class="btn" data-close>취소</button><button class="btn primary">${esc(submitLabel)}</button></div>
  </form></div>`;
  const form = root.querySelector("form");
  form.querySelector("[data-close]").onclick = closeDialog;
  root.querySelector(".scrim").onclick = (e) => { if (e.target.classList.contains("scrim")) closeDialog(); };
  form.onkeydown = (e) => { if (e.key === "Escape") closeDialog(); };
  form.onsubmit = (e) => { e.preventDefault(); onSubmit(new FormData(form)); };
  (form.querySelector("input, select, textarea") || form.querySelector(".primary")).focus();
}
function closeDialog() { document.getElementById("dialog-root").innerHTML = ""; }

function inspectionDialog(machineId) {
  dialog(`점검 요청 · 설비 #${machineId}`,
    `<label class="field">사유<textarea name="reason" required>운전 중 진동과 소음이 평소보다 큼</textarea></label>`,
    "요청", (f) => act("requestInspection", { machineId, reason: f.get("reason") }, `#/machines/${machineId}`));
}
function restartDialog(machineId) {
  dialog(`재가동 · 설비 #${machineId}`, `<p style="margin:0">설비 #${machineId}을(를) 다시 가동합니다.</p>`,
    "재가동", () => act("restartMachine", { machineId }, `#/machines/${machineId}`));
}
function completeDialog(wo, back) {
  dialog(`교체 완료 · WO-${wo.id}`,
    `<dl class="kv"><dt>설비</dt><dd class="num">#${wo.properties.machineId}</dd><dt>부품</dt><dd>${esc(wo.properties.comp)}</dd><dt>담당</dt><dd>${esc(userName(wo.properties.assigneeId))}</dd></dl>`,
    "교체 완료", () => act("completeReplacement", { workOrderId: wo.id }, back));
}

// ---------------------------------------------------------------------------
// 화면: 설비 현황

async function overview() {
  const [machines, errAgg, fail30, recent, openFailures] = await Promise.all([
    items("/objects/Machine?limit=100"),
    api("/aggregates/ErrorEvent?datetime__gt=2015-12-25T06:00:00"),
    api("/aggregates/FailureEvent?datetime__gt=2015-12-02T06:00:00"),
    items("/objects/ErrorEvent?datetime__gt=2015-12-31T06:00:00&sort=-datetime&limit=8"),
    items("/objects/FailureEvent?isResolved=false&sort=-datetime&limit=100"),
  ]);
  const count = (k, v) => machines.filter((m) => m.derived[k] === v).length;
  const by = Object.fromEntries(Object.keys(STATUS).map((s) => [s, count("status", s)]));
  const high = machines.filter((m) => m.derived.riskLevel === "HIGH").sort((a, b) => b.derived.errorCount7d - a.derived.errorCount7d);
  const attention = machines.filter((m) => m.derived.status !== "RUNNING");
  const failsOf = (id) => openFailures.filter((f) => f.properties.machineId === id).map((f) => f.properties.comp);
  const filter = sessionStorage.getItem("pdm.floor") || "all";
  const shown = (m) => filter === "all" || String(VENDOR_MODELS[m.properties.model]) === filter;

  view.innerHTML = `${noticeHtml()}
  <div class="page-head"><h1>설비 현황</h1><span class="meta">1공장 · 가공 라인 A · ${machines.length}대</span>
    <div class="tools"><a class="btn" href="#/machines">설비 목록</a></div></div>
  <div class="strip" role="list">
    ${[["가동", by.RUNNING, "", "RUNNING"], ["정비 중", by.MAINTENANCE, "", "MAINTENANCE"], ["재가동 대기", by.READY, "", "READY"], ["정지", by.DOWN, "down", "DOWN"]]
      .map(([k, v, c, s]) => `<div role="listitem"><div class="k">${dot(s)}${k}</div><div class="v ${by.DOWN && c ? c : ""}">${v}</div></div>`).join("")}
    <div role="listitem"><div class="k">위험 HIGH</div><div class="v high">${high.length}</div></div>
    <div role="listitem"><div class="k">위험 MEDIUM</div><div class="v">${count("riskLevel", "MEDIUM")}</div></div>
    <div role="listitem"><div class="k">에러 7일</div><div class="v">${errAgg.ok ? errAgg.data.items[0].count : "-"}</div></div>
    <div role="listitem"><div class="k">고장 30일</div><div class="v">${fail30.ok ? fail30.data.items[0].count : "-"}</div></div>
  </div>
  <div class="cols">
    <section class="panel wide" aria-labelledby="floor-h">
      <div class="panel-head"><span id="floor-h">라인 배치도</span>
        <div class="seg end" role="group" aria-label="벤더별 보기">
          ${[["all", "전체"], ["1", "Vendor A"], ["2", "Vendor B"]].map(([v, l]) => `<button type="button" data-floor="${v}" aria-pressed="${filter === v}">${l}</button>`).join("")}
        </div></div>
      <div class="floor">${machines.map((m) => {
        const d = m.derived;
        const label = `설비 ${m.id}, ${m.properties.model}, ${STATUS[d.status]}, 위험도 ${d.riskLevel}`;
        return `<a class="tile ${d.status} ${d.riskLevel} ${shown(m) ? "" : "dim"}" href="#/machines/${m.id}" aria-label="${label}" title="${label}">${m.id}</a>`;
      }).join("")}</div>
      <div class="legend"><span><b style="background:var(--run-bg);border:1px solid #B9D3C1"></b>가동</span>
        <span><b style="background:var(--down)"></b>정지</span><span><b style="background:var(--mnt)"></b>정비 중</span>
        <span><b style="background:var(--ready)"></b>재가동 대기</span><span><b style="background:#FFF4DC;border:2px solid var(--high)"></b>위험 HIGH</span></div>
    </section>
    <div class="side grid">
      <section class="panel"><div class="panel-head">조치 필요<span class="sub">정지 · 정비 · 재가동 대기</span></div>
        ${attention.length ? `<table class="t"><thead><tr><th scope="col">설비</th><th scope="col">상태</th><th scope="col">미해결 고장</th></tr></thead><tbody>
        ${attention.map((m) => `<tr class="link" data-href="#/machines/${m.id}"><td><a class="num" href="#/machines/${m.id}">#${m.id}</a></td><td>${st(m.derived.status)}</td><td>${esc(failsOf(m.id).join(", ") || "-")}</td></tr>`).join("")}
        </tbody></table>` : `<div class="empty">조치할 설비가 없습니다</div>`}</section>
      <section class="panel"><div class="panel-head">위험 설비<span class="sub">HIGH ${high.length}</span><a class="end" href="#/machines?risk=HIGH" style="font-size:12px;font-weight:400">전체 보기</a></div>
        ${high.length ? `<table class="t"><thead><tr><th scope="col">설비</th><th scope="col" class="r">에러 7일</th><th scope="col">근거</th></tr></thead><tbody>
        ${high.map((m) => `<tr class="link" data-href="#/machines/${m.id}"><td><a class="num" href="#/machines/${m.id}">#${m.id}</a></td><td class="r num">${m.derived.errorCount7d}</td><td style="font-size:12px">${esc(reasons(m.derived.riskReasons))}</td></tr>`).join("")}
        </tbody></table>` : `<div class="empty">위험도 HIGH 설비가 없습니다</div>`}</section>
    </div>
  </div>
  <section class="panel" style="margin-top:12px"><div class="panel-head">최근 에러<span class="sub">24시간</span></div>
    <div class="scroll"><table class="t"><thead><tr><th scope="col">시각</th><th scope="col">설비</th><th scope="col">에러</th><th scope="col">이상 부품</th><th scope="col">설비 상태</th></tr></thead><tbody>
    ${recent.map((e) => { const m = machines.find((x) => x.id === e.properties.machineId);
      return `<tr class="link" data-href="#/machines/${e.properties.machineId}"><td class="num">${fmt(e.properties.datetime, true)}</td><td><a class="num" href="#/machines/${e.properties.machineId}">#${e.properties.machineId}</a></td><td class="code">${esc(e.properties.errorType)}</td><td>${esc(e.derived.indicatedComp || "-")}</td><td>${m ? st(m.derived.status) : "-"}</td></tr>`; }).join("")}
    </tbody></table></div></section>`;
  view.querySelectorAll("[data-floor]").forEach((b) => (b.onclick = () => { sessionStorage.setItem("pdm.floor", b.dataset.floor); route(); }));
}

// ---------------------------------------------------------------------------
// 화면: 설비 목록 (필터와 조회 SQL)

async function machineList(params) {
  const f = {
    status: params.get("status") || "", risk: params.get("risk") || "", model: params.get("model") || "",
    err: params.get("err") || "", sql: params.get("sql") === "1",
  };
  const q = new URLSearchParams({ limit: "100", sort: "-errorCount7d" });
  if (f.status) q.set("status", f.status);
  if (f.risk) q.set("riskLevel", f.risk);
  if (f.model) q.set("model", f.model);
  if (f.err) q.set("errorCount7d__gte", f.err);
  if (f.sql) q.set("explain", "true");
  const r = await api(`/objects/Machine?${q}`);
  const rows = r.ok ? r.data.items : [];
  const opt = (name, cur, list) => `<select name="${name}"><option value="">전체</option>${list.map(([v, l]) => `<option value="${v}" ${cur === v ? "selected" : ""}>${l}</option>`).join("")}</select>`;
  view.innerHTML = `
  <div class="crumbs"><a href="#/">설비 현황</a> › 설비 목록</div>
  <div class="page-head"><h1>${isVendor() ? "납품 설비" : "설비 목록"}</h1><span class="meta">${r.ok ? r.data.total : 0}대</span></div>
  <section class="panel">
    <form class="filters" id="mf">
      <label class="field">상태${opt("status", f.status, Object.entries(STATUS))}</label>
      <label class="field">위험도${opt("risk", f.risk, [["HIGH", "HIGH"], ["MEDIUM", "MEDIUM"], ["LOW", "LOW"]])}</label>
      <label class="field">모델${opt("model", f.model, ["model1", "model2", "model3", "model4"].map((m) => [m, m]))}</label>
      <label class="field">에러 7일 이상<input name="err" type="number" min="0" value="${esc(f.err)}" style="width:96px"></label>
      <button class="btn primary">조회</button>
      <a class="btn" href="#/machines">초기화</a>
      ${isVendor() ? "" : `<label style="margin-left:auto;display:flex;gap:6px;align-items:center;font-size:12px;color:var(--muted);height:34px"><input type="checkbox" name="sql" value="1" ${f.sql ? "checked" : ""}>조회 SQL</label>`}
    </form>
    ${!r.ok ? `<div class="empty">${esc(r.data.message || "조회하지 못했습니다")}</div>` : rows.length ? `<div class="scroll"><table class="t"><thead><tr>
      <th scope="col">설비</th><th scope="col">모델</th><th scope="col" class="r">연식</th><th scope="col">상태</th><th scope="col">위험도</th><th scope="col" class="r">에러 7일</th><th scope="col">근거</th></tr></thead><tbody>
      ${rows.map((m) => `<tr class="link" data-href="#/machines/${m.id}"><td><a class="num" href="#/machines/${m.id}">#${m.id}</a></td><td>${esc(m.properties.model)}</td><td class="r num">${m.properties.age}년</td>
        <td>${st(m.derived.status)}</td><td>${risk(m.derived.riskLevel)}</td><td class="r num">${m.derived.errorCount7d}</td><td style="font-size:12px;color:var(--ink-2)">${esc(reasons(m.derived.riskReasons) || "-")}</td></tr>`).join("")}
      </tbody></table></div>` : `<div class="empty">조건에 맞는 설비가 없습니다</div>`}
    ${f.sql && r.ok && r.data.explain ? `<div class="panel-head" style="border-top:1px solid var(--line)">조회 SQL<span class="sub">파생 속성 errorCount7d, riskLevel이 SQL로 펼쳐진 모습</span></div><pre class="sql">${esc(r.data.explain.sql)}</pre>` : ""}
  </section>`;
  document.getElementById("mf").onsubmit = (e) => {
    e.preventDefault();
    const p = new URLSearchParams([...new FormData(e.target)].filter(([, v]) => v !== ""));
    location.hash = `#/machines?${p}`;
  };
}

// ---------------------------------------------------------------------------
// 화면: 설비 상세

async function machine(id, params) {
  const r = await api(`/objects/Machine/${id}`);
  if (!r.ok) {
    view.innerHTML = `<div class="crumbs"><a href="#/">${isVendor() ? "납품 설비" : "설비 현황"}</a></div>
      <div class="page-head"><h1>설비 #${esc(id)}</h1></div><section class="panel"><div class="empty">${r.status === 404 ? `설비 #${esc(id)}을(를) 찾을 수 없습니다` : esc(r.data.message || "조회하지 못했습니다")}</div></section>`;
    return;
  }
  const m = r.data, d = m.derived, p = m.properties;
  const metric = params.get("s") || "vibration";
  const [failures, errors, series, avg7, wos, irs] = await Promise.all([
    items(`/objects/Machine/${id}/links/hasFailures?sort=-datetime&limit=8`),
    items(`/objects/Machine/${id}/links/hasErrors?sort=-datetime&datetime__gt=2015-12-25T06:00:00&limit=10`),
    api(`/objects/Machine/${id}/sensorReadings?from=2015-12-31T06:00:00`),
    api(`/aggregates/Machine/sensorReadings?machineId=${id}&from=2015-12-25T06:00:00&metrics=${SENSORS.map(([k]) => "avg:" + k).join(",")}`),
    items(`/objects/WorkOrder?machineId=${id}&sort=-workOrderId&limit=10`),
    items(`/objects/InspectionRequest?machineId=${id}&sort=-inspectionRequestId&limit=5`),
  ]);
  // 서버의 hasUncoveredFailure와 같은 기준: 미해결이고, 그 고장을 고치는 진행 중 작업지시가 없는 고장
  const covered = new Set(wos.filter((w) => w.properties.status === "OPEN" && w.properties.failureId != null).map((w) => String(w.properties.failureId)));
  const openComps = failures.filter((f) => !f.derived.isResolved && !covered.has(String(f.id))).map((f) => f.properties.comp);
  const why = {
    DOWN: `작업지시가 걸리지 않은 미해결 고장이 있습니다 (${openComps.join(", ")})`,
    MAINTENANCE: "진행 중인 작업지시가 있습니다",
    READY: "정비가 끝났고 재가동을 기다립니다",
    RUNNING: "정상 가동 중입니다",
  }[d.status];
  const masked = (series.data.masked || []).length > 0;
  const pts = (series.data.items || []).map((x) => x[metric]);
  const [mk, ml, mu] = SENSORS.find(([k]) => k === metric);
  const vendor = isVendor();

  view.innerHTML = `${noticeHtml()}
  <div class="crumbs"><a href="#/">${vendor ? "납품 설비" : "설비 현황"}</a> › 설비 #${m.id}</div>
  <div class="hero">
    <h1>#${m.id}</h1>${st(d.status)}${risk(d.riskLevel)}
    <span class="facts">${esc(p.model)} · ${p.age}년 · Vendor ${p.vendorId === 1 ? "A" : "B"}${p.lastRestartAt ? ` · 마지막 재가동 ${fmt(p.lastRestartAt)} (${esc(userName(p.lastRestartBy))})` : ""}</span>
    ${vendor ? "" : `<div class="tools">
      <button class="btn" id="b-insp">${icon('<circle cx="11" cy="11" r="7"/><path d="m20 20-4-4"/>')}점검 요청</button>
      <a class="btn" href="#/work-orders/new?machine=${m.id}">${icon('<path d="M12 5v14M5 12h14"/>')}작업지시</a>
      <button class="btn ok" id="b-restart">${icon('<path d="M5 4v16l14-8z"/>')}재가동</button></div>`}
  </div>
  <p class="reason">${esc(why)}</p>
  <div class="cols">
    <div class="wide grid">
      <section class="panel"><div class="panel-head">부품<span class="sub">마지막 교체 후 경과일</span></div>
        <div class="comps">${COMPS.map((c) => {
          const at = d.lastReplacedAt?.[c], n = at ? days(at) : null, failed = openComps.includes(c);
          return `<div class="comp ${failed ? "failed" : ""} ${n > 90 ? "old" : ""}"><div class="name">${c}${failed ? tag("DENIED", "고장") : ""}</div>
            <div class="days">${n ?? "-"}<small> 일</small></div><div class="when">${at ? fmt(at).slice(0, 10) : "교체 기록 없음"}</div></div>`;
        }).join("")}</div></section>
      <section class="panel"><div class="panel-head">센서<span class="sub">최근 24시간 · 1시간 간격</span>
        <div class="seg end" role="group" aria-label="센서 선택">${SENSORS.map(([k, l]) => `<button type="button" data-s="${k}" aria-pressed="${k === metric}">${l}</button>`).join("")}</div></div>
        ${masked ? `<div class="empty"><span class="masked">${lockIcon}공정 센서 값은 고객사 정책으로 공개하지 않습니다 · 측정 ${pts.length}건</span></div>` : chart(pts, series.data.items || [], ml, mu)}
        <div class="stats">${SENSORS.map(([k, l, u]) => {
          const v = avg7.ok ? avg7.data.items[0]?.["avg" + k[0].toUpperCase() + k.slice(1)] : null;
          return `<div>${l} 7일 평균<b>${avg7.ok && v != null ? `${v.toFixed(1)} ${u}` : lock}</b></div>`; }).join("")}</div>
      </section>
      <section class="panel"><div class="panel-head">에러<span class="sub">최근 7일 · ${errors.length}건</span></div>
        ${errors.length ? `<table class="t"><thead><tr><th scope="col">시각</th><th scope="col">에러</th><th scope="col">이상 부품</th><th scope="col">그 뒤 교체</th></tr></thead><tbody>
        ${errors.map((e) => { const c = e.derived.indicatedComp, at = d.lastReplacedAt?.[c];
          return `<tr><td class="num">${fmt(e.properties.datetime, true)}</td><td class="code">${esc(e.properties.errorType)}</td><td>${esc(c)}</td><td>${at && at > e.properties.datetime ? `<span style="color:var(--run)">교체함 ${fmt(at, true)}</span>` : `<span style="color:var(--high);font-weight:600">아직</span>`}</td></tr>`; }).join("")}
        </tbody></table>` : `<div class="empty">최근 7일 에러가 없습니다</div>`}</section>
    </div>
    <div class="side grid">
      ${d.riskReasons?.length ? `<section class="panel"><div class="panel-head">위험도 근거 ${risk(d.riskLevel)}</div><div class="body" style="display:grid;gap:6px;font-size:13px">
        ${d.riskReasons.map((x) => `<div>${tag("OPEN", RULE[x.rule] || x.rule)} ${esc(x.comp)} · ${x.rule === "REPLACED_OVER_90_DAYS" ? `${x.days}일 경과` : `${esc(x.errorType)} ${fmt(x.errorAt, true)}`}</div>`).join("")}</div></section>` : ""}
      ${vendor ? "" : `<section class="panel"><div class="panel-head">작업지시<a class="end" href="#/work-orders/new?machine=${m.id}" style="font-size:12px;font-weight:400">새 작업지시</a></div>
        ${wos.length ? `<table class="t"><tbody>${wos.map((w) => `<tr><td class="num"><a href="#/work-orders/${w.id}">WO-${w.id}</a></td><td>${esc(w.properties.comp)}</td><td>${esc(userName(w.properties.assigneeId))}</td>
          <td class="r">${w.properties.status === "OPEN" ? `<button class="btn sm" data-complete="${w.id}">교체 완료</button>` : tag(w.properties.status, WO_STATUS[w.properties.status])}</td></tr>`).join("")}</tbody></table>` : `<div class="empty">작업지시가 없습니다</div>`}</section>
      <section class="panel"><div class="panel-head">점검 요청</div>
        ${irs.length ? `<table class="t"><tbody>${irs.map((x) => `<tr><td class="num">IR-${x.id}</td><td style="font-size:12px">${esc(x.properties.reason)}</td><td class="r">${tag(x.properties.status, IR_STATUS[x.properties.status])}</td></tr>`).join("")}</tbody></table>` : `<div class="empty">점검 요청이 없습니다</div>`}</section>`}
      <section class="panel"><div class="panel-head">고장 이력</div>
        <table class="t"><thead><tr><th scope="col">고장 시각</th><th scope="col">부품</th><th scope="col">처리</th></tr></thead><tbody>
        ${failures.map((f) => `<tr><td class="num">${fmt(f.properties.datetime)}</td><td>${esc(f.properties.comp)}</td><td>${f.derived.isResolved ? `<span style="color:var(--run)">교체 완료</span>` : `<b style="color:var(--down)">미해결</b>`}</td></tr>`).join("")}
        </tbody></table></section>
    </div>
  </div>`;
  view.querySelectorAll("[data-s]").forEach((b) => (b.onclick = () => (location.hash = `#/machines/${id}?s=${b.dataset.s}`)));
  if (!vendor) {
    document.getElementById("b-insp").onclick = () => inspectionDialog(m.id);
    document.getElementById("b-restart").onclick = () => restartDialog(m.id);
    view.querySelectorAll("[data-complete]").forEach((b) => (b.onclick = () => completeDialog(wos.find((w) => String(w.id) === b.dataset.complete), `#/machines/${id}`)));
  }
}

// 시계열 선 그래프. 평균 +2σ를 넘는 점은 모양(빈 원)과 값 표시를 함께 쓴다
function chart(values, rows, label, unit) {
  const v = values.filter((x) => x != null);
  if (!v.length) return `<div class="empty">측정값이 없습니다</div>`;
  const W = 720, H = 190, L = 44, R = 12, T = 14, B = 28;
  const lo = Math.min(...v), hi = Math.max(...v), pad = (hi - lo) * 0.15 || 1;
  const y0 = lo - pad, y1 = hi + pad;
  const X = (i) => L + (i * (W - L - R)) / Math.max(values.length - 1, 1);
  const Y = (x) => T + ((y1 - x) * (H - T - B)) / (y1 - y0);
  const mean = v.reduce((a, b) => a + b, 0) / v.length;
  const sd = Math.sqrt(v.reduce((a, b) => a + (b - mean) ** 2, 0) / v.length);
  const limit = mean + 2 * sd;
  const ticks = [y0 + pad, (y0 + y1) / 2, y1 - pad];
  const outliers = values.map((x, i) => [x, i]).filter(([x]) => x > limit);
  return `<div class="chart"><svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${label} 최근 24시간, ${lo.toFixed(1)}에서 ${hi.toFixed(1)}, 평균 ${mean.toFixed(1)}">
    ${ticks.map((t) => `<line x1="${L}" x2="${W - R}" y1="${Y(t)}" y2="${Y(t)}" stroke="#ECEEEA"/><text x="${L - 6}" y="${Y(t) + 4}" text-anchor="end" font-size="11" fill="#5B635E" font-family="Fira Code">${t.toFixed(0)}</text>`).join("")}
    <line x1="${L}" x2="${W - R}" y1="${Y(limit)}" y2="${Y(limit)}" stroke="#B86E00" stroke-dasharray="4 4"/>
    <text x="${L + 6}" y="${Y(limit) - 4}" font-size="11" fill="#A8610A">평균+2σ ${limit.toFixed(1)}</text>
    <polyline fill="none" stroke="#1E5FBF" stroke-width="2" stroke-linejoin="round" points="${values.map((x, i) => `${X(i)},${Y(x)}`).join(" ")}"/>
    ${outliers.map(([x, i]) => `<circle cx="${X(i)}" cy="${Y(x)}" r="5" fill="#fff" stroke="#C8362F" stroke-width="2"/><text x="${X(i)}" y="${Y(x) - 9}" text-anchor="middle" font-size="11" fill="#B0302A" font-family="Fira Code">${x.toFixed(1)}</text>`).join("")}
    <text x="${L}" y="${H - 8}" font-size="11" fill="#5B635E" font-family="Fira Code">${fmt(rows[0]?.datetime, true)}</text>
    <text x="${W - R}" y="${H - 8}" text-anchor="end" font-size="11" fill="#5B635E" font-family="Fira Code">${fmt(rows.at(-1)?.datetime, true)}</text>
  </svg></div>`;
}

// ---------------------------------------------------------------------------
// 화면: 작업지시

async function workOrders(sel, params) {
  const [wos, mechanics] = await Promise.all([
    items("/objects/WorkOrder?sort=-workOrderId&limit=100"),
    items("/objects/User?role=MECHANIC"),
  ]);
  const filter = params.get("st") || "OPEN";
  const rows = wos.filter((w) => filter === "ALL" || w.properties.status === filter);
  const chosen = sel && sel !== "new" ? wos.find((w) => String(w.id) === sel) : null;
  const pre = Number(params.get("machine")) || "";
  view.innerHTML = `${noticeHtml()}
  <div class="page-head"><h1>작업지시</h1>
    <div class="seg" role="group" aria-label="상태">${[["OPEN", "진행 중"], ["DONE", "완료"], ["ALL", "전체"]].map(([v, l]) => `<button type="button" data-st="${v}" aria-pressed="${filter === v}">${l} ${v === "ALL" ? wos.length : wos.filter((w) => w.properties.status === v).length}</button>`).join("")}</div>
    <div class="tools"><a class="btn primary" href="#/work-orders/new">${icon('<path d="M12 5v14M5 12h14"/>')}작업지시 생성</a></div></div>
  <div class="cols">
    <section class="panel wide">${rows.length ? `<div class="scroll"><table class="t"><thead><tr><th scope="col">번호</th><th scope="col">설비</th><th scope="col">부품</th><th scope="col">유형</th><th scope="col">담당</th><th scope="col">생성</th><th scope="col">상태</th></tr></thead><tbody>
      ${rows.map((w) => { const x = w.properties; return `<tr class="link" data-href="#/work-orders/${w.id}?st=${filter}" aria-selected="${chosen?.id === w.id}"><td class="num"><a href="#/work-orders/${w.id}?st=${filter}">WO-${w.id}</a></td><td class="num">#${x.machineId}</td><td>${esc(x.comp)}</td><td>${WO_TYPE[x.type]}</td><td>${esc(userName(x.assigneeId))}</td><td class="num" style="font-size:12px">${fmt(x.createdAt, true)}</td><td>${tag(x.status, WO_STATUS[x.status])}</td></tr>`; }).join("")}
      </tbody></table></div>` : `<div class="empty">${filter === "OPEN" ? "진행 중인 작업지시가 없습니다" : "작업지시가 없습니다"}</div>`}</section>
    <aside class="panel side" aria-label="${chosen ? "작업지시 상세" : "작업지시 생성"}">${chosen ? woDetail(chosen) : woForm(pre, mechanics)}</aside>
  </div>`;
  view.querySelectorAll("[data-st]").forEach((b) => (b.onclick = () => (location.hash = `#/work-orders?st=${b.dataset.st}`)));
  if (chosen) {
    const b = document.getElementById("b-done");
    if (b) b.onclick = () => completeDialog(chosen, `#/work-orders/${chosen.id}?st=ALL`);
  } else bindWoForm();
}

function woDetail(w) {
  const x = w.properties;
  return `<div class="panel-head">WO-${w.id} ${tag(x.status, WO_STATUS[x.status])}<a class="end" href="#/work-orders" style="font-size:12px;font-weight:400">새 작업지시</a></div>
  <div class="body grid"><dl class="kv">
    <dt>설비</dt><dd><a class="num" href="#/machines/${x.machineId}">#${x.machineId}</a></dd><dt>부품</dt><dd>${esc(x.comp)}</dd><dt>유형</dt><dd>${WO_TYPE[x.type]}</dd>
    <dt>담당</dt><dd>${esc(userName(x.assigneeId))}</dd><dt>생성</dt><dd>${esc(userName(x.createdBy))} · <span class="num">${fmt(x.createdAt)}</span></dd>
    ${x.failureId ? `<dt>고장</dt><dd class="num">F-${x.failureId}</dd>` : ""}${x.inspectionRequestId ? `<dt>점검 요청</dt><dd class="num">IR-${x.inspectionRequestId}</dd>` : ""}
    ${x.completedAt ? `<dt>완료</dt><dd class="num">${fmt(x.completedAt)}</dd>` : ""}</dl>
    ${x.status === "OPEN" ? `<button class="btn primary" id="b-done">교체 완료</button>` : ""}</div>`;
}

function woForm(pre, mechanics) {
  return `<div class="panel-head">작업지시 생성</div>
  <form class="body grid" id="wf">
    <label class="field">설비 번호<input name="machineId" type="number" min="1" max="100" required value="${esc(pre)}"></label>
    <fieldset class="field" style="border:0;padding:0;margin:0"><legend style="padding:0;margin-bottom:4px">부품</legend>
      <div class="seg" role="group">${COMPS.map((c, i) => `<button type="button" data-comp="${c}" aria-pressed="${i === 1}">${c}</button>`).join("")}</div></fieldset>
    <fieldset class="field" style="border:0;padding:0;margin:0"><legend style="padding:0;margin-bottom:4px">유형</legend>
      <div class="seg" role="group">${Object.entries(WO_TYPE).map(([k, l], i) => `<button type="button" data-type="${k}" aria-pressed="${i === 0}">${l}</button>`).join("")}</div></fieldset>
    <label class="field">담당 정비사<select name="assigneeId">${mechanics.map((u) => `<option value="${u.id}">${esc(u.properties.name)} (${u.id})</option>`).join("")}</select></label>
    <label class="field">고칠 고장<select name="failureId"><option value="">설비와 부품을 고르면 미해결 고장이 나옵니다</option></select></label>
    <label class="field">근거 점검 요청<select name="inspectionRequestId"><option value="">없음</option></select></label>
    <button class="btn primary">생성</button>
  </form>`;
}

function bindWoForm() {
  const form = document.getElementById("wf");
  if (!form) return;
  const pick = { comp: "comp2", type: "CORRECTIVE" };
  const load = async () => {
    const id = form.machineId.value;
    const fs = form.failureId, ir = form.inspectionRequestId;
    if (!id) return;
    const [fails, reqs] = await Promise.all([
      items(`/objects/FailureEvent?machineId=${id}&comp=${pick.comp}&isResolved=false`),
      items(`/objects/InspectionRequest?machineId=${id}&status=REQUESTED`),
    ]);
    fs.innerHTML = `<option value="">없음</option>` + fails.map((f) => `<option value="${f.id}" selected>F-${f.id} · ${fmt(f.properties.datetime)}</option>`).join("");
    ir.innerHTML = `<option value="">없음</option>` + reqs.map((x) => `<option value="${x.id}">IR-${x.id} · ${esc(x.properties.reason)}</option>`).join("");
  };
  form.querySelectorAll("[data-comp],[data-type]").forEach((b) => (b.onclick = () => {
    const key = b.dataset.comp ? "comp" : "type";
    pick[key] = b.dataset[key];
    form.querySelectorAll(`[data-${key}]`).forEach((x) => x.setAttribute("aria-pressed", x === b));
    load();
  }));
  form.machineId.onchange = load;
  load();
  form.onsubmit = (e) => {
    e.preventDefault();
    const body = { machineId: Number(form.machineId.value), comp: pick.comp, type: pick.type, assigneeId: form.assigneeId.value };
    if (form.failureId.value) body.failureId = Number(form.failureId.value);
    if (form.inspectionRequestId.value) body.inspectionRequestId = Number(form.inspectionRequestId.value);
    act("createWorkOrder", body, "#/work-orders?st=OPEN");
  };
}

// ---------------------------------------------------------------------------
// 화면: 점검 요청

async function inspections() {
  const rows = await items("/objects/InspectionRequest?sort=-inspectionRequestId&limit=100");
  view.innerHTML = `${noticeHtml()}
  <div class="page-head"><h1>점검 요청</h1><span class="meta">${rows.length}건</span></div>
  <div class="cols"><section class="panel wide">${rows.length ? `<table class="t"><thead><tr><th scope="col">번호</th><th scope="col">설비</th><th scope="col">요청자</th><th scope="col">사유</th><th scope="col">요청 시각</th><th scope="col">상태</th></tr></thead><tbody>
    ${rows.map((x) => { const p = x.properties; return `<tr class="link" data-href="#/machines/${p.machineId}"><td class="num">IR-${x.id}</td><td><a class="num" href="#/machines/${p.machineId}">#${p.machineId}</a></td><td>${esc(userName(p.requestedBy))}</td><td>${esc(p.reason)}</td><td class="num" style="font-size:12px">${fmt(p.createdAt, true)}</td><td>${tag(p.status, IR_STATUS[p.status])}</td></tr>`; }).join("")}
    </tbody></table>` : `<div class="empty">점검 요청이 없습니다</div>`}</section>
  <aside class="panel side"><div class="panel-head">점검 요청</div><form class="body grid" id="if">
    <label class="field">설비 번호<input name="machineId" type="number" min="1" max="100" required></label>
    <label class="field">사유<textarea name="reason" required></textarea></label>
    <button class="btn primary">요청</button></form></aside></div>`;
  document.getElementById("if").onsubmit = (e) => {
    e.preventDefault();
    act("requestInspection", { machineId: Number(e.target.machineId.value), reason: e.target.reason.value }, "#/inspections");
  };
}

// ---------------------------------------------------------------------------
// 화면: 감사 로그

async function audit(sel, params) {
  const q = new URLSearchParams([...params].filter(([k, v]) => ["result", "action", "targetId"].includes(k) && v));
  if (q.get("targetId")) q.set("targetType", "Machine");
  const r = await api(`/audit?${q}`);
  const rows = r.ok ? [...r.data.items].reverse() : [];
  const chosen = rows.find((x) => String(x.actionId) === sel);
  const f = Object.fromEntries(params);
  const opt = (name, list) => `<select name="${name}"><option value="">전체</option>${list.map(([v, l]) => `<option value="${v}" ${f[name] === v ? "selected" : ""}>${l}</option>`).join("")}</select>`;
  const target = (x) => !x.target ? "-" : x.target.type === "Machine" ? `#${x.target.id}` : x.target.type === "WorkOrder" ? `WO-${x.target.id}` : `${x.target.type} ${x.target.id}`;
  view.innerHTML = `
  <div class="page-head"><h1>감사 로그</h1><span class="meta">${r.ok ? r.data.total : 0}건 · 허용과 거부 모두 기록</span></div>
  <div class="cols"><section class="panel wide">
    <form class="filters" id="af">
      <label class="field">결과${opt("result", Object.entries(RESULT))}</label>
      <label class="field">액션${opt("action", Object.entries(ACTION))}</label>
      <label class="field">설비<input name="targetId" type="number" min="1" value="${esc(f.targetId || "")}" style="width:90px"></label>
      <button class="btn primary">조회</button><a class="btn" href="#/audit">초기화</a></form>
    ${!r.ok ? `<div class="empty">${esc(r.data.message || "조회하지 못했습니다")}</div>` : rows.length ? `<div class="scroll"><table class="t"><thead><tr><th scope="col">번호</th><th scope="col">기록 시각</th><th scope="col">실행자</th><th scope="col">액션</th><th scope="col">대상</th><th scope="col">결과</th><th scope="col">사유</th></tr></thead><tbody>
      ${rows.map((x) => `<tr class="link" data-href="#/audit/${x.actionId}?${params}" aria-selected="${chosen === x}"><td class="num"><a href="#/audit/${x.actionId}?${params}">${x.actionId}</a></td><td class="num" style="font-size:12px">${esc(localTime(x.recordedAt))}</td>
        <td>${esc(userName(x.actor?.userId))} <span style="color:var(--muted);font-size:12px">${esc(ROLE[x.actor?.role] || "")}</span></td><td>${esc(ACTION[x.action] || x.action)}</td><td class="num">${esc(target(x))}</td>
        <td>${tag(x.result, RESULT[x.result])}</td><td class="code">${esc(x.reasonCode || "")}</td></tr>`).join("")}
      </tbody></table></div>` : `<div class="empty">기록이 없습니다</div>`}
  </section>
  <aside class="panel side" aria-label="기록 상세">${chosen ? `<div class="panel-head">기록 #${chosen.actionId} ${tag(chosen.result, RESULT[chosen.result])}</div>
    <div class="body grid"><dl class="kv">
      <dt>액션</dt><dd>${esc(ACTION[chosen.action] || chosen.action)} <span class="code" style="color:var(--muted)">${esc(chosen.action)}</span></dd>
      <dt>실행자</dt><dd>${esc(userName(chosen.actor?.userId))} · ${esc(chosen.actor?.role || "")}</dd>
      <dt>대상</dt><dd class="num">${esc(target(chosen))}</dd>
      <dt>단계</dt><dd class="code">${esc(chosen.stage || "EXECUTE")}</dd>
      ${chosen.reasonCode ? `<dt>사유 코드</dt><dd class="code">${esc(chosen.reasonCode)}</dd>` : ""}
      <dt>메시지</dt><dd>${esc(chosen.response?.message || "-")}</dd>
      <dt>업무 시각</dt><dd class="num">${fmt(chosen.at)}</dd><dt>기록 시각</dt><dd class="num" style="font-size:12px">${esc(localTime(chosen.recordedAt, true))}</dd></dl>
      <div><div class="field" style="margin-bottom:4px">입력</div><pre class="json">${esc(JSON.stringify(chosen.input, null, 2))}</pre></div></div>`
    : `<div class="empty">기록을 고르면 상세가 보입니다</div>`}</aside></div>`;
  document.getElementById("af").onsubmit = (e) => {
    e.preventDefault();
    location.hash = `#/audit?${new URLSearchParams([...new FormData(e.target)].filter(([, v]) => v !== ""))}`;
  };
}

// ---------------------------------------------------------------------------
// 협력사 포털: 같은 API를 협력사 사용자로 부른다. 행 필터와 가림은 서버가 한다

async function vendorHome() {
  const r = await api("/objects/Machine?limit=100&sort=machineId");
  const rows = r.ok ? r.data.items : [];
  const down = rows.filter((m) => m.derived.status === "DOWN").length;
  const high = rows.filter((m) => m.derived.riskLevel === "HIGH").length;
  view.innerHTML = `
  <div class="page-head"><h1>납품 설비</h1><span class="meta">${esc(state.me.properties.name)} · Vendor ${state.me.properties.vendorId === 1 ? "A" : "B"}</span>
    <form class="tools" id="vf" role="search"><label class="sr-only" for="vq">설비 번호</label><input id="vq" class="num" type="number" min="1" placeholder="설비 번호" style="height:34px;width:120px;border:1px solid #CDD2CC;border-radius:6px;padding:0 8px"><button class="btn primary">조회</button></form></div>
  <div class="strip"><div><div class="k">납품 설비</div><div class="v">${rows.length}</div></div><div><div class="k">${dot("DOWN")}정지</div><div class="v ${down ? "down" : ""}">${down}</div></div><div><div class="k">위험도 HIGH</div><div class="v high">${high}</div></div></div>
  <section class="panel"><div class="scroll"><table class="t"><thead><tr><th scope="col">설비</th><th scope="col">모델</th><th scope="col" class="r">연식</th><th scope="col">상태</th><th scope="col">위험도</th><th scope="col">근거</th><th scope="col">센서</th></tr></thead><tbody>
    ${rows.map((m) => `<tr class="link" data-href="#/machines/${m.id}"><td><a class="num" href="#/machines/${m.id}">#${m.id}</a></td><td>${esc(m.properties.model)}</td><td class="r num">${m.properties.age}년</td><td>${st(m.derived.status)}</td><td>${risk(m.derived.riskLevel)}</td><td style="font-size:12px">${esc(reasons(m.derived.riskReasons) || "-")}</td><td>${lock}</td></tr>`).join("")}
  </tbody></table></div></section>`;
  document.getElementById("vf").onsubmit = (e) => { e.preventDefault(); const v = document.getElementById("vq").value; if (v) location.hash = `#/machines/${v}`; };
}

// ---------------------------------------------------------------------------
// 사용자, 메뉴, 라우팅

const NAV = [
  ["#/", "설비 현황", '<rect x="3" y="3" width="7" height="7"/><rect x="14" y="3" width="7" height="7"/><rect x="3" y="14" width="7" height="7"/><rect x="14" y="14" width="7" height="7"/>'],
  ["#/machines", "설비 목록", '<path d="M4 6h16M4 12h16M4 18h16"/>'],
  ["#/work-orders", "작업지시", '<path d="M9 4h6v3H9zM6 6h12v15H6z"/>', "wo"],
  ["#/inspections", "점검 요청", '<circle cx="11" cy="11" r="7"/><path d="m20 20-4-4"/>', "ir"],
  ["#/audit", "감사 로그", '<path d="M12 8v4l3 2"/><circle cx="12" cy="12" r="9"/>'],
];

async function renderNav(path) {
  const nav = document.getElementById("nav");
  if (isVendor()) {
    nav.innerHTML = `<a href="#/" aria-current="${path === "/" || path.startsWith("/machines") ? "page" : "false"}">${icon(NAV[1][2])}납품 설비</a>`;
    return;
  }
  const [wo, ir] = await Promise.all([total("/objects/WorkOrder?status=OPEN&limit=1"), total("/objects/InspectionRequest?status=REQUESTED&limit=1")]);
  const counts = { wo, ir };
  nav.innerHTML = NAV.map(([href, label, d, key]) => {
    const p = href.slice(1);
    const cur = p === "/" ? path === "/" : path.startsWith(p);
    return `<a href="${href}" aria-current="${cur ? "page" : "false"}">${icon(d)}${label}${key ? `<span class="count ${counts[key] ? "hot" : ""}">${counts[key]}</span>` : ""}</a>`;
  }).join("");
}

async function loadUsers() {
  // 로그인 화면 대신 쓰는 사용자 목록. 목록은 관리자 권한으로 한 번 읽는다
  state.users = (await api("/objects/User?limit=50", { user: "mgr1" })).data.items || [];
  state.users.forEach((u) => { u.properties.name = DISPLAY_NAME[u.id] ?? u.properties.name; });
  const sel = document.getElementById("user-select");
  sel.innerHTML = state.users.map((u) => `<option value="${u.id}">${esc(u.properties.name)} · ${ROLE[u.properties.role]}${u.properties.role === "VENDOR" ? ` ${u.properties.vendorId === 1 ? "A" : "B"}` : ""}</option>`).join("");
  sel.value = state.user;
  sel.onchange = () => switchUser(sel.value);
}

function switchUser(id) {
  state.user = id;
  localStorage.setItem("pdm.user", id);
  document.getElementById("user-select").value = id;
  const u = state.users.find((x) => x.id === id);
  toast(`${u?.properties.name || id} · ${ROLE[u?.properties.role] || ""}(으)로 전환했습니다`);
  go(u?.properties.role === "VENDOR" ? "#/" : null);
}

async function route() {
  state.me = state.users.find((u) => u.id === state.user) || null;
  const vendor = isVendor();
  document.body.dataset.portal = vendor ? "vendor" : "plant";
  document.getElementById("brand-name").textContent = vendor ? "PdM 협력사 포털" : "PdM 설비보전";
  document.getElementById("site-name").textContent = vendor ? "1공장 납품 설비" : "1공장 · 가공 라인 A";
  const [path, qs] = (location.hash.slice(1) || "/").split("?");
  const params = new URLSearchParams(qs || "");
  const parts = path.split("/").filter(Boolean);
  state.ctrl?.abort();
  const ctrl = new AbortController();
  state.ctrl = ctrl; state.signal = ctrl.signal;
  const stale = () => state.ctrl !== ctrl;
  view.innerHTML = `<div class="loading" role="status">불러오는 중</div>`;
  try {
    await renderNav(path);
    if (parts[0] === "machines" && parts[1]) await machine(parts[1], params);
    else if (vendor) await vendorHome();
    else if (parts[0] === "machines") await machineList(params);
    else if (parts[0] === "work-orders") await workOrders(parts[1], params);
    else if (parts[0] === "inspections") await inspections();
    else if (parts[0] === "audit") await audit(parts[1], params);
    else await overview();
  } catch (err) {
    if (stale()) return;
    view.innerHTML = `<section class="panel"><div class="empty">화면을 불러오지 못했습니다. API 서버가 켜져 있는지 확인하세요.<br><span class="code">${esc(err.message)}</span></div></section>`;
  }
  if (stale()) return;
  view.querySelectorAll("tr[data-href]").forEach((tr) => (tr.onclick = (e) => { if (!e.target.closest("a,button")) location.hash = tr.dataset.href; }));
  document.title = `${view.querySelector("h1")?.textContent || "PdM"} · ${vendor ? "PdM 협력사 포털" : "PdM 설비보전"}`;
}

window.addEventListener("hashchange", route);
await loadUsers();
route();
