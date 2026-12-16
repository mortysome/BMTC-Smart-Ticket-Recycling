(() => {
  "use strict";

  const screen = document.getElementById("screen");
  const samplesEl = document.getElementById("samples");
  const topnote = document.getElementById("topnote");
  const manual = document.getElementById("manual");
  const IDLE_MS = 60000;

  let config = { points_per_reward: 10, reward_value_rupees: 10, recent_hours: 24 };
  let samples = [];
  let sessionId = newSession();
  let visitCount = 0; // tickets accepted this visit that are not saved to a number yet
  let mobile = "";
  let idleTimer = null;
  let busy = false;
  let state = { name: "idle" };

  // ---- small helpers -----------------------------------------------------

  function newSession() {
    return window.crypto && crypto.randomUUID
      ? crypto.randomUUID()
      : String(Date.now()) + Math.random().toString(16).slice(2);
  }

  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

  // Builds DOM nodes with textContent only, so ticket text can never inject markup.
  function h(tag, props = {}, ...kids) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(props)) {
      if (key === "class") node.className = value;
      else if (key === "text") node.textContent = value;
      else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
      else if (value !== false && value != null) node.setAttribute(key, value === true ? "" : value);
    }
    for (const kid of kids.flat(Infinity)) {
      if (kid != null && kid !== false) node.append(kid);
    }
    return node;
  }

  async function api(path, body) {
    try {
      const options = body
        ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }
        : undefined;
      const res = await fetch(path, options);
      return await res.json();
    } catch (err) {
      return {};
    }
  }

  function fareText(t) {
    if (t.fare == null || t.fare === "") return t.payment_mode || "";
    const amount = Number(t.fare) === 0 ? "₹0" : `₹${Number(t.fare)}`;
    return t.payment_mode ? `${amount} (${t.payment_mode})` : amount;
  }

  function fmtTime(text) {
    const date = new Date(text);
    if (Number.isNaN(date.getTime())) return text || "";
    return date.toLocaleString("en-IN", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  }

  const fmtMobile = (digits) => digits.replace(/^(\d{5})(\d+)$/, "$1 $2");

  function segs(filled, total) {
    return h(
      "div",
      { class: "segs", role: "img", "aria-label": `${filled} of ${total} points` },
      Array.from({ length: total }, (_, i) => h("div", { class: "seg" + (i < filled ? " on" : "") })),
    );
  }

  // ---- view control ------------------------------------------------------

  function touch() {
    clearTimeout(idleTimer);
    if (state.name !== "idle") idleTimer = setTimeout(resetVisit, IDLE_MS);
  }

  function show(name, extra = {}) {
    state = { name, ...extra };
    render();
    touch();
  }

  function resetVisit() {
    sessionId = newSession();
    visitCount = 0;
    mobile = "";
    show("idle");
  }

  function render() {
    const views = {
      idle: renderIdle,
      scanning: renderScanning,
      result: renderResult,
      claim: renderClaim,
      claimed: renderClaimed,
      otp: renderOtp,
      voucher: renderVoucher,
    };
    screen.replaceChildren(...views[state.name]().filter(Boolean));
  }

  // ---- views -------------------------------------------------------------

  function visitBar() {
    if (visitCount === 0) return null;
    return h(
      "div",
      { class: "visitbar" },
      h("p", { class: "n", text: `${plural(visitCount, "ticket")} accepted this visit. Save your points before you leave.` }),
      h("button", { class: "btn primary", type: "button", onclick: startClaim }, "Save my points"),
    );
  }

  function renderIdle() {
    return [
      h("p", { class: "pill wait", text: "READY" }),
      h("h2", { class: "headline", text: "Drop your used ticket in the slot" }),
      h("div", { class: "target" }, h("div", { class: "scanline" }), h("p", { class: "muted", text: "Camera is ready (simulated)" })),
      visitBar(),
    ];
  }

  function renderScanning() {
    return [
      h("p", { class: "pill wait", text: "READING" }),
      h("h2", { class: "headline", text: "Reading your ticket…" }),
      h("div", { class: "target active" }, h("div", { class: "scanline" }), h("p", { class: "muted", text: "Hold on" })),
    ];
  }

  function ticketDetails(t) {
    const rows = [
      ["Ticket no.", t.ticket_no],
      ["Serial", t.serial],
      ["Route", t.route],
      ["From", t.from_stop],
      ["To", t.to_stop],
      ["Fare", fareText(t)],
      ["Bus", t.bus_no],
      ["Issued", fmtTime(t.issued_at)],
    ].filter(([, value]) => value);
    return h("dl", { class: "details" }, rows.map(([k, v]) => [h("dt", { text: k }), h("dd", { text: v })]));
  }

  const OUTCOMES = {
    accepted: { pill: "TICKET ACCEPTED", cls: "ok", title: "+1 ride point" },
    duplicate: { pill: "ALREADY USED", cls: "no", title: "No point added" },
    expired: { pill: "TICKET TOO OLD", cls: "no", title: "No point added" },
    invalid: { pill: "NOT READ", cls: "no", title: "Could not read the ticket" },
  };

  function renderResult() {
    const r = state.r;
    const outcome = OUTCOMES[r.result] || OUTCOMES.invalid;
    const accepted = r.result === "accepted";
    return [
      h("p", { class: `pill ${outcome.cls}`, text: outcome.pill }),
      h("h2", { class: "headline", text: outcome.title }),
      h("p", { class: "n", text: r.message || "" }),
      r.ticket && r.ticket.ticket_no ? ticketDetails(r.ticket) : null,
      h(
        "div",
        { class: "row" },
        visitCount > 0 ? h("button", { class: accepted ? "btn primary" : "btn", type: "button", onclick: startClaim }, "Save my points") : null,
        h("button", { class: "btn", type: "button", onclick: () => show("idle") }, accepted ? "Drop another ticket" : "Try another ticket"),
      ),
    ];
  }

  function keypad() {
    const keys = ["1", "2", "3", "4", "5", "6", "7", "8", "9", "del", "0", "ok"];
    const label = { del: "Del", ok: "OK" };
    const aria = { del: "Delete", ok: "Submit" };
    return h(
      "div",
      { class: "keypad" },
      keys.map((k) =>
        h(
          "button",
          {
            class: "key" + (k === "ok" ? " ok" : ""),
            type: "button",
            "aria-label": aria[k] || k,
            onclick: () => (k === "ok" ? submitEntry() : pressKey(k)),
          },
          label[k] || k,
        ),
      ),
    );
  }

  function renderClaim() {
    return [
      h("h2", { class: "headline", text: "Save your ride points" }),
      h("p", { class: "n", text: `Enter your mobile number. ${plural(visitCount, "ticket")} will be added. No app needed.` }),
      h("div", { class: "entry-line", text: fmtMobile(state.entry) || " " }),
      h("p", { class: "err", text: state.error || "" }),
      keypad(),
      h("div", { class: "row" }, h("button", { class: "btn", type: "button", onclick: () => show("idle") }, "Back")),
    ];
  }

  function renderClaimed() {
    const r = state.r;
    const filled = Math.min(r.balance, r.points_per_reward);
    return [
      h("p", { class: `pill ${r.points_added ? "ok" : "no"}`, text: r.points_added ? "POINTS SAVED" : "DAILY LIMIT" }),
      h("h2", { class: "headline", text: r.points_added ? `+${plural(r.points_added, "ride point")}` : "No new points" }),
      h("p", { class: "n", text: r.message }),
      segs(filled, r.points_per_reward),
      h("p", {
        class: "n",
        text: `${plural(r.balance, "point")} in total. ${r.points_per_reward} points = ₹${r.reward_value_rupees} off (illustrative rate).`,
      }),
      state.notice ? h("p", { class: "err", text: state.notice }) : null,
      h(
        "div",
        { class: "row" },
        r.reward_ready
          ? h("button", { class: "btn good", type: "button", onclick: requestOtp }, `Redeem ₹${r.reward_value_rupees} discount`)
          : null,
        h("button", { class: "btn", type: "button", onclick: resetVisit }, "Done"),
      ),
    ];
  }

  function renderOtp() {
    const boxes = [0, 1, 2, 3].map((i) => h("div", { class: "entry-box", text: state.entry[i] || "•" }));
    return [
      h("h2", { class: "headline", text: "Enter the 4-digit code" }),
      h("p", { class: "n", text: `We sent a text message to ${mobile.slice(0, 2)}XXXXX${mobile.slice(-3)}. It works on any phone.` }),
      state.demoOtp ? h("div", { class: "banner", text: `Demo mode: no real SMS is sent. Your code is ${state.demoOtp}.` }) : null,
      h("div", { class: "entry" }, boxes),
      h("p", { class: "err", text: state.error || "" }),
      keypad(),
      h("div", { class: "row" }, h("button", { class: "btn", type: "button", onclick: resetVisit }, "Cancel")),
    ];
  }

  function renderVoucher() {
    const v = state.r.voucher;
    return [
      h("p", { class: "pill ok", text: "DISCOUNT READY" }),
      h("h2", { class: "headline", text: `₹${v.value_rupees} off your next ride` }),
      h("div", { class: "voucher", text: v.code }),
      h("p", { class: "n", text: `${plural(state.r.balance, "point")} left. This is a demo code: redeeming it with BMTC is not connected.` }),
      h("div", { class: "row" }, h("button", { class: "btn primary", type: "button", onclick: resetVisit }, "Done")),
    ];
  }

  // ---- number entry --------------------------------------------------------

  function startClaim() {
    show("claim", { entry: mobile, error: "" });
  }

  function pressKey(key) {
    const max = state.name === "otp" ? 4 : 10;
    if (key === "del") state.entry = state.entry.slice(0, -1);
    else if (state.entry.length < max) state.entry += key;
    state.error = "";
    render();
    touch();
  }

  async function submitEntry() {
    if (busy) return;
    if (state.name === "claim") {
      busy = true;
      const r = await api("/api/claim", { session_id: sessionId, mobile: state.entry });
      busy = false;
      if (r.result === "claimed" || r.result === "cap_reached") {
        mobile = state.entry;
        visitCount = r.left_over || 0;
        show("claimed", { r });
      } else {
        state.error = r.message || "Something went wrong. Please try again.";
        render();
      }
    } else if (state.name === "otp") {
      busy = true;
      const r = await api("/api/redeem/confirm", { mobile, otp: state.entry });
      busy = false;
      if (r.result === "redeemed") {
        show("voucher", { r });
      } else {
        state.entry = "";
        state.error = r.message || "Something went wrong. Please try again.";
        render();
      }
    }
  }

  async function requestOtp() {
    if (busy) return;
    busy = true;
    const r = await api("/api/redeem/request", { mobile });
    busy = false;
    if (r.result === "otp_sent") {
      show("otp", { entry: "", error: "", demoOtp: r.demo_otp });
    } else {
      state.notice = r.message || "Could not send a code.";
      render();
    }
  }

  document.addEventListener("keydown", (event) => {
    if (state.name !== "claim" && state.name !== "otp") return;
    if (event.target.matches("input, textarea")) return;
    if (/^\d$/.test(event.key)) pressKey(event.key);
    else if (event.key === "Backspace") pressKey("del");
    else if (event.key === "Enter") submitEntry();
  });

  // ---- scanning -----------------------------------------------------------

  async function doScan(ticket) {
    if (busy) return;
    busy = true;
    show("scanning");
    const [reply] = await Promise.all([api("/api/scan", { ...ticket, session_id: sessionId }), sleep(900)]);
    busy = false;
    const r = reply.result ? reply : { result: "invalid", message: "Could not reach the bin server.", ticket: null };
    if (r.result === "accepted") visitCount += 1;
    show("result", { r });
  }

  // ---- demo camera panel ----------------------------------------------------

  function renderSamples() {
    samplesEl.replaceChildren(
      ...samples.map((s, i) =>
        h(
          "article",
          { class: "sample" },
          h("div", { class: "sample-top" }, h("strong", { text: s.label }), s.dropped ? h("span", { class: "badge", text: `Dropped ×${s.dropped}` }) : null),
          h("p", { class: "mono", text: `${s.ticket_no} · ${s.serial}` }),
          h("p", { class: "n", text: `${s.from_stop} to ${s.to_stop}` }),
          h("p", { class: "n", text: `Route ${s.route} · ${fareText(s)} · ${fmtTime(s.issued_at)}` }),
          s.note ? h("p", { class: "note", text: s.note }) : null,
          h("button", { class: "btn small", type: "button", onclick: () => dropSample(i) }, "Drop into bin"),
        ),
      ),
    );
  }

  function dropSample(index) {
    if (busy) return;
    samples[index].dropped += 1;
    renderSamples();
    doScan(samples[index]);
  }

  async function loadSamples() {
    const data = await api("/api/samples");
    samples = (data.tickets || []).map((t) => ({ ...t, dropped: 0 }));
    renderSamples();
  }

  function nowLocalInput() {
    const d = new Date();
    d.setMinutes(d.getMinutes() - d.getTimezoneOffset());
    return d.toISOString().slice(0, 16);
  }

  manual.elements.issued_at.value = nowLocalInput();
  manual.addEventListener("submit", (event) => {
    event.preventDefault();
    const form = new FormData(manual);
    const issued = new Date(form.get("issued_at"));
    doScan({
      ticket_no: form.get("ticket_no"),
      serial: form.get("serial"),
      issued_at: Number.isNaN(issued.getTime()) ? "" : issued.toISOString(),
    });
  });
  document.getElementById("refresh").addEventListener("click", loadSamples);

  // ---- start ----------------------------------------------------------------

  (async function init() {
    const cfg = await api("/api/config");
    if (cfg.points_per_reward) config = cfg;
    topnote.textContent = `${config.points_per_reward} points = ₹${config.reward_value_rupees} off (illustrative) · tickets count for ${config.recent_hours} h`;
    await loadSamples();
    show("idle");
  })();
})();
