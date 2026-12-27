// Twiggy Genie web client: vanilla JS, no build step.
// Streams /api/chat (SSE over fetch), renders a step-by-step tool trace, a live cart, the order
// preview, and live order tracking (SSE). Voice in/out via the Web Speech API (bonus).
(() => {
  const CITIES = ["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"];
  const DIETS = [["veg", "Vegetarian"], ["eggetarian", "Eggetarian"], ["jain", "Jain"], ["nonveg", "Non-veg"]];
  const ALLERGENS = ["peanut", "tree_nut", "dairy", "gluten", "soy", "egg", "shellfish"];
  const STEPS = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"];

  const $ = (s, el = document) => el.querySelector(s);
  const $$ = (s, el = document) => [...el.querySelectorAll(s)];
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const md = (s) => esc(s).replace(/\*\*(.+?)\*\*/g, "<b>$1</b>").replace(/`([^`]+)`/g, "<code>$1</code>");

  const state = {
    token: localStorage.getItem("twiggy_token"),
    conversationId: null,
    busy: false,
    trackingOrder: null,
    stats: { turns: 0, tools: 0, cost: 0, latency: 0 },
  };

  // ------------------------------------------------------------ api ----
  async function api(path, opts = {}) {
    const headers = { "Content-Type": "application/json", ...(opts.headers || {}) };
    if (state.token) headers.Authorization = `Bearer ${state.token}`;
    const res = await fetch(path, { ...opts, headers });
    if (!res.ok) {
      let msg = res.statusText;
      try { const j = await res.json(); msg = j.error?.message || j.detail || msg; } catch {}
      if (res.status === 401) logout();
      throw new Error(msg);
    }
    return res.json();
  }

  async function* sse(path, body, method = "POST") {
    const res = await fetch(path, {
      method,
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${state.token}` },
      body: body ? JSON.stringify(body) : undefined,
    });
    if (!res.ok || !res.body) throw new Error(`HTTP ${res.status}`);
    const reader = res.body.getReader();
    const dec = new TextDecoder();
    let buf = "";
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let i;
      while ((i = buf.indexOf("\n\n")) >= 0) {
        const chunk = buf.slice(0, i); buf = buf.slice(i + 2);
        const line = chunk.split("\n").find((l) => l.startsWith("data: "));
        if (line) { try { yield JSON.parse(line.slice(6)); } catch {} }
      }
    }
  }

  // ------------------------------------------------------------ auth ----
  function fillForms() {
    $$("select[name=city]").forEach((s) => (s.innerHTML = CITIES.map((c) => `<option>${c}</option>`).join("")));
    $$("select[name=diet]").forEach((s) => (s.innerHTML = DIETS.map(([v, l]) => `<option value="${v}">${l}</option>`).join("")));
    $$("fieldset.allergens").forEach((f) => f.insertAdjacentHTML("beforeend",
      ALLERGENS.map((a) => `<label><input type="checkbox" name="allergens" value="${a}" /> ${a.replace("_", " ")}</label>`).join("")));
    $$(".tab").forEach((t) => t.addEventListener("click", () => {
      $$(".tab").forEach((x) => x.classList.toggle("active", x === t));
      $$(".tab-panel").forEach((p) => (p.hidden = p.dataset.panel !== t.dataset.tab));
    }));
  }
  const formData = (f) => {
    const fd = new FormData(f);
    const o = Object.fromEntries([...fd.entries()].filter(([k]) => k !== "allergens"));
    o.allergens = fd.getAll("allergens");
    return o;
  };
  async function onAuth(promise) {
    $("#authError").textContent = "";
    try {
      const { token } = await promise;
      state.token = token; localStorage.setItem("twiggy_token", token);
      await boot();
    } catch (e) { $("#authError").textContent = e.message; }
  }
  $("#demoForm").addEventListener("submit", (e) => {
    e.preventDefault();
    const d = formData(e.target);
    onAuth(api("/api/eval/token", { method: "POST", body: JSON.stringify({ ...d, budget: d.budget ? Number(d.budget) : null }) }));
  });
  $("#loginForm").addEventListener("submit", (e) => { e.preventDefault(); onAuth(api("/api/auth/login", { method: "POST", body: JSON.stringify(formData(e.target)) })); });
  $("#signupForm").addEventListener("submit", (e) => {
    e.preventDefault();
    const d = formData(e.target);
    d.default_budget = d.default_budget ? Number(d.default_budget) : null;
    onAuth(api("/api/auth/signup", { method: "POST", body: JSON.stringify(d) }));
  });
  function logout() {
    localStorage.removeItem("twiggy_token"); state.token = null;
    $("#appView").hidden = true; $("#authView").hidden = false;
    ["#profileChip", "#logoutBtn", "#newChatBtn"].forEach((s) => ($(s).hidden = true));
  }
  $("#logoutBtn").addEventListener("click", logout);
  $("#newChatBtn").addEventListener("click", () => {
    state.conversationId = null; $("#messages").innerHTML = ""; $("#previewCard").hidden = true;
    greet();
  });

  // ------------------------------------------------------------ chat ----
  function addMsg(role, text = "") {
    const el = document.createElement("div");
    el.className = `msg ${role}`;
    el.innerHTML = `<div class="text">${md(text)}</div>`;
    $("#messages").appendChild(el);
    scroll();
    return el;
  }
  function addTrace() {
    const d = document.createElement("details");
    d.className = "trace"; d.open = true;
    d.innerHTML = `<summary>Genie's steps</summary><div class="steps"></div>`;
    $("#messages").appendChild(d);
    return d;
  }
  const scroll = () => { const m = $("#messages"); m.scrollTop = m.scrollHeight; };
  const greet = () => addMsg("bot", "Hi! I'm Genie. Tell me what you feel like eating. I'll check your diet and allergies, show you a preview, and only order when you say yes.");

  async function send(text) {
    if (state.busy || !text.trim()) return;
    state.busy = true; $("#sendBtn").disabled = true; $("#suggestions").hidden = true;
    addMsg("user", text);
    let trace = null; const calls = {};
    const bot = addMsg("bot", "");
    const textEl = $(".text", bot);
    let full = "";
    try {
      for await (const ev of sse("/api/chat", { message: text, conversation_id: state.conversationId })) {
        switch (ev.type) {
          case "start": state.conversationId = ev.conversation_id; break;
          case "delta": full += ev.text; textEl.innerHTML = md(full); scroll(); break;
          case "policy":
            trace = trace || addTrace();
            $(".steps", trace).insertAdjacentHTML("beforeend",
              `<div class="step"><span>⚖️</span><div><span class="name">policy</span><span class="badge policy">${esc(ev.decision)}</span><div class="args">${esc(ev.reason)}</div></div></div>`);
            $("#messages").appendChild(bot); break;
          case "tool_call": {
            trace = trace || addTrace();
            const row = document.createElement("div");
            row.className = "step";
            row.innerHTML = `<span>🔧</span><div><span class="name">${esc(ev.name)}</span><span class="badge pending">running</span><div class="args">${esc(JSON.stringify(ev.args))}</div><div class="res muted"></div></div>`;
            $(".steps", trace).appendChild(row); calls[ev.id] = row;
            $("#messages").appendChild(bot); scroll(); break;
          }
          case "tool_result": {
            const row = calls[ev.id];
            if (row) {
              const b = $(".badge", row); b.className = `badge ${ev.status}`; b.textContent = ev.status;
              $(".res", row).textContent = ev.summary || "";
            }
            break;
          }
          case "cart": renderCart(ev.cart); break;
          case "preview": renderPreview(ev.preview); break;
          case "order": $("#previewCard").hidden = true; track(ev.order); break;
          case "error": bot.classList.add("error"); full += `\n⚠️ ${ev.message}`; textEl.innerHTML = md(full); break;
          case "done":
            state.stats.turns++; state.stats.tools += ev.tool_calls || 0; state.stats.cost += ev.cost_usd || 0;
            state.stats.latency = ev.latency_ms;
            renderStats();
            if (trace) trace.open = false;
            if (!full.trim()) { textEl.innerHTML = md(ev.text || "(no reply)"); }
            speak(full || ev.text);
            break;
        }
      }
    } catch (e) {
      bot.classList.add("error"); textEl.textContent = `Connection problem: ${e.message}`;
    } finally {
      state.busy = false; $("#sendBtn").disabled = false; $("#input").focus();
    }
  }
  $("#composer").addEventListener("submit", (e) => { e.preventDefault(); const v = $("#input").value; $("#input").value = ""; send(v); });
  $$("#suggestions button").forEach((b) => b.addEventListener("click", () => send(b.textContent)));
  $("#confirmBtn").addEventListener("click", () => send("Yes, place the order"));
  $("#declineBtn").addEventListener("click", () => send("Not yet, I want to change something"));

  // ------------------------------------------------------------ side panels ----
  function renderCart(c) {
    const body = $("#cartBody");
    if (!c || !c.items?.length) { body.innerHTML = `<span class="muted">Empty</span>`; return; }
    body.innerHTML = `
      <div class="muted small">${esc(c.restaurant_name)} · ETA ${c.eta_minutes} min</div>
      ${c.items.map((i) => `<div class="line"><span>${i.quantity} × ${esc(i.name)}</span><span>₹${i.line_total}</span></div>`).join("")}
      <div class="line total"><span>Total</span><span>₹${c.total}</span></div>
      ${(c.warnings || []).map((w) => `<div class="warn">⚠️ ${esc(w)}</div>`).join("")}`;
  }
  let previewTimer = null;
  function renderPreview(p) {
    $("#previewCard").hidden = false;
    const expires = new Date(p.expires_at).getTime();
    const draw = () => {
      const left = Math.max(0, Math.round((expires - Date.now()) / 1000));
      $("#previewBody").innerHTML = `
        <div class="muted small">${esc(p.restaurant_name)} · deliver to ${esc(p.delivery_address)}</div>
        ${p.items.map((i) => `<div class="line"><span>${i.quantity} × ${esc(i.name)}</span><span>₹${i.line_total}</span></div>`).join("")}
        <div class="line total"><span>Total</span><span>₹${p.total}</span></div>
        <div class="muted small">ETA ${p.eta_minutes} min · confirmation <code>${esc(p.confirmation_id.slice(0, 12))}…</code> · expires in ${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}</div>
        ${p.requires_high_value_confirmation ? `<div class="hv">Above ₹${p.high_value_threshold}: you'll be asked to confirm the amount a second time.</div>` : ""}
        ${p.over_default_budget ? `<div class="warn">Above your default budget of ₹${p.default_budget}.</div>` : ""}`;
      if (left === 0) clearInterval(previewTimer);
    };
    clearInterval(previewTimer); draw(); previewTimer = setInterval(draw, 1000);
  }
  function renderOrder(o) {
    $("#orderCard").hidden = false;
    const reached = new Set(o.timeline.filter((t) => t.reached).map((t) => t.status));
    $("#orderBody").innerHTML = `
      <div class="line"><b>${esc(o.order_id)}</b><span>${esc(o.status.replaceAll("_", " "))}</span></div>
      <div class="muted small">${esc(o.restaurant_name)} · ₹${o.total} · ${o.status === "DELIVERED" || o.status === "CANCELLED" ? "" : `${o.minutes_remaining} min left`}</div>
      <div class="progress">${STEPS.map((s) => `<div class="st ${reached.has(s) ? "done" : ""}"><span class="dot"></span>${s.replaceAll("_", " ")}</div>`).join("")}
      ${o.status === "CANCELLED" ? `<div class="st cancelled done"><span class="dot"></span>CANCELLED</div>` : ""}</div>`;
  }
  async function track(order) {
    renderOrder(order);
    if (state.trackingOrder === order.order_id) return;
    state.trackingOrder = order.order_id;
    let last = order.status;
    try {
      for await (const o of sse(`/api/orders/${order.order_id}/stream`, null, "GET")) {
        if (state.trackingOrder !== order.order_id) break;
        renderOrder(o);
        if (o.status !== last) {
          addMsg("bot", `📦 Order ${o.order_id} is now **${o.status.replaceAll("_", " ").toLowerCase()}**${o.minutes_remaining ? `, about ${o.minutes_remaining} min to go` : ""}.`);
          last = o.status;
        }
      }
    } catch {}
    if (state.trackingOrder === order.order_id) state.trackingOrder = null;
  }
  function renderStats() {
    const s = state.stats;
    $("#statsBody").innerHTML = `Turns: ${s.turns} · tool calls: ${s.tools}<br/>Last latency: ${(s.latency / 1000).toFixed(1)} s · est. cost: $${s.cost.toFixed(4)}`;
  }

  // ------------------------------------------------------------ voice (bonus) ----
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR) $("#micBtn").hidden = true;
  $("#micBtn").addEventListener("click", () => {
    const rec = new SR(); rec.lang = "en-IN"; rec.interimResults = false;
    $("#micBtn").classList.add("listening");
    rec.onresult = (e) => { const t = e.results[0][0].transcript; send(t); };
    rec.onend = () => $("#micBtn").classList.remove("listening");
    rec.start();
  });
  function speak(text) {
    if (!$("#ttsToggle").checked || !window.speechSynthesis || !text) return;
    const u = new SpeechSynthesisUtterance(text.replace(/[*`#]/g, "")); u.lang = "en-IN";
    speechSynthesis.cancel(); speechSynthesis.speak(u);
  }

  // ------------------------------------------------------------ boot ----
  async function boot() {
    if (!state.token) { logout(); return; }
    try {
      const me = await api("/api/me");
      $("#profileChip").textContent = `${me.city} · ${me.diet}${me.allergens.length ? " · no " + me.allergens.join(", ") : ""}${me.default_budget ? " · ₹" + me.default_budget : ""}`;
      ["#profileChip", "#logoutBtn", "#newChatBtn"].forEach((s) => ($(s).hidden = false));
      $("#authView").hidden = true; $("#appView").hidden = false;
      if (!$("#messages").children.length) greet();
      renderCart(await api("/api/cart"));
      const { orders } = await api("/api/orders?limit=1");
      if (orders[0] && orders[0].cancellable) track(orders[0]);
    } catch (e) { console.error(e); }
  }
  fillForms();
  boot();
})();
