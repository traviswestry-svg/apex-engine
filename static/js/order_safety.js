/* Order safety panel: what APEX has at E*TRADE, and the controls that reduce risk. */
(function () {
  "use strict";
  const box = document.getElementById("orderSafety");
  if (!box) return;

  function el(tag, text, cls) {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  }
  function row(name, value, cls) {
    const line = el("div", null, "kv");
    line.append(el("span", name), el("span", value, "v " + (cls || "")));
    return line;
  }
  function button(label, action) {
    const node = el("button", label, "mini-btn");
    node.addEventListener("click", async () => {
      node.disabled = true;
      try { await action(); } catch (e) { note("Request failed: " + e.message + "." + (window.apexPaper ? "" : " Check Power E*TRADE."), true); }
      node.disabled = false;
      load();
    });
    return node;
  }
  function note(text, bad) {
    const line = document.getElementById("orderSafetyNote");
    line.textContent = text;
    line.style.color = bad ? "var(--red)" : "var(--green)";
  }
  async function post(url, body) {
    const response = await fetch(url, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    const reply = await response.json();
    const problem = (reply.errors || []).join("; ") || reply.error;
    note(reply.ok ? "Done." : problem || "Not completed.", !reply.ok);
    return reply;
  }
  function closePosition(osi, label, quantity) {
    if (!window.confirm("Close " + quantity + " x " + label + " at the live market price now?")) return null;
    return post("/api/trade/spx/close-position", { osi_key: osi, quantity: quantity, confirmed: true });
  }

  function draw(data, paper) {
    box.replaceChildren();
    const kill = data.kill_switch || {};
    box.append(row("Kill switch", kill.active ? "ON · " + (kill.reason || "") : "off", kill.active ? "bad" : "ok"));
    if (paper) box.append(row("Mode", "PAPER · no real orders", "ok"));
    else box.append(row("E*TRADE orders", data.trading_enabled ? "enabled" : "disabled", data.trading_enabled ? "warn" : ""));
    box.append(row("New entries", data.entry_routing_enabled ? "enabled" : "disabled", data.entry_routing_enabled ? "warn" : ""));
    if (data.flatten && data.flatten.active) box.append(row("Flatten", "in progress", "warn"));

    (data.prepared || []).forEach((p) => {
      const card = el("div", null, "note");
      card.style.color = "var(--red)";
      card.append(el("div", "NO STOP: " + p.quantity + " x " + p.label + ". " + p.reason));
      card.append(button("Confirm close", () => closePosition(p.osi_key, p.label, p.quantity)));
      box.append(card);
    });

    const orders = data.orders || [];
    const forced = data.forced || {};
    const closeBy = (o) => o.close_by_epoch ? " · closes by " + new Date(o.close_by_epoch * 1000)
      .toLocaleTimeString("en-US", { timeZone: "America/New_York" }) + " ET" : "";

    orders.filter((o) => o.kind === "STRATEGY" && !o.closed && o.filled_qty > 0).forEach((spread) => {
      const matched = spread.protection === "DEFINED_RISK";
      const why = forced[spread.client_order_id];
      box.append(row(spread.filled_qty + " x " + spread.label, why ? "CLOSING: " + why
        : (matched ? "defined risk" : (spread.protection || "checking").replaceAll("_", " ")) + closeBy(spread),
        matched && !why ? "ok" : "bad"));
      box.append(button("Close spread", () => closePosition(spread.close_key, spread.label, spread.filled_qty)));
    });
    orders.filter((o) => o.kind === "ENTRY" && !o.closed && o.filled_qty > 0).forEach((entry) => {
      const sold = orders.filter((o) => o.parent_id === entry.client_order_id).reduce((n, o) => n + o.filled_qty, 0);
      const held = entry.filled_qty - sold;
      if (held <= 0) return;
      const safe = entry.protection === "STOP_WORKING";
      const why = forced[entry.client_order_id];
      box.append(row(held + " x " + entry.label, why ? "CLOSING: " + why
        : (safe ? "stop $" + entry.stop_plan : (entry.protection || "checking").replaceAll("_", " ")) + closeBy(entry),
        safe && !why ? "ok" : "bad"));
      box.append(button("Close " + held, () => closePosition(entry.osi, entry.label, held)));
    });

    orders.filter((o) => o.status === "UNKNOWN" || o.status === "SENDING").forEach((o) => {
      box.append(row("Unconfirmed " + o.kind.toLowerCase(), o.note || "checking E*TRADE", "warn"));
      if (!paper) box.append(button("Settle", () => {
        const id = window.prompt("Order id shown by E*TRADE. Leave empty if E*TRADE shows no such order.");
        if (id === null) return null;
        return post("/api/trade/spx/settle-order", {
          client_order_id: o.client_order_id, order_id: id.trim(), not_placed: !id.trim(), confirmed: true,
        });
      }));
    });

    const controls = el("div");
    controls.style.marginTop = "6px";
    controls.append(button(kill.active ? "Turn kill switch off" : "Kill switch ON", () => {
      if (kill.active && !window.confirm("Allow new entries again?")) return null;
      return post("/api/execution-certification/kill-switch", { active: !kill.active, reason: "MANUAL" });
    }));
    controls.append(" ", button("FLATTEN", () => {
      if (!window.confirm(paper ? "Cancel all paper orders and close every paper position?"
        : "Cancel all SPX/SPXW orders expiring today and close every such position, " +
        "including ones you opened outside APEX?")) return null;
      note("Flattening. This can take up to 30 seconds.");
      return post("/api/trade/spx/flatten", { confirmed: true });
    }));
    box.append(controls);
  }

  const money = (v) => v == null ? "—" : (v < 0 ? "-$" : "$") + Math.abs(v).toFixed(2);

  async function loadPaper(paper) {
    const panel = document.getElementById("paperResults");
    if (!panel) return;
    try {
      const data = (await (await fetch("/api/trade/spx/paper-results")).json()).data || {};
      const s = data.summary || {};
      panel.hidden = !paper && !s.closed;
      const body = panel.querySelector("div");
      body.replaceChildren(
        row("Sessions / trades", (s.sessions || 0) + " / " + (s.closed || 0)),
        row("Result after fees", money(s.total_pnl || 0), s.total_pnl > 0 ? "ok" : s.total_pnl < 0 ? "bad" : ""),
        row("Win rate", s.win_rate_pct == null ? "—" : s.win_rate_pct + "%"),
        row("Win rate needed", s.breakeven_win_rate_pct == null ? "—" : s.breakeven_win_rate_pct + "%"),
        row("Average win / loss", money(s.average_win) + " / " + money(s.average_loss == null ? null : -s.average_loss)),
        row("Entries not filled", String(s.entries_not_filled || 0)));
      if (s.unresolved) body.append(row("Ended without an exit", String(s.unresolved), "bad"));
      (data.trades || []).slice(0, 8).forEach((t) => body.append(row(
        t.day.slice(5) + " · " + t.quantity + " x " + t.contract.replace(/ \d{4}-\d\d-\d\d/g, ""),
        t.pnl == null ? t.status.toLowerCase() : money(t.pnl), t.pnl > 0 ? "ok" : t.pnl < 0 ? "bad" : "")));
    } catch (e) { panel.hidden = !paper; }
  }

  /* What APEX is calling, shown before a contract is picked. */
  function drawCall(d) {
    const line = document.getElementById("apexCall");
    if (!line) return;
    let text = "APEX decision unavailable. Do not open a trade.", color = "var(--red)";
    if (d) {
      if (d.warming) { text = "APEX is warming up. No decision yet."; color = "var(--muted)"; }
      else if (d.trade) { text = "APEX IS CALLING A TRADE: " + d.trade + (d.trade === "PUT" ? " (down)" : " (up)"); color = "var(--green)"; }
      else {
        text = "NO TRADE" + (d.lean ? " · leaning " + d.lean : "") + (d.why_not.length ? " · " + d.why_not.join("; ") : "");
        color = "var(--yellow, #d29922)";
      }
      if (d.age_seconds != null) text += " · " + Math.round(d.age_seconds) + " s old";
    }
    line.textContent = text;
    line.style.color = color;
  }

  async function load() {
    try {
      const reply = await (await fetch("/api/trade/spx/order-safety")).json();
      const paper = reply.mode === "paper";
      window.apexPaper = paper;
      const badge = document.getElementById("modeBadge");
      if (paper && badge) badge.textContent = "PAPER";
      drawCall((reply.data || {}).decision);
      draw(reply.data || {}, paper);
      loadPaper(paper);
    } catch (e) {
      drawCall(null);
      box.replaceChildren(row("Order safety", "unavailable", "bad"));
    }
  }
  load();
  setInterval(load, 15000);
})();
