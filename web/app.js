/** Think Workbench UI — agent-group HTTP API only (v0.4 workflow layer). */
const project = new URLSearchParams(location.search).get("project") || "think-act";
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];

/** Unified worker labels (gate id ↔ group role — one name in UI). */
const WORKER_LABEL = {
  "claude-pm": "项目管家",
  "codex-worker": "前端同事",
  "cursor-worker": "后端同事",
  codex: "前端同事",
  "codex-fe": "前端同事",
  cursor: "后端同事",
  "cursor-be": "后端同事",
  reviewer: "后端同事(只看不改)",
  "codex-pm": "项目管家",
  "codex-qa": "Codex 质检",
  cowork: "历史管家",
  you: "老板",
};

function workerLabel(name) {
  return WORKER_LABEL[name] || name || "—";
}

const DELIVERY_STATUS_LABEL = {
  queued: "排队中",
  running: "执行中",
  delivered: "已完成",
  seen: "已读",
  failed: "失败",
};

let bossResultsView = "pending";
let bossView = "overview";

function deliveryStatusLabel(s) {
  return DELIVERY_STATUS_LABEL[s] || s || "—";
}

const DISPATCH_DRAFT_KEY = "boss-dispatch-draft";

function insertTextAtCursor(el, text) {
  const start = el.selectionStart ?? el.value.length;
  const end = el.selectionEnd ?? el.value.length;
  const v = el.value;
  el.value = v.slice(0, start) + text + v.slice(end);
  const pos = start + text.length;
  el.setSelectionRange(pos, pos);
  el.dispatchEvent(new Event("input", { bubbles: true }));
}

function readDispatchPayload() {
  const ta = $("#bossDispatchText");
  if (!ta) return { subject: "", body: "" };
  const text = ta.value.trim();
  const firstLine = text.split(/\n/)[0]?.trim() || "";
  return { subject: firstLine, body: text || firstLine };
}

/** IME + in-app browser: avoid virtual clipboard API; guard composition. */
function initBossDispatchForm() {
  const panel = $("#bossDispatchPanel");
  const ta = $("#bossDispatchText");
  if (!panel || !ta) return;

  panel._dispatchComposing = false;

  try {
    const draft = sessionStorage.getItem(DISPATCH_DRAFT_KEY);
    if (draft) ta.value = draft;
  } catch (_) {}

  const saveDraft = () => {
    try {
      sessionStorage.setItem(DISPATCH_DRAFT_KEY, ta.value);
    } catch (_) {}
  };

  ta.addEventListener("compositionstart", () => {
    panel._dispatchComposing = true;
  });
  ta.addEventListener("compositionend", () => {
    panel._dispatchComposing = false;
    saveDraft();
  });
  ta.addEventListener("input", saveDraft);

  ta.addEventListener("paste", (e) => {
    const clip = e.clipboardData?.getData("text/plain");
    if (!clip) return;
    e.preventDefault();
    insertTextAtCursor(ta, clip);
    saveDraft();
  });

  panel.querySelectorAll("input, textarea, select").forEach((el) => {
    el.setAttribute("autocomplete", "off");
    el.setAttribute("spellcheck", "false");
    if (el.tagName === "TEXTAREA") {
      el.setAttribute("autocorrect", "off");
      el.setAttribute("autocapitalize", "off");
      el.setAttribute("lang", "zh-CN");
    }
  });
}

const PAGE_HTML = {
  boss: () => `
    <div class="command-head">
      <div>
        <div class="crumb">Think 项目 / 老板入口</div>
        <h1>指挥台</h1>
        <p>只看要你拍板的事、当前进展和最终成品。项目管家负责收束，过程细节默认收起来。</p>
      </div>
      <div class="tabs command-tabs" id="bossViewTabs">
        <button class="active" data-view="overview" data-tab="overview">总览</button>
        <button data-view="gate" data-tab="gate">审批</button>
        <button data-view="workflow" data-tab="workflow">进展</button>
        <button data-view="results" data-tab="results">验收</button>
      </div>
    </div>
    <div id="bossStats" class="boss-stats"></div>
    <div class="panel dispatch-panel">
      <div class="panel-head"><h2>安排新任务</h2><span class="chip amber">先等你点头 · 再开始做</span></div>
      <div class="panel-body dispatch-ime-safe" id="bossDispatchPanel" data-ime-safe="true" data-testid="boss-dispatch-panel">
        <textarea
          id="bossDispatchText"
          data-testid="boss-dispatch-text"
          data-role="boss-dispatch-input"
          rows="3"
          placeholder="直接写你要做什么。第一行会作为标题；只写一行也可以。"
          autocomplete="off"
          autocorrect="off"
          autocapitalize="off"
          spellcheck="false"
          lang="zh-CN"
          inputmode="text"
          wrap="soft"
        ></textarea>
        <div class="row dispatch-actions">
          <select id="bossDispatchWorker" data-testid="boss-dispatch-worker">
            <option value="claude-pm">项目管家</option>
            <option value="codex-worker">前端同事</option>
            <option value="cursor-worker">后端同事</option>
          </select>
          <button class="btn primary" id="bossDispatch" data-testid="boss-dispatch-submit" type="button">发出待批</button>
        </div>
      </div>
    </div>
    <section id="bossOverview" class="boss-section"></section>
    <section id="bossGate" class="boss-section review-list" style="display:none"></section>
    <section id="bossWorkflow" class="boss-section" style="display:none"></section>
    <div id="bossResults" class="result-list" style="display:none">
      <div class="tabs results-subtabs" id="bossResultsSubtabs">
        <button type="button" class="active" data-results-view="pending">等你决定</button>
        <button type="button" data-results-view="history">过去决定</button>
      </div>
      <div id="bossResultsPending"></div>
      <div id="bossResultsDone" style="display:none"></div>
    </div>
  `,
  discussion: () => `
    <div class="topbar">
      <div><div class="crumb">讨论区</div><h1>讨论 · 形成老板结论</h1></div>
      <button class="btn primary" id="discNew">新建讨论</button>
    </div>
    <div class="grid-2">
      <div class="input-card">
        <div class="field-label"><span>老板先说</span><span>结论生成入口</span></div>
        <input id="discTitle" type="text" placeholder="讨论标题">
        <textarea id="discNote" placeholder="目标与约束…"></textarea>
        <div class="actions" style="margin-top:10px;justify-content:flex-end">
          <button class="btn primary" id="discSave">保存讨论</button>
        </div>
        <div id="discList" class="review-list" style="margin-top:14px"></div>
      </div>
      <aside class="panel">
        <div class="panel-head"><h2>老板结论</h2></div>
        <div class="panel-body conclusion">
          <textarea id="discConclusion" placeholder="本轮结论…"></textarea>
          <input id="discDocPath" type="text" value="draft/workbench-decisions.md" style="margin-top:10px">
          <button class="btn good" id="discFinalize" style="margin-top:10px">确认并写入文档</button>
        </div>
      </aside>
    </div>
  `,
  docs: () => `
    <div class="topbar">
      <div><div class="crumb">项目文档</div><h1>项目文档</h1></div>
      <button class="btn" id="docsReload">刷新</button>
    </div>
    <div class="doc-layout">
      <div class="panel flat"><div class="panel-head"><h2>文档列表</h2></div>
        <div class="panel-body doc-list" id="docList"></div></div>
      <article class="preview" id="docPreview">选择左侧文档</article>
    </div>
  `,
  role: (title, crumb, hint) => `
    <div class="topbar">
      <div><div class="crumb">${crumb}</div><h1>${title}</h1></div>
      <div class="tabs role-tabs">
        <button class="active" data-unread="true">未读</button>
        <button data-unread="false">全部</button>
        <button type="button" class="btn" id="roleReload">刷新</button>
      </div>
    </div>
    <div class="role-head">
      <div><h2>${title}</h2><div class="muted small" style="margin-top:6px">${hint}</div></div>
      <div class="heartbeat role-metrics"></div>
    </div>
    <section class="role-workflow"></section>
    <div class="section-title role-inbox-title"><h2>旧消息</h2><span class="muted small">历史内容不再打扰你，需要时还能翻</span></div>
    <div class="trace-list role-items"></div>
  `,
};

let currentDiscussion = null;

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "content-type": "application/json", ...(opts.headers || {}) },
    ...opts,
    body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || res.statusText);
  return data;
}

function esc(v) {
  return String(v ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#039;" }[c])
  );
}

function plain(v) {
  return String(v ?? "")
    .replace(/Claude PM/g, "项目管家")
    .replace(/PM 汇总/g, "管家汇总")
    .replace(/skills\.json/gi, "资料文件")
    .replace(/\bPM\b/g, "项目管家")
    .replace(/\bCursor\b/g, "后端同事")
    .replace(/\bCodex\b/g, "前端同事")
    .replace(/Claude GitHub skills/gi, "Claude 技能资料")
    .replace(/GitHub skills/gi, "开源技能资料")
    .replace(/\bskills\b/gi, "技能")
    .replace(/Codex 前端/g, "前端同事")
    .replace(/Cursor 后端/g, "后端同事")
    .replace(/PM\/worker/g, "管家和执行同事")
    .replace(/\bworker\b/gi, "执行同事")
    .replace(/\bpending\b/gi, "等你确认")
    .replace(/\brunner exited\s*1\b/gi, "执行没有成功")
    .replace(/\brunner\b/gi, "执行过程")
    .replace(/\bagent-room\b/gi, "协作后台")
    .replace(/\bagent-group\b/gi, "老板台")
    .replace(/\bhook\b/gi, "自动记录")
    .replace(/\btrace\b/gi, "记录")
    .replace(/\bworkflow\b/gi, "进展")
    .replace(/\breview\b/gi, "验收")
    .replace(/\bdelivery\b/gi, "交付")
    .replace(/\bstatus\b/gi, "状态")
    .replace(/技术输出/g, "过程细节")
    .replace(/数据接口/g, "数据说明");
}

function isCodexSyncMessage(m) {
  return String(m?.subject || "").startsWith("Codex 同步") || String(m?.body || "").startsWith("Codex 触发事件:");
}

function parseKeyedLines(text) {
  const out = {};
  String(text || "")
    .split(/\n+/)
    .map((line) => line.trim())
    .filter(Boolean)
    .forEach((line) => {
      const idx = line.indexOf(":");
      if (idx <= 0) return;
      const key = line.slice(0, idx).trim();
      const value = line.slice(idx + 1).trim();
      if (key && value) out[key] = value;
    });
  return out;
}

function shortId(value) {
  const s = String(value || "").trim();
  return s.length > 12 ? `${s.slice(0, 8)}…${s.slice(-4)}` : s;
}

function humanMessage(m) {
  const body = plain(m?.body || "");
  if (isCodexSyncMessage(m)) {
    const kv = parseKeyedLines(body);
    const event = kv["Codex 触发事件"] || "对话同步";
    const eventLabel = /stop|sessionend|对话同步/i.test(event) ? "完成了一轮对话" : "发来一条新同步";
    return {
      title: "Codex 质检有新同步",
      summary: `Codex 质检${eventLabel}。你可以交给项目管家处理，也可以先忽略。`,
      facts: [],
      detail: body,
    };
  }
  return {
    title: plain(m?.subject || m?.title || `消息 #${m?.id || ""}`),
    summary: body,
    facts: [],
    detail: "",
  };
}

function humanMessageHtml(m, { compact = false } = {}) {
  const h = humanMessage(m);
  const summary = compact && h.summary.length > 260 ? `${h.summary.slice(0, 260)}...` : h.summary;
  const facts = h.facts.length
    ? `<div class="plain-facts">${h.facts
        .map(([k, v]) => `<span><b>${esc(k)}</b>${esc(v)}</span>`)
        .join("")}</div>`
    : "";
  const detail =
    h.detail && h.detail !== h.summary
      ? `<details class="plain-detail"><summary>查看细节</summary><pre>${esc(h.detail)}</pre></details>`
      : "";
  return `<div class="plain-summary">${esc(summary)}</div>${facts}${detail}`;
}

function toast(msg) {
  const el = $("#toast");
  el.textContent = msg;
  el.classList.add("show");
  setTimeout(() => el.classList.remove("show"), 2600);
}

function chipForLabel(label) {
  const m = { "老板结论": "blue", "需复核": "amber", "同步中": "green", "只追加": "", "自动留存": "" };
  return m[label] || "";
}

const TEST_META = {
  pass: { label: "测试通过", cls: "t-pass" },
  fail: { label: "测试未过", cls: "t-fail" },
  none: { label: "无测试", cls: "t-none" },
};
const CLAIM_META = {
  pass: "声称通过",
  fail: "声称未过",
  none: "未声称测试",
};

function resultCard(r) {
  const review = r.review_status || "approved";
  const who = workerLabel(r.verifier || r.assignee);
  const claimed = r.claimed_test_status || r.test_status || "none";
  const effective = review === "approved" ? r.test_status : "none";
  const t =
    review === "pending"
      ? { label: "等你决定", cls: "t-pending" }
      : review === "rejected"
        ? { label: "老板退回", cls: "t-fail" }
        : TEST_META[effective] || TEST_META.none;
  const fail = review === "rejected" || effective === "fail";
  const isUrl = /^(https?|file):\/\//i.test(r.preview || "");
  const prev = isUrl
    ? `<a class="product-link" href="${esc(r.preview)}" target="_blank" rel="noopener">打开成品</a>`
    : esc(plain(r.preview || ""));
  let imgs = "";
  try {
    const arr = JSON.parse(r.images || "[]");
    if (arr.length) imgs = `<div class="r-images">${arr.map((f) => `<img src="/artifacts/${esc(f)}" alt="">`).join("")}</div>`;
  } catch (_) {}
  const claimNote =
    review === "pending" && claimed !== "none"
      ? `<span class="muted small">${esc(who)} ${CLAIM_META[claimed] || claimed}</span>`
      : "";
  const bossActs =
    review === "pending"
      ? `<div class="review-actions">
      <button class="btn good" data-act="approve" data-kind="result" data-id="${r.id}" data-effective="${esc(claimed === "none" ? "pass" : claimed)}">通过</button>
      <button class="btn bad" data-act="reject" data-kind="result" data-id="${r.id}">退回</button>
    </div>`
      : review === "approved"
        ? `<div class="small muted">老板已通过 · ${esc(r.decided_at || "")}</div>`
        : `<div class="small muted">老板退回 · ${esc(r.decided_at || "")}</div>`;
  const targetLine = esc(plain(r.task_title || r.gate_target || "验收"));
  return `<article class="rcard ${fail ? "fail" : ""} ${review === "pending" ? "pending" : ""}">
    <div class="r-task">${targetLine} · ${esc(who)}</div>
    <div class="r-verdict">${esc(plain(r.verdict))}</div>
    <div class="r-meta"><span class="tbadge ${t.cls}">${t.label}</span>${claimNote}
      ${r.test_detail ? `<span>${esc(plain(r.test_detail))}</span>` : ""}</div>
    ${r.preview ? `<div class="r-preview">${prev}</div>` : ""}${imgs}
    ${r.diff && review !== "pending" ? `<details class="r-diff"><summary>幕后记录</summary><pre>${esc(plain(r.diff))}</pre></details>` : ""}
    ${bossActs}
  </article>`;
}

function reviewCard(item) {
  const kind = item.item_type;
  if (kind !== "gate_message") return "";
  const id = item.item_id ?? item.id;
  const h = humanMessage(item);
  const title = h.title || plain(item.subject || item.body?.slice(0, 80) || `消息 #${id}`);
  const approveText = isCodexSyncMessage(item) ? "交给管家" : "通过";
  const rejectText = isCodexSyncMessage(item) ? "忽略" : "退回";
  const actions = `<button class="btn good" data-act="approve" data-kind="gate_message" data-id="${id}">${approveText}</button>
         <button class="btn bad" data-act="reject" data-kind="gate_message" data-id="${id}">${rejectText}</button>`;
  return `<article class="review-card unread">
    <div class="review-top">
      <div><div class="review-title">${esc(title)}</div>
      <div class="small muted">${esc(workerLabel(item.sender))} → ${esc(workerLabel(item.target))} · ${esc(item.created_at || "")}</div></div>
      <span class="chip amber">等你点头</span></div>
    <div class="review-summary">${humanMessageHtml(item)}</div>
    <div class="review-actions">${actions}</div>
  </article>`;
}

function deliveryCard(msg) {
  const dels = msg.deliveries || [];
  const rows = dels.length
    ? dels
        .map((d) => {
          const err = d.last_error
            ? `<div class="delivery-error">${esc(plain(d.last_error))}</div>`
            : "";
          return `<div class="delivery-row">
        <span class="chip green">${esc(deliveryStatusLabel(d.status))}</span>
        <span>${esc(workerLabel(d.agent))}</span>${err}
      </div>`;
        })
        .join("")
    : `<div class="small muted">等执行同事来处理</div>`;
  const title = plain(msg.subject || msg.body?.slice(0, 60) || "已批准消息");
  return `<article class="trace-card">
    <div class="trace-top"><div><div class="trace-title">${esc(title)}</div>
    <div class="small muted">${esc(workerLabel(msg.sender))} → ${esc(workerLabel(msg.target))}</div></div>
    <span class="chip green">执行中</span></div>
    <div class="delivery-list">${rows}</div>
  </article>`;
}

function traceCard(t) {
  return `<article class="trace-card">
    <div class="trace-top"><div><div class="trace-title">${esc(plain(t.title))}</div>
    <div class="small muted">${esc(plain(t.status))} · ${esc(t.created_at)}</div></div>
    <span class="chip blue">记录</span></div>
    <div class="agent-output">${esc(plain(t.body))}</div>
    <div class="review-actions"><button class="btn" data-read="trace" data-id="${t.item_id ?? t.id}">标已读</button></div>
  </article>`;
}

function taskCard(t) {
  const id = t.item_id ?? t.id;
  return `<article class="trace-card">
    <div class="trace-top"><div><div class="trace-title">${esc(plain(t.title))}</div>
    <div class="small muted">${esc(workerLabel(t.assignee))} · ${esc(t.created_at || "")}</div></div><span class="chip amber">任务</span></div>
    <div class="agent-output">${esc(plain(t.reason || ""))}</div>
    <div class="review-actions"><button class="btn" data-read="task" data-id="${id}">标已读</button></div>
  </article>`;
}

function roleInboxCard(m) {
  const id = m.item_id ?? m.id;
  const h = humanMessage(m);
  const title = h.title || plain(m.subject || m.title || `#${id}`);
  return `<article class="trace-card">
    <div class="trace-top"><div><div class="trace-title">${esc(title)}</div>
    <div class="small muted">${esc(workerLabel(m.sender))} · ${esc(m.created_at || "")}</div></div>
    <span class="chip blue">复核</span></div>
    <div class="review-summary">${humanMessageHtml(m)}</div>
    <div class="review-actions"><button class="btn" data-read="message" data-id="${id}">标已读</button></div>
  </article>`;
}

function setBossTabBadge(tab, n) {
  const btn = $(`#bossViewTabs button[data-tab="${tab}"]`);
  if (!btn) return;
  const base = { overview: "总览", gate: "审批", workflow: "进展", results: "验收" }[tab] || tab;
  btn.textContent = n > 0 ? `${base} (${n})` : base;
}

function latestDelivery(message) {
  const ds = message.deliveries || [];
  return ds.length ? ds[ds.length - 1] : null;
}

function messageStatusMeta(message) {
  const delivery = latestDelivery(message);
  if (message.status === "pending") return { label: "待老板批准", cls: "amber" };
  if (message.status === "rejected") return { label: "已退回", cls: "red" };
  if (delivery?.status === "running") return { label: "执行中", cls: "blue" };
  if (delivery?.status === "failed") return { label: "执行失败", cls: "red" };
  if (delivery?.status === "delivered") return { label: "已完成", cls: "green" };
  if (delivery?.status === "queued") return { label: "已批准待执行", cls: "amber" };
  return { label: "已批准", cls: "green" };
}

function bossStatCard(label, value, hint, cls = "") {
  return `<div class="boss-stat ${cls}"><span>${esc(label)}</span><b>${esc(value)}</b><small>${esc(hint || "")}</small></div>`;
}

function roleFlowCard(role, messages, results) {
  const related = messages.filter((m) => m.target === role || m.sender === role);
  const running = related.filter((m) => latestDelivery(m)?.status === "running").length;
  const waiting = related.filter((m) => m.status === "pending" || latestDelivery(m)?.status === "queued").length;
  const failed = related.filter((m) => latestDelivery(m)?.status === "failed").length;
  const last = related[0];
  const produced = results.filter((r) => r.verifier === (role === "claude-pm" ? "codex-pm" : role === "codex-worker" ? "codex-fe" : "cursor-be"));
  const state = failed ? "有失败" : running ? "执行中" : waiting ? "等待中" : produced.length ? "有结果" : "待命";
  const cls = failed ? "red" : running ? "blue" : waiting ? "amber" : "green";
  return `<article class="flow-card">
    <div class="flow-card-top">
      <div><h3>${esc(workerLabel(role))}</h3><p>${esc(plain(last?.subject || "暂无新消息"))}</p></div>
      <span class="chip ${cls}">${state}</span>
    </div>
    <div class="flow-metrics">
      <span>来往 ${related.length}</span>
      <span>产出 ${produced.length}</span>
      <span>待处理 ${waiting + running}</span>
    </div>
  </article>`;
}

function messageTimelineCard(m) {
  const meta = messageStatusMeta(m);
  const delivery = latestDelivery(m);
  const h = humanMessage(m);
  const title = h.title || plain(m.subject || `消息 #${m.id}`);
  return `<article class="timeline-card">
    <div class="timeline-dot ${meta.cls}"></div>
    <div class="timeline-main">
      <div class="timeline-top">
        <div>
          <strong>${esc(title)}</strong>
          <div class="small muted">${esc(workerLabel(m.sender))} → ${esc(workerLabel(m.target))} · #${esc(m.id)} · ${esc(m.created_at || "")}</div>
        </div>
        <span class="chip ${meta.cls}">${esc(meta.label)}</span>
      </div>
      ${h.summary ? `<div class="timeline-body">${humanMessageHtml(m, { compact: true })}</div>` : ""}
      ${delivery?.last_error ? `<div class="delivery-error">${esc(plain(delivery.last_error))}</div>` : ""}
    </div>
  </article>`;
}

function renderBossStats({ gatePending, gateApproved, gateRejected, pendingResults }) {
  const running = gateApproved.filter((m) => latestDelivery(m)?.status === "running").length;
  const failed = gateApproved.filter((m) => latestDelivery(m)?.status === "failed").length;
  $("#bossStats").innerHTML = [
    bossStatCard("待你批准", gatePending.length, "新任务要不要开工", gatePending.length ? "hot" : ""),
    bossStatCard("正在执行", running, "同事正在处理", running ? "blue" : ""),
    bossStatCard("待验收", pendingResults.length, "最终成品等你看", pendingResults.length ? "amber" : ""),
    bossStatCard("审批历史", gateApproved.length + gateRejected.length, "已批 / 已退回"),
  ].join("");
}

function isBossFacingResult(r) {
  const title = r.gate_target || r.task_title || "";
  return r.verifier === "codex-pm" && /^PM 汇总/.test(title);
}

function isVisibleWorkflowMessage(m) {
  return m.sender !== "relay-system" && !String(m.context || "").includes("Internal relay continuation");
}

function renderBossOverview(gatePending, gateApproved, gateRejected, results) {
  const pendingResults = results.filter(
    (r) => isBossFacingResult(r) && (r.review_status || "pending") === "pending",
  );
  const messages = [...gatePending, ...gateApproved, ...gateRejected].sort((a, b) => (b.id || 0) - (a.id || 0));
  const mainResults = pendingResults.slice(0, 3);
  $("#bossOverview").innerHTML = `
    <div class="overview-grid">
      <section class="overview-main">
        <div class="section-title"><h2>老板待处理</h2><span class="muted small">先看这里</span></div>
        ${gatePending.length ? gatePending.map(reviewCard).join("") : ""}
        ${mainResults.length ? mainResults.map(resultCard).join("") : ""}
        ${!gatePending.length && !mainResults.length ? `<div class="empty-note">现在没有必须你处理的事项</div>` : ""}
      </section>
      <aside class="overview-side">
        <div class="section-title"><h2>团队进展</h2></div>
        ${["claude-pm", "codex-worker", "cursor-worker"].map((role) => roleFlowCard(role, messages, results)).join("")}
      </aside>
    </div>`;
}

function renderBossGate(gatePending, gateApproved, gateRejected) {
  const history = [...gateApproved, ...gateRejected].sort((a, b) => (b.id || 0) - (a.id || 0));
  $("#bossGate").innerHTML = `
    <div class="section-title"><h2>待批</h2><span>${gatePending.length} 条</span></div>
    ${gatePending.length ? gatePending.map(reviewCard).join("") : `<div class="empty-note">没有待批消息</div>`}
    <div class="section-title history-title"><h2>审批历史</h2><span>${history.length} 条</span></div>
    <div class="timeline">${history.map(messageTimelineCard).join("") || `<div class="empty-note">暂无审批历史</div>`}</div>`;
}

function renderBossWorkflow(gatePending, gateApproved, gateRejected, results) {
  const messages = [...gatePending, ...gateApproved, ...gateRejected].sort((a, b) => (b.id || 0) - (a.id || 0));
  $("#bossWorkflow").innerHTML = `
    <div class="flow-grid">${["claude-pm", "codex-worker", "cursor-worker"].map((role) => roleFlowCard(role, messages, results)).join("")}</div>
    <div class="section-title history-title"><h2>全部来往</h2><span>管家 / 前端 / 后端 / 老板</span></div>
    <div class="timeline">${messages.map(messageTimelineCard).join("") || `<div class="empty-note">暂无消息</div>`}</div>`;
}

const GROUP_ROLE_TO_GATE_ROLE = {
  "codex-pm": "claude-pm",
  "codex-fe": "codex-worker",
  "cursor-be": "cursor-worker",
  "codex-qa": "codex-qa",
};

function roleGateMessages(role, state) {
  const gateRole = GROUP_ROLE_TO_GATE_ROLE[role] || role;
  return [
    ...(state.gate_pending || []),
    ...(state.gate_approved || []),
    ...(state.gate_rejected || []),
  ]
    .filter(isVisibleWorkflowMessage)
    .filter((m) => m.sender === gateRole || m.target === gateRole)
    .sort((a, b) => (b.id || 0) - (a.id || 0))
    .slice(0, 12);
}

function renderRoleWorkflow(section, role, state) {
  const messages = roleGateMessages(role, state);
  const gateRole = GROUP_ROLE_TO_GATE_ROLE[role] || role;
  const workflow = section.querySelector(".role-workflow");
  if (!workflow) return;
  workflow.innerHTML = `
    <div class="section-title"><h2>最近进展</h2><span>${esc(workerLabel(gateRole))}</span></div>
    <div class="timeline">${messages.map(messageTimelineCard).join("") || `<div class="empty-note">暂无最近进展</div>`}</div>`;
}

function renderBossResultsView(pending, decided) {
  const showHistory = bossResultsView === "history";
  const pendingEl = $("#bossResultsPending");
  const doneEl = $("#bossResultsDone");
  if (pendingEl) pendingEl.style.display = showHistory ? "none" : "";
  if (doneEl) doneEl.style.display = showHistory ? "" : "none";
  $$("#bossResultsSubtabs button").forEach((b) => {
    b.classList.toggle("active", b.dataset.resultsView === bossResultsView);
  });
  if (showHistory) {
    doneEl.innerHTML = decided.length
      ? decided.map(resultCard).join("")
      : `<div class="empty-note">尚无已裁决记录</div>`;
  } else {
    pendingEl.innerHTML = pending.length
      ? pending.map(resultCard).join("")
      : `<div class="empty-note">暂无等你决定的成品</div>`;
  }
}

async function loadBoss() {
  const state = await api(`/api/boss/state?project=${encodeURIComponent(project)}`);
  const gatePending = (state.gate_pending || []).filter(isVisibleWorkflowMessage).map((m) => ({
    ...m,
    item_type: "gate_message",
    item_id: m.id,
    status: "pending",
  }));
  const gateApproved = (state.gate_approved || []).filter(isVisibleWorkflowMessage);
  const gateRejected = (state.gate_rejected || []).filter(isVisibleWorkflowMessage);
  const gateNote = state.gate_error
    ? `<div class="empty-note">协作后台暂时没连上: ${esc(plain(state.gate_error))}</div>`
    : "";
  const results = state.results || [];
  const bossResults = results.filter(isBossFacingResult);
  const pending = bossResults.filter((r) => (r.review_status || "pending") === "pending");
  const decided = bossResults.filter((r) => (r.review_status || "pending") !== "pending");
  renderBossStats({ gatePending, gateApproved, gateRejected, pendingResults: pending });
  $("#bossOverview").innerHTML = gateNote;
  if (!gateNote) renderBossOverview(gatePending, gateApproved, gateRejected, results);
  renderBossGate(gatePending, gateApproved, gateRejected);
  renderBossWorkflow(gatePending, gateApproved, gateRejected, results);
  if (gateNote) $("#bossGate").insertAdjacentHTML("afterbegin", gateNote);
  setBossTabBadge("gate", gatePending.length);
  setBossTabBadge("workflow", gateApproved.filter((m) => latestDelivery(m)?.status === "running").length);
  setBossTabBadge("results", pending.length);
  renderBossResultsView(pending, decided);
}

async function loadRole(section) {
  const role = section.dataset.role;
  const unreadBtn = section.querySelector(".role-tabs button.active[data-unread]");
  const unread = unreadBtn ? unreadBtn.dataset.unread === "true" : true;
  const [data, state] = await Promise.all([
    api(`/api/role-items?project=${encodeURIComponent(project)}&role=${encodeURIComponent(role)}&unread_only=${unread}`),
    api(`/api/boss/state?project=${encodeURIComponent(project)}`),
  ]);
  renderRoleWorkflow(section, role, state);
  const html = [
    ...(data.reviews || []).map(roleInboxCard),
    ...(data.tasks || []).map(taskCard),
    ...(data.traces || []).map(traceCard),
  ].join("");
  section.querySelector(".role-items").innerHTML = html || `<div class="empty-note">暂无痕迹</div>`;
  const m = section.querySelector(".role-metrics");
  if (m) {
    const n = (data.counts?.traces ?? 0) + (data.counts?.tasks ?? 0) + (data.counts?.reviews ?? 0);
    m.innerHTML = n
      ? `<span class="muted small">未读 ${n} 条</span>`
      : `<span class="muted small">暂无未读</span>`;
  }
}

async function loadDocs() {
  const data = await api("/api/docs");
  $("#docList").innerHTML = (data.docs || [])
    .map(
      (d) => `<article class="doc-item" data-path="${esc(d.path)}">
        <div class="doc-title"><span>${esc(d.name)}</span><span class="chip ${chipForLabel(d.label)}">${esc(d.label)}</span></div>
        <div class="doc-meta"><span class="chip">${esc(workerLabel(d.owner) || d.owner || "—")}</span></div></article>`
    )
    .join("") || `<div class="empty-note">无文档</div>`;
}

async function loadDiscussions() {
  const data = await api(`/api/discussions?project=${encodeURIComponent(project)}`);
  $("#discList").innerHTML = (data.discussions || [])
    .map(
      (d) => `<button type="button" class="review-card" data-id="${d.id}">
        <div class="review-title">${esc(d.title)}</div><div class="small muted">${esc(d.status)} · ${d.turn_count} 轮</div></button>`
    )
    .join("") || `<div class="empty-note">暂无讨论</div>`;
}

function mountPage(id) {
  $$(".page.role-page").forEach((p) => {
    stopRolePoll(p.dataset.role);
  });
  $$(".page").forEach((p) => p.classList.remove("active"));
  const page = $(`#${id}`);
  page.classList.add("active");
  if (id === "boss") page.innerHTML = PAGE_HTML.boss();
  else if (id === "discussion") page.innerHTML = PAGE_HTML.discussion();
  else if (id === "docs") page.innerHTML = PAGE_HTML.docs();
  else if (id === "pm") page.innerHTML = PAGE_HTML.role("项目管家", "角色 / 管家", "拆任务、挡住过程噪音、把最终结论交给老板");
  else if (id === "cursor") page.innerHTML = PAGE_HTML.role("后端同事", "角色 / 后端", "整理数据、处理支撑工作、给出可检查结果");
  else if (id === "frontend") page.innerHTML = PAGE_HTML.role("前端同事", "角色 / 前端", "把页面和交互做出来，给老板看得见的成品");
  else if (id === "qa") page.innerHTML = PAGE_HTML.role("Codex 质检", "角色 / 质检", "临时测试 Codex 对话框自动同步");
  wirePage(id);
}

async function onBossClick(e) {
  const btn = e.target.closest("[data-act]");
  if (btn) {
    const kind = btn.dataset.kind;
    const id = btn.dataset.id;
    const act = btn.dataset.act;
    if (kind === "result") {
      const body =
        act === "approve"
          ? { effective_test_status: btn.dataset.effective || "pass", decided_by: "you" }
          : { decided_by: "you" };
      await api(`/api/results/${id}/${act}`, { method: "POST", body });
      toast(act === "approve" ? "结果已通过" : "结果已退回");
    } else if (kind === "gate_message") {
      await api(`/api/gate/messages/${id}/${act}`, { method: "POST", body: {} });
      toast(act === "approve" ? "已通过 · 同事会开始处理" : "已退回");
    }
    await loadBoss();
    return;
  }
}

function wirePage(id) {
  if (id === "boss") {
    initBossDispatchForm();
    $("#bossDispatch").onclick = async () => {
      const panel = $("#bossDispatchPanel");
      const ta = $("#bossDispatchText");
      if (panel?._dispatchComposing) {
        toast("输入法正在组字，请稍候再点「发出待批」");
        return;
      }
      const btn = $("#bossDispatch");
      const { subject, body } = readDispatchPayload();
      if (!body) {
        toast("请填写任务内容");
        ta?.focus();
        return;
      }
      const target = $("#bossDispatchWorker").value;
      btn.disabled = true;
      try {
        const out = await api("/api/gate/messages", {
          method: "POST",
          body: {
            sender: "you",
            target,
            subject: subject || body.slice(0, 80),
            body,
            kind: "task",
          },
        });
        if (ta) ta.value = "";
        try {
          sessionStorage.removeItem(DISPATCH_DRAFT_KEY);
        } catch (_) {}
        const mid = out.id ?? out.message_id;
        toast(`已发给${workerLabel(target)} · 等你点头 #${mid ?? "?"}`);
        await loadBoss();
        if (mid) {
          const tabs = $("#bossViewTabs");
          if (tabs) tabs.querySelector('[data-view="gate"]')?.click();
        }
      } catch (err) {
        toast(err.message || String(err));
      } finally {
        btn.disabled = false;
      }
    };
    $$("#bossViewTabs button").forEach((b) => {
      b.onclick = () => {
        $$("#bossViewTabs button").forEach((x) => x.classList.remove("active"));
        b.classList.add("active");
        const v = b.dataset.view;
        bossView = v;
        $("#bossOverview").style.display = v === "overview" ? "" : "none";
        $("#bossGate").style.display = v === "gate" ? "" : "none";
        $("#bossWorkflow").style.display = v === "workflow" ? "" : "none";
        $("#bossResults").style.display = v === "results" ? "" : "none";
      };
    });
    const resultsSub = $("#bossResultsSubtabs");
    if (resultsSub) {
      resultsSub.onclick = (e) => {
        const b = e.target.closest("button[data-results-view]");
        if (!b) return;
        bossResultsView = b.dataset.resultsView;
        loadBoss().catch((err) => toast(err.message));
      };
    }
    $("#bossOverview").onclick = onBossClick;
    $("#bossGate").onclick = onBossClick;
    $("#bossResults").onclick = onBossClick;
    loadBoss().catch((e) => toast(e.message));
    if (!window._bossPoll) {
      window._bossPoll = setInterval(() => {
        const boss = $("#boss");
        if (boss?.classList.contains("active")) loadBoss().catch(() => {});
      }, 15000);
    }
  }
  if (id === "discussion") {
    $("#discSave").onclick = async () => {
      const d = await api("/api/discussions", {
        method: "POST",
        body: { project, title: $("#discTitle").value, initial_note: $("#discNote").value, owner: "you" },
      });
      currentDiscussion = d.discussion_id;
      toast("讨论已保存");
      await loadDiscussions();
    };
    $("#discNew").onclick = () => { currentDiscussion = null; };
    $("#discList").onclick = (e) => {
      const c = e.target.closest("[data-id]");
      if (c) currentDiscussion = Number(c.dataset.id);
    };
    $("#discFinalize").onclick = async () => {
      if (!currentDiscussion) return alert("先选择讨论");
      await api(`/api/discussions/${currentDiscussion}/finalize`, {
        method: "POST",
        body: {
          conclusion: $("#discConclusion").value,
          doc_path: $("#discDocPath").value,
          append_to_doc: true,
        },
      });
      toast("结论已写入");
    };
    loadDiscussions().catch((e) => toast(e.message));
  }
  if (id === "docs") {
    $("#docsReload").onclick = () => loadDocs().catch((e) => toast(e.message));
    $("#docList").onclick = async (e) => {
      const item = e.target.closest("[data-path]");
      if (!item) return;
      $$("#docList .doc-item").forEach((x) => x.classList.remove("active"));
      item.classList.add("active");
      const d = await api(`/api/docs/read?path=${encodeURIComponent(item.dataset.path)}`);
      $("#docPreview").innerHTML = `<h2>${esc(d.path)}</h2><pre>${esc(d.content)}</pre>`;
    };
    loadDocs().catch((e) => toast(e.message));
  }
  if (["pm", "cursor", "frontend", "qa"].includes(id)) {
    const page = $(`#${id}`);
    const role = page.dataset.role;
    const reload = () => loadRole(page).catch((e) => toast(e.message));
    page.querySelector(".role-tabs").onclick = async (e) => {
      const b = e.target.closest("button[data-unread]");
      if (!b) return;
      $$(".role-tabs button[data-unread]", page).forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      await reload();
    };
    const refreshBtn = page.querySelector("#roleReload");
    if (refreshBtn) refreshBtn.onclick = () => reload();
    page.querySelector(".role-items").onclick = async (e) => {
      const read = e.target.closest("[data-read]");
      if (!read) return;
      await api("/api/reads", {
        method: "POST",
        body: { project, role, item_type: read.dataset.read, item_id: Number(read.dataset.id) },
      });
      await reload();
    };
    startRolePoll(page);
    reload();
  }
}

const rolePollers = new Map();

function stopRolePoll(role) {
  const t = rolePollers.get(role);
  if (t) {
    clearInterval(t);
    rolePollers.delete(role);
  }
}

function startRolePoll(section) {
  const role = section.dataset.role;
  if (!role) return;
  stopRolePoll(role);
  rolePollers.set(
    role,
    setInterval(() => {
      if (!section.classList.contains("active")) return;
      loadRole(section).catch(() => {});
    }, 15000),
  );
}

$$(".nav button").forEach((btn) => {
  btn.addEventListener("click", () => {
    $$(".nav button").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    mountPage(btn.dataset.page);
  });
});

mountPage("boss");
