// Zone BM Checklist Mini App. Every piece of sheet data is inserted with textContent, never as HTML.
(() => {
  "use strict";
  const tg = window.Telegram && window.Telegram.WebApp;
  const $ = (id) => document.getElementById(id);

  const state = { data: null, open: new Set(), shownInfo: new Set(), autoOpened: false, busy: false,
                  query: "", hideDone: false, choosingTeam: false };

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }

  let toastTimer;
  function toast(msg) {
    const t = $("toast");
    t.textContent = msg;
    t.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => t.classList.remove("show"), 2200);
  }
  function alertBox(msg) { if (tg && tg.showAlert) tg.showAlert(msg); else window.alert(msg); }
  function confirmBox(msg, go) {
    if (tg && tg.showConfirm) tg.showConfirm(msg, (ok) => { if (ok) go(); });
    else if (window.confirm(msg)) go();
  }
  function haptic(kind) { try { tg && tg.HapticFeedback && tg.HapticFeedback.notificationOccurred(kind); } catch (_) {} }

  async function api(path, body) {
    const res = await fetch(path, {
      method: body ? "POST" : "GET",
      headers: Object.assign({ Authorization: "tma " + tg.initData }, body ? { "Content-Type": "application/json" } : {}),
      body: body ? JSON.stringify(body) : undefined,
      cache: "no-store",
    });
    let data = {};
    try { data = await res.json(); } catch (_) {}
    if (!res.ok) {
      const err = new Error(data.error || "Something went wrong. Please try again.");
      err.status = res.status;
      throw err;
    }
    return data;
  }

  function blocker(title, text) {
    document.body.replaceChildren();
    const b = el("div", "blocker");
    b.append(el("h2", null, title), el("p", null, text));
    document.body.append(b);
  }

  // ---------- rendering ----------
  function allTasks(d) { return (d.groups || []).flatMap((g) => g.tasks); }

  function renderHeader() {
    const d = state.data;
    document.body.classList.toggle("festive", !!d.festive);
    $("title").textContent = d.festive ? "🎄 Zone BM Checklist" : "📋 Zone BM Checklist";
    $("season").hidden = !d.season;
    $("season").textContent = d.season || "";
    const mode = d.mode === "weekend" ? " · 🧹 Weekend Reset" : d.mode === "weekday" ? " · 🗓️ Weekday" : "";
    $("date").textContent = d.date + mode;
    $("who").hidden = !d.team;
    $("who").textContent = d.team ? `${d.name} · ${d.team} ✎` : "";

    const tasks = allTasks(d);
    const done = tasks.filter((t) => t.done_by).length;
    $("overall").hidden = !d.team || !d.mode;
    $("overallFill").style.width = tasks.length ? `${(done / tasks.length) * 100}%` : "0";
    $("overallText").textContent = tasks.length ? `${done}/${tasks.length} done` : "No tasks";

    const snow = document.querySelector(".snow");
    if (d.festive && !snow.childElementCount) {
      for (let i = 0; i < 14; i++) {
        const f = el("i", null, i % 3 ? "❄" : "✦");
        f.style.left = `${(i * 7.3 + 3) % 100}%`;
        f.style.fontSize = `${10 + (i % 4) * 3}px`;
        f.style.animationDuration = `${7 + (i % 5) * 1.7}s`;
        f.style.animationDelay = `${-(i * 1.3)}s`;
        snow.append(f);
      }
    }
  }

  function showView(name) {
    for (const v of ["mode", "team", "checklist"]) $("view-" + v).hidden = v !== name;
    syncBackButton();
  }

  function renderTeams() {
    const list = $("teamList");
    list.replaceChildren();
    for (const team of state.data.teams) {
      const b = el("button", null, team);
      b.type = "button";
      if (team === state.data.team) { b.setAttribute("aria-current", "true"); b.append(el("span", "sub", "Your team now")); }
      b.addEventListener("click", () => pickTeam(team));
      list.append(b);
    }
  }

  function matches(group, t) {
    const q = state.query;
    if (!q) return true;
    return [group, t.task, t.instructions, t.equipment].some((s) => (s || "").toLowerCase().includes(q));
  }

  function renderChecklist() {
    const d = state.data;
    $("modeNote").hidden = d.mode !== "weekend";
    $("modeNote").textContent = "🧹 Weekend Reset: showing the Weekend tab's tasks only";
    $("areas").textContent = "📍 " + (d.areas || []).join(", ");
    $("notice").hidden = !d.notice;
    $("notice").textContent = d.notice ? "⚠️ " + d.notice : "";

    const main = $("groups");
    main.replaceChildren();
    let shown = 0;

    // Open the first unfinished group once. After that the volunteer decides.
    if (!state.autoOpened) {
      state.autoOpened = true;
      const first = d.groups.find((g) => g.tasks.some((t) => !t.done_by));
      if (first) state.open.add(first.name);
    }

    for (const g of d.groups) {
      const doneCount = g.tasks.filter((t) => t.done_by).length;
      const complete = doneCount === g.tasks.length;
      const visible = g.tasks.filter((t) => matches(g.name, t) && !(state.hideDone && t.done_by));
      if (!visible.length) continue;
      shown++;

      const isOpen = state.open.has(g.name) || !!state.query;
      const card = el("section", "card" + (isOpen ? " open" : "") + (complete ? " complete" : ""));
      const head = el("button", "card-head");
      head.type = "button";
      head.setAttribute("aria-expanded", String(isOpen));
      const count = el("span", "count", complete ? (d.festive ? "🌟 Done" : "✅ Done") : `${doneCount}/${g.tasks.length}`);
      count.append(el("span", "chev", "›"));
      const bar = el("div", "bar");
      const fill = el("span");
      fill.style.width = `${(doneCount / g.tasks.length) * 100}%`;
      bar.append(fill);
      head.append(el("span", "name", g.name), count, bar);
      head.addEventListener("click", () => {
        if (state.open.has(g.name)) state.open.delete(g.name); else state.open.add(g.name);
        renderChecklist();
      });

      const list = el("ul", "tasks");
      for (const t of visible) list.append(renderTask(t));

      const left = g.tasks.length - doneCount;
      const all = el("button", "tick-all", `✅ Tick all remaining (${left})`);
      all.type = "button";
      all.addEventListener("click", () => tickAll(g.name, left));

      card.append(head, list, all);
      main.append(card);
    }

    const empty = $("empty");
    if (!d.groups.length) { empty.hidden = false; empty.textContent = "No tasks found for your team today. Ask an admin to check the sheet's Area column."; }
    else if (!shown) { empty.hidden = false; empty.textContent = state.query ? "No tasks match your search." : "Everything here is done. Thank you! 🎉"; }
    else empty.hidden = true;
    main.setAttribute("aria-busy", "false");
  }

  function section(title, text) {
    const s = el("div");
    s.append(el("h3", null, title), el("p", null, text));
    return s;
  }

  function renderTask(t) {
    const li = el("li", "task" + (t.done_by ? " done" : ""));
    const check = el("button", "check", t.done_by ? "✓" : "");
    check.type = "button";
    check.setAttribute("aria-pressed", String(!!t.done_by));
    check.setAttribute("aria-label", t.done_by ? `${t.task}: done. Tap to undo` : `Tick ${t.task}`);
    check.addEventListener("click", () => tick(t, check));

    const main = el("div", "task-main");
    main.append(el("span", "name-line", t.task));
    if (t.done_by) main.append(el("span", "by", `Done by ${t.done_by}`));

    const hasDetail = t.instructions || t.equipment || t.photo;
    const info = el("button", "info", t.photo ? "📷" : "ℹ️");
    info.type = "button";
    info.setAttribute("aria-label", `How to do ${t.task}`);
    const isShown = state.shownInfo.has(t.id);
    info.setAttribute("aria-expanded", String(isShown));

    const detail = el("div", "detail");
    detail.hidden = !isShown;
    if (!hasDetail) detail.append(el("p", null, "No instructions provided."));
    if (t.instructions) detail.append(section("📖 Instructions", t.instructions));
    if (t.equipment) detail.append(section("🔧 Equipment needed", t.equipment));
    if (t.photo) {
      const b = el("button", "photo");
      b.type = "button";
      b.setAttribute("aria-label", `View photo guide for ${t.task}`);
      const img = el("img");
      img.alt = "";
      img.loading = "lazy";
      img.referrerPolicy = "no-referrer";
      img.addEventListener("error", () => b.replaceWith(el("p", "hint", "Photo couldn't be loaded.")));
      b.addEventListener("click", () => openLightbox(t.photo));
      if (isShown) img.src = t.photo;
      b.append(img);
      detail.append(b);
    }
    info.addEventListener("click", () => {
      detail.hidden = !detail.hidden;
      if (detail.hidden) state.shownInfo.delete(t.id); else state.shownInfo.add(t.id);
      const img = detail.querySelector("img");
      if (!detail.hidden && img && !img.src) img.src = t.photo;   // only load photos that are opened
      info.setAttribute("aria-expanded", String(!detail.hidden));
    });

    li.append(check, main, info, detail);
    return li;
  }

  function render() {
    const d = state.data;
    renderHeader();
    if (!d.mode) return showView("mode");
    if (!d.team || state.choosingTeam) { renderTeams(); return showView("team"); }
    renderChecklist();
    showView("checklist");
  }

  // ---------- actions ----------
  function groupComplete(data, name) {
    const g = (data.groups || []).find((x) => x.name === name);
    return g && g.tasks.every((t) => t.done_by);
  }
  function groupOf(data, id) {
    const g = (data.groups || []).find((x) => x.tasks.some((t) => t.id === id));
    return g ? g.name : null;
  }

  async function run(fn) {
    if (state.busy) return;
    state.busy = true;
    try { await fn(); }
    catch (e) {
      haptic("error");
      if (e.status === 401) blocker("🔒 Can't open the checklist", e.message);
      else { alertBox(e.message); if (e.status === 409 || e.status === 403) load(); else render(); }
    }
    finally { state.busy = false; }
  }

  function tick(t, btn) {
    const done = !t.done_by;
    const go = () => run(async () => {
      btn.disabled = true;
      btn.textContent = "…";
      const group = groupOf(state.data, t.id);
      const wasComplete = groupComplete(state.data, group);
      state.data = await api("/api/tick", { id: t.id, done });
      render();
      if (done && !wasComplete && groupComplete(state.data, group)) celebrate(group);
      else { haptic("success"); toast(done ? `✅ ${t.task}` : `↩️ ${t.task} marked not done`); }
    });
    if (done) go();
    else confirmBox(`Mark "${t.task}" as not done?`, go);
  }

  function tickAll(group, left) {
    if (!left) return;
    confirmBox(`Tick all ${left} remaining task${left === 1 ? "" : "s"} in ${group}?`, () => run(async () => {
      state.data = await api("/api/tickall", { group });
      render();
      celebrate(group);
    }));
  }

  function celebrate(group) {
    haptic("success");
    toast(state.data.festive ? `🌟 ${group} is done. Merry Christmas & thank you!` : `🎉 ${group} is done. Thank you!`);
  }

  function pickMode(weekend) {
    run(async () => {
      state.data = await api("/api/mode", { weekend });
      render();
    });
  }

  function pickTeam(team) {
    run(async () => {
      state.data = await api("/api/team", { team });
      state.choosingTeam = false;
      state.open.clear(); state.shownInfo.clear(); state.autoOpened = false;
      render();
      haptic("success");
      toast(`👥 You're in ${team}`);
    });
  }

  async function load() {
    $("groups").setAttribute("aria-busy", "true");
    try {
      state.data = await api("/api/state");
      render();
    } catch (e) {
      if (e.status === 401 || e.status === 403) blocker("🔒 Can't open the checklist", e.message);
      else alertBox(e.message);
    }
  }

  // ---------- lightbox + back button ----------
  function openLightbox(url) {
    $("lightboxImg").src = url;
    $("lightbox").hidden = false;
    document.body.classList.add("locked");
    syncBackButton();
  }
  function closeLightbox() {
    $("lightbox").hidden = true;
    $("lightboxImg").removeAttribute("src");
    document.body.classList.remove("locked");
    syncBackButton();
  }
  function syncBackButton() {
    if (!tg || !tg.BackButton) return;
    const needed = !$("lightbox").hidden || (state.choosingTeam && state.data && state.data.team);
    if (needed) tg.BackButton.show(); else tg.BackButton.hide();
  }
  function goBack() {
    if (!$("lightbox").hidden) closeLightbox();
    else if (state.choosingTeam) { state.choosingTeam = false; render(); }
  }

  // ---------- start ----------
  if (!tg || !tg.initData) {
    blocker("📋 Zone BM Checklist", "Please open this from the Zone BM bot in Telegram.");
    return;
  }
  tg.ready();
  tg.expand();

  for (const b of document.querySelectorAll("#view-mode .choice")) {
    b.addEventListener("click", () => pickMode(b.dataset.weekend === "true"));
  }
  $("who").addEventListener("click", () => { state.choosingTeam = true; render(); });
  $("search").addEventListener("input", (e) => { state.query = e.target.value.trim().toLowerCase(); if (state.data && state.data.groups) renderChecklist(); });
  $("hideDone").addEventListener("change", (e) => { state.hideDone = e.target.checked; if (state.data && state.data.groups) renderChecklist(); });
  $("lightbox").addEventListener("click", closeLightbox);
  if (tg.BackButton) tg.BackButton.onClick(goBack);
  // Pick up ticks made by teammates while the app was in the background
  document.addEventListener("visibilitychange", () => { if (!document.hidden && !state.busy && state.data) load(); });

  load();
})();
