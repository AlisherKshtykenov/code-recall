// «Расследование»: в рабочем коде один дефект. Улика (свой тест) доказывает его, починка подтверждается скрытыми тестами.

async function startDrill(taskId, { solved = true } = {}) {
  if (!solved && !confirm("Ты ещё не писал эту задачу с нуля. В расследовании ты увидишь почти готовое решение. Продолжить?")) return;
  const box = document.createElement("div");
  box.className = "modal-back";
  box.innerHTML = '<div class="modal drill-wait" role="status"><div class="spinner">Вношу дефект и проверяю, что тесты его ловят</div><p class="muted small">Обычно до 20 секунд: на задачах с torch дольше.</p></div>';
  document.body.appendChild(box);
  try {
    let r = await api(`/api/tasks/${taskId}/drills`, { method: "POST" });
    if (r.job) r = (await followJob(r.job)).result || {};
    if (!r.drill) throw new Error(r.error || "расследование не началось");
    location.hash = `#/drill/${r.drill}`;
  } catch (e) { toast(e.message, true); }
  finally { box.remove(); }
}

// блок на странице задачи
async function drillBlock(box, t) {
  const s = await api(`/api/tasks/${t.id}/drills`).catch(() => null);
  if (!s || !document.body.contains(box) || (!s.total && !s.history.length)) return;
  const done = s.history.filter(h => h.status !== "active");
  const note = s.active ? "Есть незаконченное: улика и код на месте."
    : done.length ? `Разобрано ${s.seen} из ${s.total}${s.clean ? `, чисто ${s.clean}` : ""}. Следующим будет ${s.seen < s.total ? "новый дефект" : "один из прошлых"}.`
      : `${s.total} ${plural(s.total, "дефект", "дефекта", "дефектов")} в запасе. В код внесена ошибка: докажи её своим тестом и почини.`;
  box.innerHTML = `<div class="drill-card"><span class="dc-ico">${ICON.search}</span><div class="grow"><b>Расследование</b><div class="muted small">${note}</div></div>
    ${s.total || s.active ? `<button id="drill-go">${s.active ? "Продолжить" : "Начать"}</button>` : ""}</div>`;
  const b = $("#drill-go", box);
  if (b) b.onclick = () => s.active ? (location.hash = `#/drill/${s.active}`) : startDrill(t.id, { solved: s.solved_before });
}

async function viewDrill(id) {
  let d = await api(`/api/drills/${id}`);
  if (d.status !== "active") return drillReport(d);
  const base = `/api/drills/${id}`, loadedAt = Date.now(), totalMs = () => Math.round(d.total_ms0 + Date.now() - loadedAt);
  d.total_ms0 = d.total_ms;
  const said = { clue: null, fix: null };  // последний приговор каждой проверки
  let busy = null, ended = false;

  const stepHtml = (k, n, title, text, btn) => {
    const ok = k === "clue" && d.clue_ok, v = said[k];
    return `<section class="dstep ${ok ? "done" : ""}"><header><span class="dn">${ok ? ICON.check : n}</span><b>${title}</b></header>
      <p class="muted small">${text}</p>
      <button id="d-${k}" class="${k === (d.clue_ok ? "fix" : "clue") ? "primary" : ""}" ${busy ? "disabled" : ""}>${btn}</button>
      <div class="verdict ${busy === k ? "" : v ? (v.ok ? "ok" : "bad") : ""}" role="status">${busy === k ? '<span class="spinner">проверяю</span>' : v ? esc(v.text) : ""}</div></section>`;
  };
  const code = d.code_files.map(f => `<span class="mono">${esc(f)}</span>`).join(", ");
  const paint = el => {
    if (!el) return;
    const open = $("details.d-readme", el)?.open;
    el.innerHTML = `<div class="label">Что замечено</div><p class="symptom">${esc(d.symptom)}</p>
      ${stepHtml("clue", 1, "Улика", 'Напиши в <span class="mono">clue.py</span> тест, который проходит на верном коде и падает на этом.', "Проверить улику")}
      ${stepHtml("fix", 2, "Починка", `Исправь ${code}. Скрытые тесты задачи подтвердят.${d.clue_ok ? "" : " Можно и без улики, но в журнале так и останется."}`, "Проверить починку")}
      <section class="dhints"><div class="label">Подсказки</div>
        ${d.hints.map(h => `<div class="dhint"><b>${esc(h.title)}</b><div class="${/тест|Строка/.test(h.title) ? "mono small" : ""}">${esc(h.text)}</div></div>`).join("")}
        ${d.next_hint ? `<button class="small ghost" id="d-hint">Подсказка ${d.hints.length + 1} из ${d.hints_total}: ${esc(d.next_hint[0].toLowerCase() + d.next_hint.slice(1))}</button>` : '<p class="faint small">Подсказок больше нет.</p>'}</section>
      ${d.description ? `<details class="d-readme" ${open ? "open" : ""}><summary>Описание задачи</summary><div class="md">${md(d.description)}</div></details>` : ""}
      <button class="small link" id="d-give">Закончить и открыть разбор</button>`;
    $("#d-clue", el).onclick = () => judge("clue");
    $("#d-fix", el).onclick = () => judge("fix");
    const h = $("#d-hint", el);
    if (h) h.onclick = async () => { h.disabled = true; try { const n = await api(`${base}/hint`, { method: "POST" }); d.hints = n.hints; d.next_hint = n.next_hint; } catch (e) { toast(e.message, true); } repaint(); };
    $("#d-give", el).onclick = giveUp;
  };
  const repaint = () => { const el = $("#left-body"); if (el && !ended && $(".symptom", el)) paint(el); };
  const saveTime = () => ended ? null : api(`${base}/time`, { method: "PUT", json: { total_ms: totalMs() }, keepalive: true }).catch(() => {});

  async function judge(k) {
    if (busy || ended) return;
    busy = k; ide.showLeft("case"); repaint();
    try {
      await ide.saveAll();
      await saveTime();
      let r = await api(`${base}/${k}`, { method: "POST" });
      if (r.job) r = (await followJob(r.job, null, () => ide.alive)).result;
      if (!ide.alive) return;
      said[k] = r?.verdict || { ok: false, text: "Сервер потерял проверку. Запусти её ещё раз." };
      if (k === "clue" && said.clue.ok) d.clue_ok = true;
      if (k === "fix" && said.fix.ok) return finish();
    } catch (e) { said[k] = { ok: false, text: e.message }; }
    finally { busy = null; }
    repaint();
  }
  async function giveUp() {
    if (busy) return toast("дождись конца проверки", true);
    if (!confirm("Закончить расследование и открыть разбор? Вернуться к нему уже нельзя.")) return;
    try { await ide.saveAll(); await saveTime(); await api(`${base}/giveup`, { method: "POST" }); finish(); }
    catch (e) { toast(e.message, true); }
  }
  function finish() { ended = true; ide.dispose(); current = null; viewDrill(id); }

  current = await openIDE(view, {
    title: `${d.title} · расследование`, heading: d.title, base, back: `#/task/${d.task_id}`, badges: `<span class="badge plan">расследование</span>${modeBadge(d.mode)}`,
    python: d.python, main: "", pyFiles: d.files, preload: d.files, hiddenTests: true, noTests: true, open: [d.clue_file, d.main_file],
    leftTab: "case", leftTabs: [{ id: "case", label: "Дело", render: paint }],
    tabNote: p => p === d.clue_file ? '<span class="role">улика</span>' : "",
    runnable: p => p !== d.clue_file,
    run: path => api(`${base}/run`, { method: "POST", json: { path } }).then(r => r.job),
    exec: c => api(`${base}/exec`, { method: "POST", json: { code: c } }).then(r => r.job),
    stop: () => api(`${base}/stop`, { method: "POST" }),
    onShortcut: () => judge(d.clue_ok ? "fix" : "clue"),
    buttons: (el, ide, sub, menu) => {
      el.innerHTML = `<span class="timer" id="timer" title="время расследования">${ICON.clock}${fmtMs(totalMs())}</span>`;
      menu.innerHTML = '<button class="menu-item" id="d-reset">↺ Вернуть файл к началу</button>';
      $("#d-reset", menu).onclick = async () => {
        const p = ide.current;
        if (!d.files.includes(p)) return toast("открой clue.py или файл задачи", true);
        if (!confirm(`Вернуть ${p} к началу расследования? Твои правки в нём пропадут.`)) return;
        try { ide.models[p].setValue((await api(`${base}/reset`, { method: "POST", json: { path: p } })).content); await ide.save(p); } catch (e) { toast(e.message, true); }
      };
    },
  });
  const ide = current;
  const tick = setInterval(() => { const t = $("#timer"); if (t) t.innerHTML = ICON.clock + fmtMs(totalMs()); }, 1000);
  const auto = setInterval(saveTime, 15000);
  const onHide = () => { ide.flush(); saveTime(); };
  window.addEventListener("pagehide", onHide);
  const dispose = ide.dispose;
  ide.dispose = () => { clearInterval(tick); clearInterval(auto); window.removeEventListener("pagehide", onHide); saveTime(); dispose(); };
}

// ---------------- разбор ----------------
async function drillReport(d) {
  const b = d.debrief, s = await api(`/api/tasks/${d.task_id}/drills`).catch(() => null);
  const again = s && !s.active && s.total && (s.seen < s.total || d.status === "gave_up");
  const fact = (title, big, small) => `<div class="card"><div class="muted">${title}</div><div class="big-n">${big}</div><div class="faint small">${small}</div></div>`;
  view.innerHTML = `<div class="report-page drill-report">
    <div class="row page-head"><div><div class="muted">Расследование · ${fmtDate(d.finished_at)} · ${fmtMs(d.total_ms)}</div>
      <div class="row"><h1 style="margin:0">${esc(d.title)}</h1>${modeBadge(d.mode)}<span class="badge dot ${d.status === "fixed" ? "ok" : "warn"}">${d.status === "fixed" ? "починено" : "открыт разбор"}</span></div></div>
      <span class="grow"></span><a class="btn link" href="#/task/${d.task_id}">К задаче</a>
      ${again ? '<button id="d-again">Ещё одно расследование</button>' : ""}<button class="primary" id="d-write">Написать с нуля</button></div>
    <div class="d-facts">
      ${fact("Улика", d.clue_ok ? "найдена" : "не найдена", d.clue_tries ? `${d.clue_tries} ${plural(d.clue_tries, "проверка", "проверки", "проверок")}` : "не проверялась")}
      ${fact("Починка", d.status === "fixed" ? "подтверждена" : "нет", d.fix_tries ? `${d.fix_tries} ${plural(d.fix_tries, "проверка", "проверки", "проверок")}` : "не проверялась")}
      ${fact("Подсказки", d.hints.length ? `${d.hints.length} из ${d.hints_total}` : "не открывались", d.hints.length ? "ступеней открыто" : "")}</div>
    <div class="card"><div class="label">Что было замечено</div><p class="symptom">${esc(d.symptom)}</p>
      <div class="label mt">Где дефект</div><p class="mono small muted">${esc(b.file)}, строка ${b.line}</p>
      <pre class="d-line"><span class="del">− ${esc(b.now)}</span>\n<span class="add">+ ${esc(b.was)}</span></pre>
      <div class="label mt">Принцип</div><p>${esc(b.principle)}</p>
      <div class="label mt">Почему это важно</div><p>${esc(b.why)}</p></div>
    <div class="card">${b.clue ? `<div class="label">Твоя улика</div><pre class="d-code"><code id="d-clue-code">${esc(b.clue)}</code></pre>`
      : `<div class="label">На чём её можно было поймать</div><p>${esc(b.inputs)}</p>${b.sample ? `<div class="label mt">Например, такой уликой</div><pre class="d-code"><code id="d-clue-code">${esc(b.sample)}</code></pre>` : ""}`}
      <details><summary class="muted small">Тесты задачи, которые падали: ${b.failing.length}</summary><ul class="plain mono small">${b.failing.map(f => `<li>${esc(f.name)}</li>`).join("")}</ul></details></div>
    ${d.status === "fixed" && !b.same_fix ? `<div class="card rp-diff"><div class="rp-dh"><b>${esc(b.file)}</b><span class="muted small">твоя починка и исходный код отличаются по записи, но тесты проходят оба</span></div><div class="rp-dv" id="d-diff"></div></div>` : ""}
    <p class="faint small">На расписание повторений расследование не влияет: читать код и писать его по памяти — разные навыки.</p></div>`;
  if (window.monaco && (b.clue || b.sample)) monaco.editor.colorize(b.clue || b.sample, "python", {}).then(h => { const c = $("#d-clue-code"); if (c) c.innerHTML = h; });
  $("#d-write").onclick = () => startAttempt(d.task_id, "scratch");
  const a = $("#d-again");
  if (a) a.onclick = () => startDrill(d.task_id);
  const box = $("#d-diff");
  if (box) { const v = await diffSwitcher(box, b.mine, b.correct, ["исходный", "мой код"]); current = { dispose: () => v.dispose?.() }; }
}

// ---------------- история проверок в отчёте попытки ----------------
const CHECK_STATUS = { fatal: "не запустилось", timeout: "лимит времени", stopped: "остановлено", running: "прервано" };
async function checkStory(box, a) {
  const runs = await apiList(`/api/attempts/${a.id}/checks`);
  if (!document.body.contains(box)) return;
  if (!runs.length) { box.innerHTML = a.checks ? '<p class="muted small">Для этой попытки истории нет: она сдана до появления записи проверок.</p>' : ""; return; }
  const list = (names, cls, word) => names.length ? `<div class="small"><span class="${cls}">${word}</span> <span class="mono">${names.slice(0, 4).map(esc).join(", ")}</span>${names.length > 4 ? ` <span class="faint">и ещё ${names.length - 4}</span>` : ""}</div>` : "";
  box.innerHTML = `<div class="card"><div class="label">Ход решения: ${runs.length} ${plural(runs.length, "проверка", "проверки", "проверок")}</div>${runs.map(r => {
    const files = Object.entries(r.diff);
    return `<div class="crun"><span class="mono faint">${fmtMs(r.ms)}</span><div><div class="row"><b>${r.kind === "submit" ? "Сдача" : `Проверка ${r.n}`}</b>
        ${r.status === "ok" ? `<span class="score-b ${r.passed === r.total ? "ok" : "err"}">${r.passed}/${r.total}</span>` : `<span class="badge warn">${CHECK_STATUS[r.status] || r.status}</span>`}</div>
      ${r.note ? `<div class="small muted mono">${esc(r.note.split("\n")[0])}</div>` : ""}
      ${list(r.fixed, "ok", "починилось:")}${list(r.failed.map(f => f.name), "err", "упало:")}
      ${files.length ? `<details><summary class="small muted">что изменилось в коде с прошлой проверки</summary>${files.map(([, txt]) => `<div class="diff">${diffHtml(txt)}</div>`).join("")}</details>`
        : r.n > 1 ? '<div class="faint small">код не менялся</div>' : ""}</div></div>`; }).join("")}</div>`;
}

// ---------------- README на повторе: разделы с ответом свёрнуты ----------------
const README_LOCK = { apply: "Как применять", how: "Как работает" };
function lockedReadme(a) {
  const r = splitReadme(a.description), opened = new Set(a.readme_opened || []);
  if (!a.repeat || (!r.apply.trim() && !r.how.trim())) return `<div class="md">${a.description ? md(a.description) : '<p class="muted">описания нет</p>'}</div>`;
  const part = k => r[k].trim() ? `<details class="locked" data-sec="${k}" ${opened.has(k) ? "open" : ""}><summary>${opened.has(k) ? "" : ICON.lock}${README_LOCK[k]}</summary><div class="md">${md(r[k])}</div></details>` : "";
  return `<div class="md">${md(r.intro)}</div><p class="faint small">Это повтор: сначала вспомни сам. На оценку открытие не влияет, в отчёте останется отметка.</p>${part("apply")}${part("how")}${r.rest.trim() ? `<div class="md">${md(r.rest)}</div>` : ""}`;
}
function bindLockedReadme(el, a) {
  $$("details.locked", el).forEach(x => x.ontoggle = () => {
    if (!x.open || a.status !== "active" || a.readme_opened.includes(x.dataset.sec)) return;
    a.readme_opened.push(x.dataset.sec);
    api(`/api/attempts/${a.id}/readme`, { method: "POST", json: { section: x.dataset.sec } }).catch(e => toast(e.message, true));
  });
}
