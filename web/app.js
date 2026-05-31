/** Think Workbench UI — agent-group HTTP API only (v0.4 workflow layer). */
const project = new URLSearchParams(location.search).get("project") || "think-act";
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];

const PAGE_HTML = {
  boss: () => `
    <div class="topbar">
      <div><div class="crumb">Think 项目 / 老板</div><h1>老板 · 待批复与结果验收</h1></div>
      <div class="tabs" id="bossViewTabs">
        <button class="active" data-view="gate">待批复</button>
        <button data-view="results">结果验收</button>
      </div>
    </div>
    <div class="panel flat" style="margin-bottom:16px">
      <div class="panel-head"><h2>派活</h2><span class="chip blue">策略闸门</span></div>
      <div class="panel-body">
        <div class="row" style="display:grid;grid-template-columns:1fr 130px 170px auto;gap:8px">
          <input id="bossTaskTitle" type="text" placeholder="任务标题">
          <select id="bossAssignee"><option value="cursor">cursor</option><option value="codex">codex</option><option value="codex-pm">codex-pm</option></select>
          <select id="bossAction">
            <option value="implement">普通实现</option><option value="test">测试验证</option>
            <option value="change_contract">改接口契约</option><option value="change_schema">改 schema</option>
          </select>
          <button class="btn primary" id="bossDispatch">派活</button>
        </div>
      </div>
    </div>
    <div id="bossGate" class="review-list"></div>
    <div id="bossResults" class="result-list" style="display:none"></div>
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
      <div class="tabs role-tabs"><button class="active" data-unread="true">未读</button><button data-unread="false">全部</button></div>
    </div>
    <div class="role-head">
      <div><h2>${title}</h2><div class="muted small" style="margin-top:6px">${hint}</div></div>
      <div class="heartbeat role-metrics"></div>
    </div>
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

function resultCard(r) {
  const t = TEST_META[r.test_status] || TEST_META.none;
  const fail = r.test_status === "fail";
  const prev = /^https?:\/\//i.test(r.preview || "")
    ? `<a href="${esc(r.preview)}" target="_blank" rel="noopener">${esc(r.preview)}</a>`
    : esc(r.preview || "");
  let imgs = "";
  try {
    const arr = JSON.parse(r.images || "[]");
    if (arr.length) imgs = `<div class="r-images">${arr.map((f) => `<img src="/artifacts/${esc(f)}" alt="">`).join("")}</div>`;
  } catch (_) {}
  return `<article class="rcard ${fail ? "fail" : ""}">
    <div class="r-task">任务: ${esc(r.task_title)} · ${esc(r.assignee)}</div>
    <div class="r-verdict">${esc(r.verdict)}</div>
    <div class="r-meta"><span class="tbadge ${t.cls}">${t.label}</span>
      ${r.test_detail ? `<span>${esc(r.test_detail)}</span>` : ""}
      ${r.verifier ? `<span>${esc(r.verifier)}</span>` : ""}</div>
    ${r.preview ? `<div class="r-preview">预览: ${prev}</div>` : ""}${imgs}
    ${r.diff ? `<details class="r-diff"><summary>技术 diff(默认隐藏)</summary><pre>${esc(r.diff)}</pre></details>` : ""}
  </article>`;
}

function reviewCard(item) {
  const kind = item.item_type;
  const id = item.item_id ?? item.id;
  const title = item.title || item.subject || `#${id}`;
  const body = item.body || item.reason || "";
  const tag = kind === "task" ? item.action_class : (item.context || item.kind || "review");
  const chip = String(tag).includes("schema") || String(tag).includes("contract") ? "amber" : "blue";
  const actions =
    kind === "task"
      ? `<button class="btn good" data-act="approve" data-kind="task" data-id="${id}">批准开工</button>
         <button class="btn bad" data-act="reject" data-kind="task" data-id="${id}">拒绝</button>`
      : `<button class="btn good" data-act="approve" data-kind="message" data-id="${id}">通过</button>
         <button class="btn bad" data-act="reject" data-kind="message" data-id="${id}">退回</button>`;
  return `<article class="review-card unread">
    <div class="review-top">
      <div><div class="review-title">${esc(title)}</div>
      <div class="small muted">${esc(item.sender || item.assignee || "")} · ${esc(item.created_at || "")}</div></div>
      <span class="chip ${chip}">${esc(tag)}</span></div>
    <div class="review-summary agent-output">${esc(body)}</div>
    <div class="kv">
      <div><span>状态</span><b>${esc(item.status)}</b></div>
      <div><span>类型</span><b>${esc(kind)}</b></div>
      <div><span>级别</span><b>${esc(item.level || "—")}</b></div>
    </div>
    <div class="review-actions">
      <button class="btn" data-read="${kind}" data-id="${id}">标已读</button>${actions}
    </div>
  </article>`;
}

function traceCard(t) {
  return `<article class="trace-card">
    <div class="trace-top"><div><div class="trace-title">${esc(t.title)}</div>
    <div class="small muted">${esc(t.status)} · ${esc(t.created_at)}</div></div>
    <span class="chip blue">trace</span></div>
    <div class="agent-output">${esc(t.body)}</div>
    <div class="review-actions"><button class="btn" data-read="trace" data-id="${t.item_id ?? t.id}">标已读</button></div>
  </article>`;
}

function taskCard(t) {
  return `<article class="trace-card">
    <div class="trace-top"><div><div class="trace-title">${esc(t.title)}</div>
    <div class="small muted">task · ${esc(t.status)}</div></div><span class="chip amber">task</span></div>
    <div class="agent-output">${esc(t.reason || "")}</div>
  </article>`;
}

async function loadBoss() {
  const state = await api(`/api/state?project=${encodeURIComponent(project)}`);
  const gate = [
    ...state.awaiting_tasks.map((t) => ({ ...t, item_type: "task", item_id: t.id })),
    ...state.pending.map((m) => ({ ...m, item_type: "message", item_id: m.id })),
  ];
  $("#bossGate").innerHTML = gate.length ? gate.map(reviewCard).join("") : `<div class="empty-note">没有待批复事项</div>`;
  const results = state.results || [];
  $("#bossResults").innerHTML = results.length
    ? results.map(resultCard).join("")
    : `<div class="empty-note">暂无结果卡</div>`;
}

async function loadRole(section) {
  const role = section.dataset.role;
  const unread = section.querySelector(".role-tabs button.active")?.dataset.unread === "true";
  const data = await api(
    `/api/role-items?project=${encodeURIComponent(project)}&role=${encodeURIComponent(role)}&unread_only=${unread}`
  );
  const html = [...(data.traces || []).map(traceCard), ...(data.tasks || []).map(taskCard)].join("");
  section.querySelector(".role-items").innerHTML = html || `<div class="empty-note">暂无痕迹</div>`;
  const m = section.querySelector(".role-metrics");
  if (m) {
    m.innerHTML = `
      <div class="metric"><span>痕迹</span><b>${data.counts?.traces ?? 0}</b></div>
      <div class="metric"><span>任务</span><b>${data.counts?.tasks ?? 0}</b></div>
      <div class="metric"><span>复核</span><b>${data.counts?.reviews ?? 0}</b></div>`;
  }
}

async function loadDocs() {
  const data = await api("/api/docs");
  $("#docList").innerHTML = (data.docs || [])
    .map(
      (d) => `<article class="doc-item" data-path="${esc(d.path)}">
        <div class="doc-title"><span>${esc(d.name)}</span><span class="chip ${chipForLabel(d.label)}">${esc(d.label)}</span></div>
        <div class="doc-meta"><span class="chip">${esc(d.owner)}</span></div></article>`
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
  $$(".page").forEach((p) => p.classList.remove("active"));
  const page = $(`#${id}`);
  page.classList.add("active");
  if (id === "boss") page.innerHTML = PAGE_HTML.boss();
  else if (id === "discussion") page.innerHTML = PAGE_HTML.discussion();
  else if (id === "docs") page.innerHTML = PAGE_HTML.docs();
  else if (id === "pm") page.innerHTML = PAGE_HTML.role("Codex PM", "角色 / PM", "拆任务、留痕、升级老板");
  else if (id === "cursor") page.innerHTML = PAGE_HTML.role("Cursor 后端", "角色 / 后端", "接口、数据、客观测试");
  else if (id === "frontend") page.innerHTML = PAGE_HTML.role("Codex 前端", "角色 / 前端", "界面、真机、截图");
  wirePage(id);
}

async function onBossClick(e) {
  const btn = e.target.closest("[data-act]");
  if (btn) {
    const kind = btn.dataset.kind;
    const id = btn.dataset.id;
    const act = btn.dataset.act;
    await api(`/api/${kind === "task" ? "tasks" : "messages"}/${id}/${act}`, { method: "POST", body: {} });
    toast(act === "approve" ? "已批准" : "已拒绝");
    await loadBoss();
    return;
  }
  const read = e.target.closest("[data-read]");
  if (read) {
    await api("/api/reads", {
      method: "POST",
      body: { project, role: "you", item_type: read.dataset.read, item_id: Number(read.dataset.id) },
    });
    await loadBoss();
  }
}

function wirePage(id) {
  if (id === "boss") {
    $("#bossDispatch").onclick = async () => {
      await api("/api/tasks", {
        method: "POST",
        body: {
          project,
          title: $("#bossTaskTitle").value,
          assignee: $("#bossAssignee").value,
          action_class: $("#bossAction").value,
          by: "you",
        },
      });
      $("#bossTaskTitle").value = "";
      toast("已派活");
      await loadBoss();
    };
    $$("#bossViewTabs button").forEach((b) => {
      b.onclick = () => {
        $$("#bossViewTabs button").forEach((x) => x.classList.remove("active"));
        b.classList.add("active");
        const gate = b.dataset.view === "gate";
        $("#bossGate").style.display = gate ? "" : "none";
        $("#bossResults").style.display = gate ? "none" : "";
      };
    });
    $("#bossGate").onclick = onBossClick;
    loadBoss().catch((e) => toast(e.message));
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
  if (["pm", "cursor", "frontend"].includes(id)) {
    const page = $(`#${id}`);
    const role = page.dataset.role;
    page.querySelector(".role-tabs").onclick = async (e) => {
      const b = e.target.closest("button[data-unread]");
      if (!b) return;
      $$(".role-tabs button", page).forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      await loadRole(page);
    };
    page.querySelector(".role-items").onclick = async (e) => {
      const read = e.target.closest("[data-read]");
      if (!read) return;
      await api("/api/reads", {
        method: "POST",
        body: { project, role, item_type: read.dataset.read, item_id: Number(read.dataset.id) },
      });
      await loadRole(page);
    };
    loadRole(page).catch((e) => toast(e.message));
  }
}

$$(".nav button").forEach((btn) => {
  btn.addEventListener("click", () => {
    $$(".nav button").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    mountPage(btn.dataset.page);
  });
});

mountPage("boss");
