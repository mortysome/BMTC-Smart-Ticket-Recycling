(() => {
  "use strict";

  const token = new URLSearchParams(location.search).get("token") || "";
  const headers = token ? { "X-Admin-Token": token } : {};
  const $ = (id) => document.getElementById(id);

  function h(tag, props = {}, ...kids) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(props)) {
      if (key === "class") node.className = value;
      else if (key === "text") node.textContent = value;
      else if (value != null && value !== false) node.setAttribute(key, value);
    }
    for (const kid of kids.flat(Infinity)) if (kid != null) node.append(kid);
    return node;
  }

  const clock = (text) =>
    new Date(text).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", second: "2-digit" });

  const TILES = [
    ["tickets_accepted", "Tickets collected"],
    ["tickets_unclaimed", "Not yet saved to a number"],
    ["riders", "Riders with points"],
    ["points_issued", "Points issued"],
    ["points_outstanding", "Points outstanding"],
    ["vouchers", "Rewards redeemed"],
  ];
  const RESULTS = [
    ["accepted", "Accepted", false],
    ["duplicate", "Already used", true],
    ["expired", "Too old", true],
    ["invalid", "Not read", true],
  ];

  function render(data) {
    $("tiles").replaceChildren(
      ...TILES.map(([key, label]) =>
        h("div", { class: "tile" }, h("div", { class: "big", text: String(data.totals[key]) }), h("div", { class: "label", text: label })),
      ),
    );

    const total = Object.values(data.by_result).reduce((a, b) => a + b, 0) || 1;
    $("results").replaceChildren(
      ...RESULTS.map(([key, label, bad]) =>
        h(
          "div",
          { class: "result-row" },
          h("span", { text: label }),
          h("div", { class: "track" }, h("div", { class: "fill" + (bad ? " no" : ""), style: `width:${(data.by_result[key] / total) * 100}%` })),
          h("strong", { text: String(data.by_result[key]) }),
        ),
      ),
    );

    const peak = Math.max(1, ...data.hourly.map((b) => b.count));
    $("hourly").replaceChildren(
      ...data.hourly.map((b) =>
        h(
          "div",
          { class: "bar" },
          h("span", { text: b.count ? String(b.count) : "" }),
          h("div", { class: "col", style: `height:${(b.count / peak) * 80}%` }),
          h("span", { text: b.hour.slice(0, 2) }),
        ),
      ),
    );

    $("recent").replaceChildren(
      ...data.recent.map((r) =>
        h("tr", {}, h("td", { text: clock(r.at) }), h("td", { text: r.ticket_no || "-" }), h("td", { text: r.serial || "-" }), h("td", {}, h("span", { class: `tag ${r.result}`, text: r.result }))),
      ),
    );
    $("vouchers").replaceChildren(
      ...data.recent_vouchers.map((v) =>
        h("tr", {}, h("td", { text: clock(v.at) }), h("td", { text: v.code }), h("td", { text: `₹${v.value_rupees}` }), h("td", { text: v.mobile })),
      ),
    );
  }

  async function load() {
    try {
      const res = await fetch("/api/admin/stats", { headers });
      if (res.status === 401) {
        $("status").textContent = "An admin token is needed. Open this page as /admin?token=YOUR_TOKEN.";
        return;
      }
      render(await res.json());
      $("status").textContent = "Updated " + new Date().toLocaleTimeString("en-IN") + ". Refreshes every 5 seconds.";
    } catch (err) {
      $("status").textContent = "Could not reach the server.";
    }
  }

  $("reset").addEventListener("click", async () => {
    if (!confirm("Delete all tickets, points and rewards from this demo?")) return;
    await fetch("/api/admin/reset", { method: "POST", headers });
    load();
  });

  load();
  setInterval(load, 5000);
})();
