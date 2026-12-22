// «По кускам»: тот же алгоритм, но данные приходят порциями. Четыре функции в stream.py, судит закон, а не готовый ответ.

async function startTransfer(taskId) {
  try { location.hash = `#/transfer/${(await api(`/api/tasks/${taskId}/transfers`, { method: "POST" })).transfer}`; }
  catch (e) { toast(e.message, true); }
}

// блок на странице задачи
async function transferBlock(box, t) {
  const s = await api(`/api/tasks/${t.id}/transfers`).catch(() => null);
  if (!s || !document.body.contains(box) || (!s.available && !s.history.length)) return;
  const last = s.history.find(h => h.status !== "active");
  const note = s.active ? "Есть незаконченное: код на месте." : s.solved ? `Решено${s.clean ? " без подсказок" : ""}. Можно пройти ещё раз с чистого листа.`
    : last ? "В прошлый раз открыт разбор. Попробуй собрать решение сам."
      : `${s.title}. Данные приходят порциями: реши, что из них помнить.${s.solved_before ? "" : " Сначала напиши эту задачу с нуля, так будет понятнее."}`;
  box.innerHTML = `<div class="drill-card"><span class="dc-ico">${ICON.blocks}</span><div class="grow"><b>По кускам</b><div class="muted small">${esc(note)}</div></div>
    ${!s.active && last ? `<a class="btn link" href="#/transfer/${last.id}">Разбор</a>` : ""}
    ${s.available || s.active ? `<button id="transfer-go">${s.active ? "Продолжить" : last ? "Ещё раз" : "Начать"}</button>` : ""}</div>`;
  const b = $("#transfer-go", box);
  if (b) b.onclick = () => startTransfer(t.id);
}

// отчёт о попытке: после верной сдачи «с нуля» — та же задача по кускам
async function transferOffer(box, a) {
  const r = a.report?.result;
  if (!box || (a.mode || "scratch") !== "scratch" || !r?.total || r.hollow || r.passed !== r.total) return;
  const s = await api(`/api/transfers/suggest?task_id=${a.task_id}`).catch(() => null);
  if (!s?.available || !document.body.contains(box)) return;
  box.innerHTML = `<button title="${esc(s.title)}">То же по кускам</button>`;
  $("button", box).onclick = () => startTransfer(a.task_id);
}

// итог занятия: одно условие к задаче, которую целиком уже написал
async function transferSuggest(box) {
  const s = (await api("/api/transfers/suggestion").catch(() => null))?.suggestion;
  if (!box || !s || !document.body.contains(box)) return;
  box.innerHTML = `<section class="tcard"><header><i class="dot-new"></i><h2>По кускам</h2><span class="grow"></span><span class="faint small">на сроки повторений не влияет</span></header>
    <div class="trow2"><div class="tr-main"><b class="mono">${esc(s.name)}</b><div class="small">${esc(s.title)}</div><div class="muted small">${esc(s.reason)}</div></div>
      <button class="small">${s.transfer ? "Продолжить" : "Попробовать"}</button></div></section>`;
  $("button", box).onclick = () => s.transfer ? (location.hash = `#/transfer/${s.transfer}`) : startTransfer(s.task_id);
}

// вердикт: что нарушено, самый короткий пример, строка в коде
function transferVerdict(v) {
  const c = v.case;
  const parts = c?.chunks.length ? `<div class="scroll-x"><table class="x-parts"><thead><tr><th>порция</th>${c.names.map(n => `<th class="mono">${esc(n)}</th>`).join("")}</tr></thead><tbody>
      ${c.chunks.map((row, i) => `<tr><td>${i + 1}</td>${row.every(x => x === "[]") ? `<td colspan="${row.length}" class="faint">пустая</td>`
        : row.map(x => `<td class="mono">${esc(x).replace(/\], \[/g, "],<br>[")}</td>`).join("")}</tr>`).join("")}</tbody></table></div>` : "";
  const pair = c ? `<dl class="x-pair"><dt>на целом</dt><dd>${esc(c.whole)}</dd>${c.got == null ? "" : `<dt>${v.kind === "whole" ? "одной порцией" : "по кускам"}</dt><dd>${esc(c.got)}</dd>`}
      ${c.how?.includes("(") ? `<dt>порядок</dt><dd>${esc(c.how)}</dd>` : ""}</dl>` : "";
  const same = ["whole", "split", "merge", "empty"].includes(v.kind) && !c?.parts;  // «на целом … по кускам …» уже есть в таблице
  return `<b>${esc(v.title)}</b>${v.text && !same ? `<p>${esc(v.text)}</p>` : ""}
    ${v.source ? `<pre>${v.line ? `<span class="faint">${v.line}</span>  ` : ""}${esc(v.source)}</pre>` : ""}${c?.parts ? "" : pair + parts}
    ${c?.how?.includes("(s") ? '<p class="faint small">s1 — состояние после одной порции 1, s2 — после порции 2.</p>' : ""}`;
}

async function viewTransfer(id) {
  const x = await api(`/api/transfers/${id}`);
  if (x.status !== "active") return transferReport(x);
  const base = `/api/transfers/${id}`, loadedAt = Date.now(), start = x.total_ms, totalMs = () => Math.round(start + Date.now() - loadedAt);
  let said = x.last, busy = false, ended = false;

  const pointsHtml = () => `<ol class="x-points">${x.points.map((p, i) => {
    const st = said?.kind === p.id ? "bad" : said?.passed?.includes(p.id) ? "ok" : "";
    return `<li><span class="dn ${st}">${st === "ok" ? ICON.check : st === "bad" ? ICON.x : i + 1}</span><div><b>${esc(p.title)}</b><span class="sr">${st === "ok" ? " (выполнен)" : st === "bad" ? " (нарушен)" : ""}</span>
      <div class="muted small">${esc(p.text)}${p.id === "memory" ? ` Здесь — не больше ${x.limit} ${plural(x.limit, "числа", "чисел", "чисел")}.` : ""}</div></div></li>`; }).join("")}</ol>`;
  const paint = el => {
    if (!el) return;
    const open = Object.fromEntries($$("details[data-k]", el).map(d => [d.dataset.k, d.open ? "open" : ""]));
    el.innerHTML = `<div role="status">${busy ? '<div class="x-verdict wait"><span class="spinner">проверяю закон</span></div>' : said ? `<div class="x-verdict ${said.ok ? "ok" : ""}">${transferVerdict(said)}</div>` : ""}</div>
      <div class="label">Условие</div><div class="md x-cond" id="x-cond">${md(x.condition)}</div>
      <button id="x-check" class="primary" ${busy ? "disabled" : ""}>Проверить закон</button>
      <div class="label mt">Что должно выполняться</div>${pointsHtml()}
      <details class="d-readme" data-k="rules" ${open.rules || ""}><summary>Правила состояния</summary><div class="small muted">
        <p>Состояние — всё, что ты помнишь о прошлых порциях. Можно числа, bool, None, списки, кортежи, словари, массивы numpy и torch. Нельзя строки (ключи словаря можно, если они написаны в коде как есть) и целые длиннее 64 бит.</p>
        <p>Доступны модули для счёта: math, collections, itertools, functools, heapq, numpy, torch. Закрыты sys, os и всё, что читает файлы.</p>
        <p>Считаются все числа внутри, ключи-числа тоже. Лимит — ${x.limit}.</p>
        <p>Между вызовами машина перезапускается: состояние копируется, а <span class="mono">${esc(x.code_file)}</span> исполняется заново. Глобальные переменные и файлы не переживут порцию.</p>
        <p>Порядок слияния не важен, поэтому порции можно считать на разных машинах.</p></div></details>
      <section class="dhints"><div class="label">Подсказки</div>
        ${x.hints.map((h, i) => `<div class="dhint"><b>Подсказка ${i + 1}</b><div>${esc(h)}</div></div>`).join("")}
        ${x.hints.length < x.hints_total ? `<button class="small ghost" id="x-hint">Открыть подсказку ${x.hints.length + 1} из ${x.hints_total}</button>` : '<p class="faint small">Подсказок больше нет.</p>'}</section>
      ${x.description ? `<details class="d-readme" data-k="readme" ${open.readme || ""}><summary>Описание исходной задачи</summary><div class="md">${md(x.description)}</div></details>` : ""}
      <button class="small link" id="x-give">Закончить и открыть разбор</button>`;
    $("#x-check", el).onclick = check;
    $("#x-give", el).onclick = giveUp;
    const h = $("#x-hint", el);
    if (h) h.onclick = async () => { h.disabled = true; try { x.hints = (await api(`${base}/hint`, { method: "POST" })).hints; } catch (e) { toast(e.message, true); } repaint(); };
  };
  const repaint = (top = false) => { const el = $("#left-body"); if (el && !ended && $("#x-cond", el)) { paint(el); if (top) el.scrollTop = 0; } };
  const saveTime = () => ended ? null : api(`${base}/time`, { method: "PUT", json: { total_ms: totalMs() }, keepalive: true }).catch(() => {});

  async function check() {
    if (busy || ended) return;
    busy = true; ide.showLeft("cond"); repaint(true);
    try {
      await ide.saveAll();
      await saveTime();
      let r = await api(`${base}/check`, { method: "POST" });
      if (r.job) r = (await followJob(r.job, null, () => ide.alive)).result;
      if (!ide.alive) return;
      said = r?.verdict || { ok: false, title: "Проверка потерялась", text: "Сервер перезапускался. Проверь ещё раз." };
      if (said.ok) return finish();
    } catch (e) { said = { ok: false, title: "Проверить не удалось", text: e.message }; }
    finally { busy = false; }
    repaint(true);
  }
  async function giveUp() {
    if (busy) return toast("дождись конца проверки", true);
    if (!confirm("Закончить и открыть разбор? Вернуться к этому решению уже нельзя, но можно начать заново.")) return;
    try { await ide.saveAll(); await saveTime(); await api(`${base}/giveup`, { method: "POST" }); finish(); }
    catch (e) { toast(e.message, true); }
  }
  function finish() { ended = true; ide.dispose(); current = null; viewTransfer(id); }

  current = await openIDE(view, {
    title: `${x.task} · по кускам`, heading: x.title, base, back: `#/task/${x.task_id}`, badges: `<span class="badge plan">по кускам</span><span class="muted small">${esc(x.name)}</span>`,
    python: x.python, main: x.code_file, pyFiles: x.files, preload: x.files, noTests: true, open: [x.code_file],
    leftTab: "cond", leftTabs: [{ id: "cond", label: "Условие", render: paint }],
    run: path => api(`${base}/run`, { method: "POST", json: { path } }).then(r => r.job),
    exec: c => api(`${base}/exec`, { method: "POST", json: { code: c } }).then(r => r.job),
    stop: () => api(`${base}/stop`, { method: "POST" }),
    onShortcut: check,
    buttons: (el, ide, sub, menu) => {
      el.innerHTML = `<span class="timer" id="timer" title="время решения">${ICON.clock}${fmtMs(totalMs())}</span>`;
      menu.innerHTML = '<button class="menu-item" id="x-reset">↺ Вернуть заготовку</button>';
      $("#x-reset", menu).onclick = async () => {
        if (!confirm(`Вернуть ${x.code_file} к заготовке? Твой код в нём пропадёт.`)) return;
        try { ide.models[x.code_file].setValue((await api(`${base}/reset`, { method: "POST" })).content); await ide.save(x.code_file); } catch (e) { toast(e.message, true); }
      };
    },
  });
  const ide = current;
  const tick = setInterval(() => { const t = $("#timer"); if (t) t.innerHTML = ICON.clock + fmtMs(totalMs()); }, 1000);
  const auto = setInterval(saveTime, 15000);
  const onHide = () => { ide.flush(); saveTime(); };
  window.addEventListener("pagehide", onHide);
  const dispose = ide.dispose;
  ide.dispose = () => { clearInterval(tick); clearInterval(auto); window.removeEventListener("pagehide", onHide); saveTime(); dispose();
    ide.models = {}; };  // отложенное автосохранение не должно тронуть закрытую модель
}

// ---------------- разбор ----------------
function transferReport(x) {
  const d = x.debrief, ok = x.status === "solved", nums = n => `${n} ${plural(n, "число", "числа", "чисел")}`;
  const fact = (title, big, small) => `<div class="card"><div class="muted">${title}</div><div class="big-n">${big}</div><div class="faint small">${small}</div></div>`;
  const code = (title, id, text) => `<div class="card"><div class="label">${title}</div><pre class="d-code" tabindex="0"><code id="${id}">${esc(text.trimEnd())}</code></pre></div>`;
  view.innerHTML = `<div class="report-page x-report">
    <div class="row page-head"><div><div class="muted">По кускам · ${esc(x.name)} · ${fmtDate(x.finished_at)} · ${fmtMs(x.total_ms)}</div>
      <div class="row"><h1 style="margin:0">${esc(x.title)}</h1><span class="badge dot ${ok ? "ok" : "warn"}">${ok ? "решено" : "открыт разбор"}</span></div></div>
      <span class="grow"></span><a class="btn link" href="#/task/${x.task_id}">К задаче</a><button id="x-again">${ok ? "Пройти ещё раз" : "Начать заново"}</button></div>
    <div class="d-facts">
      ${fact("Твоё состояние помнит", d.size ? nums(d.size) : "—", `лимит ${x.limit}${d.sample_size ? `, в примере ${d.sample_size}` : ""}`)}
      ${fact("Проверки", x.checks, x.checks ? (ok ? "последняя прошла все пункты" : "закон ещё не выполнен") : "закон не проверялся")}
      ${fact("Подсказки", x.hints.length ? `${x.hints.length} из ${x.hints_total}` : "не открывались", "")}</div>
    ${!ok && x.last ? `<div class="x-verdict">${transferVerdict(x.last)}</div>` : ""}
    <div class="card"><div class="label">Что достаточно помнить</div><p>${esc(d.why)}</p>
      <div class="label mt">Почему нельзя посчитать на каждой порции и усреднить</div><p>${esc(d.trap)}</p></div>
    <div class="x-codes">${code("Твой код", "x-mine", d.mine)}${code("Пример решения", "x-sample", d.sample)}</div>
    <details class="card"><summary class="muted">Условие</summary><div class="md x-cond">${md(x.condition)}</div></details>
    <p class="faint small">Пример — один из возможных. На расписание повторений это не влияет: перенос в новую постановку и письмо по памяти — разные навыки.</p></div>`;
  loadMonaco().then(() => [["x-mine", d.mine], ["x-sample", d.sample]].forEach(([i, text]) =>
    monaco.editor.colorize(text.trimEnd(), "python", {}).then(h => { const c = $(`#${i}`); if (c) c.innerHTML = h; }))).catch(() => {});
  $("#x-again").onclick = () => startTransfer(x.task_id);
}
