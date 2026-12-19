/* Starlink fleet dashboard, served by the receiver. No outside libraries. */
(function () {
  "use strict";

  var REFRESH_MS = 30000;
  var state = {
    data: null, selected: null, filter: "All", query: "", hours: 6,
    series: null, seriesFor: null, lastOk: null, failing: false, world: null,
    view: null, dragged: false, streets: readPref("streets") !== "off", tileBox: null, land: null, picking: null, draft: null, draftText: "", locMsg: "", saving: false,
    custEdit: null, custDraft: null, custMsg: ""
  };
  function readPref(k) { try { return localStorage.getItem(k); } catch (e) { return null; } }
  var LOC_SOURCES = {
    dish: "From the dish’s GPS", gps: "From a GPS on the Pi", router: "From the router’s GPS",
    fixed: "Fixed in the agent’s settings", map: "Pinned on the map"
  };
  var STATUS = {
    Online: { cls: "good", label: "Online" },
    Degraded: { cls: "warn", label: "Degraded" },
    Offline: { cls: "crit", label: "Offline" },
    New: { cls: "none", label: "New" }
  };

  // ------------------------------------------------------------ helpers
  function $(id) { return document.getElementById(id); }
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function isNum(v) { return typeof v === "number" && isFinite(v); }
  function fmt(v, nd, unit) {
    if (!isNum(v)) return "–";
    var s = v.toLocaleString(undefined, { minimumFractionDigits: nd || 0, maximumFractionDigits: nd || 0 });
    return unit ? s + "<small>" + unit + "</small>" : s;
  }
  function plain(v, nd, unit) {
    if (!isNum(v)) return "–";
    return v.toLocaleString(undefined, { minimumFractionDigits: nd || 0, maximumFractionDigits: nd || 0 }) + (unit || "");
  }
  function t(s) { return s ? new Date(s) : null; }
  function timeOf(d) { return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }); }
  function dateTime(d) {
    return d.toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
  }
  function ago(s) {
    var d = t(s);
    if (!d) return "never";
    var m = Math.round((Date.now() - d.getTime()) / 60000);
    if (m < 1) return "just now";
    if (m < 60) return m + " min ago";
    var h = Math.floor(m / 60);
    if (h < 48) return h + " h " + (m % 60) + " min ago";
    return Math.floor(h / 24) + " days ago";
  }
  function dur(min) {
    if (!isNum(min)) return "–";
    if (min < 60) return Math.round(min) + " min";
    var h = Math.floor(min / 60), m = Math.round(min % 60);
    return h + " h" + (m ? " " + m + " min" : "");
  }
  function glyph(status) {
    var c = (STATUS[status] || STATUS.New).cls;
    if (c === "good") return '<svg viewBox="0 0 16 16" aria-hidden="true"><circle cx="8" cy="8" r="7" class="fill-good"/><path d="M4.6 8.2l2.2 2.2 4.6-4.6" fill="none" stroke="#fff" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/></svg>';
    if (c === "warn") return '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M8 1.2l7 12.6H1z" class="fill-warn" stroke-linejoin="round"/><path d="M8 6v3.6" stroke="#191919" stroke-width="1.7" stroke-linecap="round"/><circle cx="8" cy="11.8" r="1" fill="#191919"/></svg>';
    if (c === "crit") return '<svg viewBox="0 0 16 16" aria-hidden="true"><circle cx="8" cy="8" r="7" class="fill-crit"/><path d="M5.4 5.4l5.2 5.2M10.6 5.4l-5.2 5.2" stroke="#fff" stroke-width="1.9" stroke-linecap="round"/></svg>';
    return '<svg viewBox="0 0 16 16" aria-hidden="true"><circle cx="8" cy="8" r="6.2" class="fill-none"/></svg>';
  }
  function pill(status) {
    return '<span class="pill">' + glyph(status) + esc((STATUS[status] || { label: status }).label) + "</span>";
  }
  function median(a) {
    if (!a.length) return null;
    var s = a.slice().sort(function (x, y) { return x - y; }), m = s.length >> 1;
    return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
  }
  function svgEl(tag, attrs) {
    var el = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (var k in attrs) el.setAttribute(k, attrs[k]);
    return el;
  }

  // ------------------------------------------------------------ tooltip
  var tip = $("tip");
  function showTip(html, x, y) {
    tip.innerHTML = html;
    tip.hidden = false;
    var w = tip.offsetWidth, h = tip.offsetHeight;
    var left = x + 14, top = y + 14;
    if (left + w > window.innerWidth - 8) left = x - w - 14;
    if (top + h > window.innerHeight - 8) top = y - h - 14;
    tip.style.left = Math.max(8, left) + "px";
    tip.style.top = Math.max(8, top) + "px";
  }
  function hideTip() { tip.hidden = true; }

  // ------------------------------------------------------------ data
  function load() {
    return fetch("ui/data.json", { cache: "no-store", credentials: "same-origin" })
      .then(function (r) {
        if (!r.ok) throw new Error(r.status === 401 ? "Signed out. Reload the page to sign in again." : "The receiver answered " + r.status + ".");
        return r.json();
      })
      .then(function (d) {
        state.data = d;
        state.lastOk = new Date();
        state.failing = false;
        $("banner").hidden = true;
        if (!state.selected || !byId(state.selected)) {
          var first = sorted(d.terminals)[0];
          state.selected = first ? first.terminal_id : null;
        }
        render();
        return loadSeries();
      })
      .catch(function (e) {
        state.failing = true;
        var b = $("banner");
        b.textContent = "Can’t reach the receiver: " + (e.message || e) + " Showing the last data received.";
        b.hidden = false;
        freshness();
      });
  }
  function loadSeries() {
    var id = state.selected;
    if (!id) { state.series = null; renderCharts(); return Promise.resolve(); }
    return fetch("ui/series.json?terminal=" + encodeURIComponent(id) + "&hours=" + state.hours, { cache: "no-store" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (s) {
        if (id !== state.selected) return;
        state.series = s;
        state.seriesFor = id;
        renderCharts();
      });
  }
  function byId(id) {
    var ts = state.data ? state.data.terminals : [];
    for (var i = 0; i < ts.length; i++) if (ts[i].terminal_id === id) return ts[i];
    return null;
  }
  var ORDER = { Offline: 0, Degraded: 1, New: 2, Online: 3 };
  // Most urgent first: the attention score (offline, failed updates, old firmware...), then status,
  // then the longest-silent, then by site and name.
  function sorted(ts) {
    return ts.slice().sort(function (a, b) {
      return ((b.attention_score || 0) - (a.attention_score || 0)) || (ORDER[a.status] - ORDER[b.status]) ||
        String(a.last_seen || "").localeCompare(String(b.last_seen || "")) ||
        String(a.site).localeCompare(b.site) || String(a.name).localeCompare(b.name);
    });
  }
  // "Needs attention" counts warnings and critical reasons; info-only reasons (no map position,
  // no custodian, Pi software behind) still sort a terminal up but don't count.
  function urgent(x) {
    return (x.attention || []).some(function (a) { return a.level !== "info"; });
  }
  var LEVEL = { critical: "Offline", warning: "Degraded", info: "New" };
  function reasonChips(x, max) {
    // the status pill already says Degraded
    var a = (x.attention || []).filter(function (r) { return r.key !== "degraded"; }), shown = max ? a.slice(0, max) : a;
    return shown.map(function (r) {
      return '<span class="why lvl-' + esc(r.level) + '">' + (r.level === "info" ? "" : glyph(LEVEL[r.level])) + esc(r.text) + "</span>";
    }).join("") + (max && a.length > max ? '<span class="why lvl-info">+' + (a.length - max) + "</span>" : "");
  }

  // ------------------------------------------------------------ render
  function render() {
    var d = state.data;
    var sites = {};
    d.terminals.forEach(function (x) { sites[x.site || "–"] = 1; });
    var n = d.terminals.length, ns = Object.keys(sites).length;
    $("subtitle").textContent = n + " terminal" + (n === 1 ? "" : "s") + " · " + ns + " site" + (ns === 1 ? "" : "s");
    document.title = countOf("Offline") ? "(" + countOf("Offline") + " offline) Starlink fleet" : "Starlink fleet";
    renderKpis();
    renderFilters();
    renderList();
    renderDetail();
    renderMap();
    renderHeatmap();
    renderOutages();
    renderEvents();
    var th = d.thresholds;
    $("foot").innerHTML = "Degraded means latency over " + th.latency_ms + " ms, obstruction over " + th.obstruction_pct +
      "%, ping loss over " + th.drop_pct + "%, or an active alert. Offline after " + th.stale_intervals +
      " missed check-ins. Data refreshes every 30 seconds.";
    freshness();
  }
  function countOf(s) {
    return state.data.terminals.filter(function (x) { return x.status === s; }).length;
  }
  function freshness() {
    var f = $("freshness");
    if (!state.lastOk) { f.textContent = ""; return; }
    f.className = "fresh" + (state.failing ? " stale" : "");
    f.innerHTML = '<span class="dot"></span><span class="txt">' + (state.failing ? "Last update " : "Updated ") +
      esc(timeOf(state.lastOk)) + "</span>";
  }

  function renderKpis() {
    var ts = state.data.terminals;
    var live = ts.filter(function (x) { return x.status !== "Offline"; });
    var lat = median(live.map(function (x) { return x.latency_ms; }).filter(isNum));
    var down = live.reduce(function (s, x) { return s + (isNum(x.downlink_mbps) ? x.downlink_mbps : 0); }, 0);
    var up = live.reduce(function (s, x) { return s + (isNum(x.uplink_mbps) ? x.uplink_mbps : 0); }, 0);
    var upt = ts.length ? ts.reduce(function (s, x) { return s + (x.uptime_24h_pct || 0); }, 0) / ts.length : null;
    var tiles = [
      ["Online", '<span class="st">' + glyph("Online") + "Online</span>", countOf("Online"), "of " + ts.length],
      ["Degraded", '<span class="st">' + glyph("Degraded") + "Degraded</span>", countOf("Degraded"), "slow, obstructed or alerting"],
      ["Offline", '<span class="st">' + glyph("Offline") + "Offline</span>", countOf("Offline"), "not connected"],
      ["att", "Needs attention", ts.filter(urgent).length, "offline, failing updates or old firmware"],
      ["lat", "Median latency", lat == null ? "–" : fmt(lat, 0, "ms"), "fleet now: " + plain(down, down < 10 ? 1 : 0, " Mbps") + " down, " + plain(up, 1, " Mbps") + " up"],
      ["upt", "Uptime, 24 h", upt == null ? "–" : fmt(upt, upt >= 99.95 ? 0 : 1, "%"), "fleet average"]
    ];
    $("kpis").innerHTML = tiles.map(function (k) {
      return '<div class="kpi"><div class="label">' + k[1] + '</div><div class="value">' + k[2] +
        '</div><div class="sub">' + esc(k[3]) + "</div></div>";
    }).join("");
  }

  function renderFilters() {
    var opts = ["All", "Attention", "Online", "Degraded", "Offline"];
    $("filters").innerHTML = opts.map(function (o) {
      var n = o === "All" ? state.data.terminals.length : o === "Attention" ? state.data.terminals.filter(urgent).length : countOf(o);
      return '<button type="button" class="chip" data-f="' + o + '" aria-pressed="' + (state.filter === o) + '">' +
        (o === "All" ? "" : o === "Attention" ? glyph("Degraded") : glyph(o)) + (o === "Attention" ? "Needs attention" : o) + " " + n + "</button>";
    }).join("");
  }

  function visible() {
    var q = state.query.trim().toLowerCase();
    return sorted(state.data.terminals).filter(function (x) {
      if (state.filter === "Attention" ? !urgent(x) : state.filter !== "All" && x.status !== state.filter) return false;
      if (!q) return true;
      return [x.name, x.site, x.region, x.terminal_id, x.hardware, x.custodian_name, x.software_version]
        .join(" ").toLowerCase().indexOf(q) >= 0;
    });
  }

  function renderList() {
    var rows = visible();
    $("empty").hidden = rows.length > 0;
    if (!state.data.terminals.length) {
      $("empty").hidden = false;
      $("empty").textContent = "No terminals yet. They appear here after an agent sends its first reading.";
    } else {
      $("empty").textContent = "No terminals match.";
    }
    $("terminals").innerHTML = rows.map(function (x) {
      var off = x.status === "Offline";
      var meta = off
        ? "<span>" + esc(x.cause || "Offline") + "</span><span>seen " + esc(ago(x.last_seen)) + "</span>"
        : "<span>Latency <b>" + plain(x.latency_ms, 0, " ms") + "</b></span><span>Down <b>" + plain(x.downlink_mbps, 1, " Mbps") +
          "</b></span><span>Obstr. <b>" + plain(x.obstruction_pct, 1, "%") + "</b></span>";
      return '<li><button type="button" class="term" data-id="' + esc(x.terminal_id) + '" aria-current="' + (x.terminal_id === state.selected) + '">' +
        '<span class="name">' + esc(x.name) + '</span>' + pill(x.status) +
        '<span class="meta"><span>' + esc(x.site || "–") + "</span>" + meta + "</span>" +
        (urgent(x) ? '<span class="whys">' + reasonChips(x, 2) + "</span>" : "") + "</button></li>";
    }).join("");
  }

  function renderDetail() {
    var x = byId(state.selected);
    var el = $("detail");
    // keep typing in a form across the 30-second refresh
    var ae = document.activeElement, keepId = ae && (ae.id === "loc-input" || /^cust-/.test(ae.id)) ? ae.id : null;
    var caret = keepId && ae.setSelectionRange ? [ae.selectionStart, ae.selectionEnd] : null;
    if (!x) {
      el.innerHTML = '<p class="muted empty">Select a terminal to see its details.</p>';
      return;
    }
    var off = x.status === "Offline";
    var th = state.data.thresholds;
    var reasons = [];
    if (x.status === "Degraded") {
      if (isNum(x.latency_ms) && x.latency_ms > th.latency_ms) reasons.push("latency above " + th.latency_ms + " ms");
      if (isNum(x.obstruction_pct) && x.obstruction_pct > th.obstruction_pct) reasons.push("obstruction above " + th.obstruction_pct + "%");
      if (x.alerts) reasons.push("active alert");
      if (!reasons.length) reasons.push("ping loss or a momentary obstruction");
    }
    var cause = off
      ? '<div class="cause"><b>Offline:</b> ' + esc(x.cause || "not connected") + ". Last seen " + esc(ago(x.last_seen)) + ".</div>"
      : x.status === "Degraded" ? '<div class="cause warn"><b>Degraded:</b> ' + esc(reasons.join(", ")) + ".</div>" : "";
    var fleet = state.data.fleet || {};
    var newest = fleet.firmware_newest, fwOld = newest && x.software_version && x.software_version !== newest;
    // when offline, show what the dish reported the last time it answered
    var stats = [
      [off ? "Latency, last seen" : "Latency", fmt(off ? x.seen_latency_ms : x.latency_ms, 0, "ms")],
      [off ? "Downlink, last seen" : "Downlink", fmt(off ? x.seen_downlink_mbps : x.downlink_mbps, 1, "Mbps")],
      [off ? "Uplink, last seen" : "Uplink", fmt(off ? x.seen_uplink_mbps : x.uplink_mbps, 1, "Mbps")],
      [off ? "Obstruction, last seen" : "Obstruction", fmt(off ? x.seen_obstruction_pct : x.obstruction_pct, 1, "%")],
      ["Uptime, 24 h", fmt(x.uptime_24h_pct, x.uptime_24h_pct >= 99.95 ? 0 : 2, "%")],
      ["Since reboot", isNum(x.hours_since_reboot) ? (x.hours_since_reboot >= 48 ? fmt(x.hours_since_reboot / 24, 1, "days") : fmt(x.hours_since_reboot, 1, "h")) : "–"],
      ["Firmware", '<span class="small">' + (fwOld ? glyph("Degraded") : "") + esc(x.software_version || "–") + "</span>"],
      ["Update", esc((off ? x.seen_update_state : x.update_state) || "–")]
    ];
    var attn = (x.attention || []).length
      ? '<div class="attn"><div class="attn-h">Needs attention</div><div class="whys">' + reasonChips(x) + "</div></div>" : "";
    var alertText = off ? x.seen_alerts : x.alerts;
    var alerts = alertText ? alertText.split("; ").map(function (a) { return '<span class="pill">' + glyph("Degraded") + esc(a) + "</span>"; }).join("") : "None";
    el.innerHTML =
      '<div class="detail-head"><div><h2>' + esc(x.name) + '</h2><div class="ids">' + esc(x.site || "–") +
      (x.region ? " · " + esc(x.region) : "") + " · " + esc(x.terminal_id) + "</div></div>" + pill(x.status) + "</div>" + cause + attn +
      '<div class="stats">' + stats.map(function (s) { return '<div class="stat"><div class="k">' + s[0] + '</div><div class="v">' + s[1] + "</div></div>"; }).join("") + "</div>" +
      '<div class="chart-title"><h3>History</h3><div class="seg" role="group" aria-label="Time range" id="range">' +
      [[1, "1 h"], [6, "6 h"], [24, "24 h"], [168, "7 d"]].map(function (r) {
        return '<button type="button" data-h="' + r[0] + '" aria-pressed="' + (state.hours === r[0]) + '">' + r[1] + "</button>";
      }).join("") + "</div></div>" +
      '<div class="chart-block"><div class="chart-title"><h3>Latency</h3><span class="muted small">ms</span></div><div class="chart" id="c-lat"></div>' +
      '<div class="legend"><span><span class="ln ln-1"></span>Latency</span><span><span class="ln ln-t"></span>Degraded above ' + th.latency_ms + ' ms</span></div></div>' +
      '<div class="chart-block"><div class="chart-title"><h3>Throughput</h3><span class="muted small">Mbps, current use</span></div><div class="chart" id="c-tp"></div>' +
      '<div class="legend"><span><span class="ln ln-1"></span>Downlink</span><span><span class="ln ln-2"></span>Uplink</span></div></div>' +
      '<div class="chart-block"><div class="chart-title"><h3>Status</h3></div><div class="chart" id="c-st"></div>' +
      '<div class="legend">' + legendStatus() + "</div></div>" +
      '<dl class="info-list"><dt>Custodian</dt><dd>' + custodianHtml(x) + "</dd>" +
      "<dt>Emails</dt><dd>" + notifyHtml(x) + "</dd>" +
      "<dt>Firmware</dt><dd>" + firmwareHtml(x, newest) + "</dd>" +
      "<dt>Pi software</dt><dd>" + esc(x.agent_version || "–") +
      (fleet.software_latest && x.attention && x.attention.some(function (a) { return a.key === "software_behind"; })
        ? ' <span class="small muted">(latest ' + esc(fleet.software_latest) + ")</span>" : "") + "</dd>" +
      "<dt>Hardware</dt><dd>" + esc(x.hardware || "–") + "</dd><dt>" + (off ? "Alerts, last seen" : "Alerts") + "</dt><dd class=\"alerts\">" + alerts +
      "</dd><dt>Last reading</dt><dd>" + esc(x.last_reading ? dateTime(t(x.last_reading)) + " (" + ago(x.last_reading) + ")" : "–") +
      "</dd><dt>Location</dt><dd>" + locationHtml(x) +
      "</dd><dt>Agent</dt><dd>" + esc(x.agent_id || "–") + ", every " + esc(x.interval_s) + " s</dd></dl>";
    if (keepId && $(keepId)) { $(keepId).focus(); if (caret) $(keepId).setSelectionRange(caret[0], caret[1]); }
    renderCharts();
  }
  function firmwareHtml(x, newest) {
    if (!x.software_version) return "–";
    var since = x.firmware_since ? (x.firmware_since_floor ? "seen since " : "installed ") + dateTime(t(x.firmware_since)) +
      " (" + ago(x.firmware_since).replace(" ago", "") + (x.firmware_since_floor ? " or more" : "") + ")" : "";
    var h = '<span class="num">' + esc(x.software_version) + "</span>" + (since ? '<div class="small muted">' + esc(since) + "</div>" : "");
    if (newest && newest !== x.software_version) h += '<div class="small muted">Newest in the fleet: <span class="num">' + esc(newest) + "</span></div>";
    else if (newest) h += '<div class="small muted">The newest in the fleet.</div>';
    return h;
  }

  // ------------------------------------------------------------ per-terminal email choices
  var KIND_TEXT = { firmware_warning: "Firmware warning", firmware_critical: "Firmware critical", update_failed: "Update failed",
    offline: "Offline", pi_update_failed: "Pi update failed" };
  function notifyHtml(x) {
    var sel = function (v, label) { return '<option value="' + v + '"' + (x.deployment === v ? " selected" : "") + ">" + label + "</option>"; };
    var h = '<select id="t-deploy" class="search sel" aria-label="How this terminal is used">' +
      sel("always", "Always on: offline is a problem") + sel("incident", "Incident only: offline is normal") + "</select>" +
      '<label class="check small"><input type="checkbox" id="t-notify-cust"' + (x.notify_custodian ? " checked" : "") + (x.notify_muted ? " disabled" : "") +
        "> Email reminders to the custodian</label>" +
      '<label class="check small"><input type="checkbox" id="t-muted"' + (x.notify_muted ? " checked" : "") + "> Mute all emails for this terminal</label>";
    (x.notices || []).forEach(function (n) {
      var parts = [];
      if (n.admin_ts) parts.push("admins emailed " + ago(n.admin_ts) + (n.admin_n > 1 ? " (" + n.admin_n + "×)" : ""));
      if (n.cust_ts) parts.push("custodian emailed " + ago(n.cust_ts) + (n.cust_n > 1 ? " (" + n.cust_n + "×)" : ""));
      h += '<div class="small muted">' + esc(n.text) + ": " + esc(parts.length ? parts.join(", ") : "no email sent") + "</div>";
    });
    return h;
  }
  function saveTerminalSettings() {
    var x = byId(state.selected);
    if (!x) return;
    fetch("ui/terminal-settings", {
      method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ terminal_id: x.terminal_id, deployment: $("t-deploy").value,
        notify_custodian: $("t-notify-cust").checked, notify_muted: $("t-muted").checked })
    }).then(function (r) {
      if (!r.ok) return r.text().then(function (m) { throw new Error(m.trim() || "The receiver answered " + r.status); });
      return load();
    }).catch(function (e) { window.alert("Not saved: " + (e.message || e)); load(); });
  }
  document.addEventListener("change", function (ev) {
    if (ev.target.id === "t-deploy" || ev.target.id === "t-notify-cust" || ev.target.id === "t-muted") saveTerminalSettings();
  });

  // ------------------------------------------------------------ custodian
  var CUST = [["name", "Name", "text", 100], ["phone", "Phone", "tel", 40], ["email", "Email", "email", 120]];
  function custodianHtml(x) {
    if (state.custEdit === x.terminal_id) {
      var d = state.custDraft || {};
      return '<div class="cust-form">' + CUST.map(function (f) {
        return '<label for="cust-' + f[0] + '" class="small muted">' + f[1] + '</label><input id="cust-' + f[0] + '" class="search" type="' + f[2] +
          '" maxlength="' + f[3] + '" autocomplete="off" value="' + esc(d[f[0]] || "") + '">';
      }).join("") +
        '<label for="cust-notes" class="small muted">Notes (where the dish is, access, best time to call)</label>' +
        '<textarea id="cust-notes" class="search" rows="3" maxlength="500">' + esc(d.notes || "") + "</textarea>" +
        (state.custMsg ? '<p class="small loc-msg" role="alert">' + esc(state.custMsg) + "</p>" : "") +
        '<div class="loc-actions"><button type="button" class="btn primary small-btn" data-act="save-cust"' + (state.saving ? " disabled" : "") + ">Save</button>" +
        '<button type="button" class="btn small-btn" data-act="cancel-cust">Cancel</button>' +
        ((x.custodian_name || x.custodian_phone || x.custodian_email || x.custodian_notes) ? '<button type="button" class="btn small-btn" data-act="clear-cust">Remove</button>' : "") +
        "</div></div>";
    }
    var has = x.custodian_name || x.custodian_phone || x.custodian_email;
    var h = has ? esc(x.custodian_name || "") +
      (x.custodian_phone ? '<div><a href="tel:' + esc(x.custodian_phone.replace(/[^0-9+]/g, "")) + '">' + esc(x.custodian_phone) + "</a></div>" : "") +
      (x.custodian_email ? '<div><a href="mailto:' + esc(x.custodian_email) + '">' + esc(x.custodian_email) + "</a></div>" : "")
      : '<span class="muted">None on file.</span>';
    if (x.custodian_notes) h += '<div class="small muted cust-notes">' + esc(x.custodian_notes) + "</div>";
    return h + '<div class="loc-actions"><button type="button" class="btn small-btn" data-act="edit-cust">' + (has || x.custodian_notes ? "Edit" : "Add custodian") + "</button>" +
      ((x.attention || []).some(function (a) { return a.level !== "info"; })
        ? '<button type="button" class="btn small-btn" data-act="msg-cust">Message for custodian</button>' : "") + "</div>";
  }
  function editCustodian() {
    var x = byId(state.selected);
    if (!x) return;
    state.custEdit = x.terminal_id;
    state.custDraft = { name: x.custodian_name || "", phone: x.custodian_phone || "", email: x.custodian_email || "", notes: x.custodian_notes || "" };
    state.custMsg = "";
    renderDetail();
    if ($("cust-name")) $("cust-name").focus();
  }
  function stopCustodian() { state.custEdit = null; state.custDraft = null; state.custMsg = ""; state.saving = false; renderDetail(); }
  function saveCustodian(clear) {
    var id = state.custEdit, d = clear ? { name: "", phone: "", email: "", notes: "" } : state.custDraft;
    if (!id || !d) return;
    if (d.email && !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(d.email.trim())) { state.custMsg = "That email address doesn’t look right."; renderDetail(); return; }
    if (clear && !window.confirm("Remove the custodian for this terminal?")) return;
    state.saving = true;
    fetch("ui/custodian", {
      method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ terminal_id: id, name: d.name, phone: d.phone, email: d.email, notes: d.notes })
    }).then(function (r) {
      if (!r.ok) return r.text().then(function (tx) { throw new Error(tx.trim() || "The receiver answered " + r.status); });
      state.custEdit = null; state.custDraft = null; state.custMsg = ""; state.saving = false;
      return load();
    }).catch(function (e) { state.saving = false; state.custMsg = "Not saved: " + (e.message || e); renderDetail(); });
  }

  // ------------------------------------------------------------ text for people: custodian message and SITREP
  function zulu(d) { return d.toISOString().replace(/:\d\d\.\d{3}Z$/, "Z").replace("T", " "); }
  function has(x, key) { return (x.attention || []).some(function (a) { return a.key === key; }); }
  function custodianMessage(x) {
    var newest = (state.data.fleet || {}).firmware_newest, off = x.status === "Offline";
    var L = [];
    L.push("Hello" + (x.custodian_name ? " " + x.custodian_name.split(" ")[0] : "") + ",");
    L.push("");
    L.push("The Starlink terminal \u201c" + x.name + "\u201d at " + (x.site || "your site") + " needs a little help.");
    L.push("");
    if (off) L.push("- It last connected " + (x.last_seen ? dateTime(t(x.last_seen)) + " (" + ago(x.last_seen) + ")" : "a while ago") + ".");
    else if (x.status === "Degraded") L.push("- It is connected but running poorly right now.");
    if (x.software_version) L.push("- Its software is " + x.software_version + (newest && newest !== x.software_version ? "; the newest in our fleet is " + newest + "." : "."));
    if (has(x, "update_failed")) L.push("- Its last software update failed.");
    if (has(x, "reboot")) L.push("- It needs a restart to finish a software update.");
    if (has(x, "firmware_stale")) L.push("- It hasn\u2019t updated its software in a long time.");
    L.push("");
    L.push("Could you please:");
    var n = 1;
    if (off) L.push(n++ + ". Check that the dish and its router are plugged in and powered on, and the cable between them is connected.");
    if (has(x, "update_failed") || has(x, "reboot")) L.push(n++ + ". Restart it: unplug the power for 30 seconds, then plug it back in.");
    if (has(x, "firmware_behind") || has(x, "firmware_stale") || has(x, "update_failed") || off) {
      L.push(n++ + ". Leave it powered on overnight with a clear view of the sky, so it can download and install the latest software by itself.");
    }
    if (x.status === "Degraded") L.push(n++ + ". Check nothing new is blocking its view of the sky (trees, buildings, snow).");
    L.push(n++ + ". Reply to let me know when that\u2019s done, or if anything looks damaged.");
    L.push("");
    L.push("Terminal ID: " + x.terminal_id);
    L.push("");
    L.push("Thank you!");
    return L.join("\n");
  }
  function sitrep() {
    var d = state.data, ts = d.terminals, now = new Date();
    var count = function (list, s) { return list.filter(function (x) { return x.status === s; }).length; };
    var live = ts.filter(function (x) { return x.status !== "Offline"; });
    var lat = median(live.map(function (x) { return x.latency_ms; }).filter(isNum));
    var upt = ts.length ? ts.reduce(function (sum, x) { return sum + (x.uptime_24h_pct || 0); }, 0) / ts.length : null;
    var L = ["STARLINK FLEET STATUS REPORT",
      "As of " + now.toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) + " local (" + zulu(now) + ")", "",
      "Terminals: " + ts.length + "  |  Online " + count(ts, "Online") + "  |  Degraded " + count(ts, "Degraded") + "  |  Offline " + count(ts, "Offline") +
        (count(ts, "New") ? "  |  New " + count(ts, "New") : ""),
      "Fleet uptime, last 24 h: " + (upt == null ? "–" : upt.toFixed(1) + "%") + "  |  Median latency: " + (lat == null ? "–" : Math.round(lat) + " ms")];
    if ((d.fleet || {}).firmware_newest) L.push("Newest firmware in the fleet: " + d.fleet.firmware_newest);
    var regions = {};
    ts.forEach(function (x) { (regions[x.region || "No region"] = regions[x.region || "No region"] || []).push(x); });
    var names = Object.keys(regions).sort();
    if (names.length > 1) {
      L.push("", "By region:");
      names.forEach(function (r) {
        var g = regions[r];
        L.push("- " + r + ": " + g.length + " terminal" + (g.length === 1 ? "" : "s") + ", " + count(g, "Online") + " online, " +
          count(g, "Degraded") + " degraded, " + count(g, "Offline") + " offline");
      });
    }
    var att = sorted(ts).filter(urgent);
    L.push("", "Needs attention (" + att.length + "):");
    if (!att.length) L.push("- None.");
    att.forEach(function (x, i) {
      L.push((i + 1) + ". " + x.name + ", " + (x.site || "no site") + (x.region ? " (" + x.region + ")" : "") + ": " +
        x.attention.filter(function (a) { return a.key !== "no_custodian"; }).map(function (a) { return a.text; }).join("; "));
      var c = [x.custodian_name, x.custodian_phone, x.custodian_email].filter(Boolean).join(", ");
      L.push("   Custodian: " + (c || "none on file"));
    });
    var outs = d.outages || [];
    var ongoing = outs.filter(function (o) { return o.ongoing === "yes"; }).length;
    L.push("", "Outages in the last 24 h: " + outs.length + (ongoing ? " (" + ongoing + " ongoing)" : ""));
    return L.join("\n");
  }
  function showText(title, text, note) {
    var dlg = $("textdlg");
    $("textdlg-title").textContent = title;
    $("textdlg-note").textContent = note || "";
    $("textdlg-text").value = text;
    $("textdlg-msg").textContent = "";
    if (dlg.showModal) dlg.showModal(); else dlg.setAttribute("open", "");
    $("textdlg-text").focus();
    $("textdlg-text").setSelectionRange(0, 0);
    $("textdlg-text").scrollTop = 0;
  }
  function copyText() {
    var ta = $("textdlg-text"), done = function () { $("textdlg-msg").textContent = "Copied. Paste it into your email, text or report."; };
    var fallback = function () {
      ta.focus(); ta.select();
      var ok = false;
      try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
      if (ok) done(); else $("textdlg-msg").textContent = "Select the text and copy it (Ctrl+C or Cmd+C).";
    };
    if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(ta.value).then(done, fallback);
    else fallback();
  }
  function locationHtml(x) {
    if (state.picking === x.terminal_id) {
      return '<div class="loc-form"><label for="loc-input" class="small muted">Latitude, longitude</label>' +
        '<div class="loc-row"><input id="loc-input" class="search" inputmode="decimal" autocomplete="off" placeholder="39.7392, -104.9903" value="' +
        esc(state.draftText) + '"><button type="button" class="btn primary" data-act="save-loc"' + (state.saving ? " disabled" : "") + ">Save</button>" +
        '<button type="button" class="btn" data-act="cancel-pick">Cancel</button></div>' +
        '<p class="small muted">Click the map, or paste coordinates (in Google Maps, right-click the spot and click the numbers to copy them).</p>' +
        (state.locMsg ? '<p class="small loc-msg" role="alert">' + esc(state.locMsg) + "</p>" : "") + "</div>";
    }
    var h = "";
    if (isNum(x.lat)) {
      h = '<span class="num">' + plain(x.lat, 4) + ", " + plain(x.lon, 4) + "</span>" +
        '<div class="small muted">' + esc(LOC_SOURCES[x.location_source] || "Reported by the agent") +
        (x.location_time ? ", " + esc(ago(x.location_time)) : "") + "</div>";
      if (x.location_source === "map" && isNum(x.reported_lat)) {
        h += '<div class="small muted">' + esc(LOC_SOURCES[x.reported_source] || "Reported") + ": " +
          plain(x.reported_lat, 4) + ", " + plain(x.reported_lon, 4) + ". Remove the pin to use it.</div>";
      }
    } else {
      h = '<span class="muted">Unknown.</span> <span class="small muted">Set it on the map, add a GPS to the Pi, or turn on location access in the Starlink app.</span>';
    }
    return h + '<div class="loc-actions"><button type="button" class="btn small-btn" data-act="pick">' +
      (x.location_source === "map" ? "Move pin" : "Set on map") + "</button>" +
      (x.location_source === "map" ? '<button type="button" class="btn small-btn" data-act="unpin">Remove pin</button>' : "") + "</div>";
  }
  function parseCoords(text) {
    // "39.7392, -104.9903", "39.7392 -104.9903" or "39.7392° N, 104.9903° W"
    var m = String(text).trim().match(/^(-?\d+(?:\.\d+)?)\s*°?\s*([NS])?\s*[,;\s]\s*(-?\d+(?:\.\d+)?)\s*°?\s*([EW])?$/i);
    if (!m) return null;
    var lat = parseFloat(m[1]) * (/s/i.test(m[2] || "") ? -1 : 1), lon = parseFloat(m[3]) * (/w/i.test(m[4] || "") ? -1 : 1);
    if (!(lat >= -90 && lat <= 90 && lon >= -180 && lon <= 180) || (lat === 0 && lon === 0)) return null;
    return { lat: lat, lon: lon };
  }
  function startPick() {
    var x = byId(state.selected);
    if (!x) return;
    state.picking = x.terminal_id;
    state.draft = isNum(x.lat) ? { lat: x.lat, lon: x.lon } : null;
    state.draftText = state.draft ? x.lat + ", " + x.lon : "";
    state.locMsg = "";
    if (isNum(x.lat)) centerMap(x.lat, x.lon, 4);
    renderDetail();
    renderMap();
    $("map").scrollIntoView({ block: "nearest", behavior: "smooth" });
  }
  function stopPick() {
    state.picking = null; state.draft = null; state.draftText = ""; state.locMsg = ""; state.saving = false;
    if (state.data) { renderDetail(); renderMap(); }
  }
  function postLocation(body) {
    state.saving = true;
    return fetch("ui/location", {
      method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body)
    }).then(function (r) {
      if (!r.ok) return r.text().then(function (t) { throw new Error(t.trim() || "The receiver answered " + r.status); });
      return load();
    });
  }
  function saveLocation() {
    var p = parseCoords(state.draftText);
    if (!p) { state.locMsg = "Enter a latitude (−90 to 90) and longitude (−180 to 180), like 39.7392, -104.9903."; renderDetail(); return; }
    var id = state.picking;
    postLocation({ terminal_id: id, lat: p.lat, lon: p.lon })
      .then(function () { state.view = null; stopPick(); })
      .catch(function (e) { state.saving = false; state.locMsg = "Not saved: " + (e.message || e); renderDetail(); });
  }
  function removePin() {
    var x = byId(state.selected);
    if (!x || !window.confirm("Remove the map pin for " + x.name + "? It goes back to the position its agent reports, if any.")) return;
    postLocation({ terminal_id: x.terminal_id, clear: true })
      .then(function () { state.saving = false; })
      .catch(function (e) { state.saving = false; window.alert("Not removed: " + (e.message || e)); });
  }
  function legendStatus() {
    return ["Online", "Degraded", "Offline"].map(function (s) {
      return '<span class="st">' + glyph(s) + s + "</span>";
    }).join("") + '<span><span class="sw sw-none"></span>No data</span>';
  }

  // ------------------------------------------------------------ charts
  function renderCharts() {
    if (!$("c-lat")) return;
    var s = state.series && state.seriesFor === state.selected ? state.series : null;
    var pts = s ? s.points.map(function (p) {
      return { t: new Date(p.ts).getTime(), status: p.status, lat: p.latency_ms, down: p.downlink_mbps, up: p.uplink_mbps };
    }) : [];
    var end = Date.now(), start = end - state.hours * 3600000;
    var x = byId(state.selected);
    var gap = ((x && x.interval_s) || 60) * 1000 * 3;
    lineChart($("c-lat"), pts, start, end, gap, [{ key: "lat", cls: "1", label: "Latency", unit: " ms", nd: 0 }],
      state.data.thresholds.latency_ms);
    lineChart($("c-tp"), pts, start, end, gap, [
      { key: "down", cls: "1", label: "Downlink", unit: " Mbps", nd: 1 },
      { key: "up", cls: "2", label: "Uplink", unit: " Mbps", nd: 1 }], null);
    statusStrip($("c-st"), pts, start, end, gap);
  }

  function niceMax(v) {
    if (!(v > 0)) return 1;
    var p = Math.pow(10, Math.floor(Math.log10(v))), n = v / p;
    return (n <= 1 ? 1 : n <= 2 ? 2 : n <= 2.5 ? 2.5 : n <= 5 ? 5 : 10) * p;
  }
  function timeTicks(start, end, w) {
    var span = end - start, want = Math.max(2, Math.floor(w / 90));
    var steps = [5, 10, 15, 30, 60, 120, 180, 360, 720, 1440].map(function (m) { return m * 60000; });
    var step = steps[steps.length - 1];
    for (var i = 0; i < steps.length; i++) if (span / steps[i] <= want) { step = steps[i]; break; }
    var off = new Date().getTimezoneOffset() * 60000;
    var first = Math.ceil((start - off) / step) * step + off, out = [];
    for (var v = first; v <= end; v += step) out.push(v);
    return { ticks: out, step: step };
  }
  function tickLabel(v, step) {
    var d = new Date(v);
    if (step >= 86400000) return d.toLocaleDateString([], { month: "short", day: "numeric" });
    if (step >= 360 * 60000 && d.getHours() === 0) return d.toLocaleDateString([], { weekday: "short" });
    return timeOf(d);
  }

  function lineChart(el, pts, start, end, gap, series, threshold) {
    var W = Math.max(280, el.clientWidth || 600), H = 150, m = { l: 40, r: 10, t: 8, b: 22 };
    var iw = W - m.l - m.r, ih = H - m.t - m.b;
    var maxV = threshold || 0;
    pts.forEach(function (p) { series.forEach(function (s) { if (isNum(p[s.key]) && p[s.key] > maxV) maxV = p[s.key]; }); });
    var yMax = niceMax(maxV * 1.1);
    var X = function (v) { return m.l + (v - start) / (end - start) * iw; };
    var Y = function (v) { return m.t + ih - v / yMax * ih; };
    var svg = svgEl("svg", { viewBox: "0 0 " + W + " " + H, height: H, role: "img",
      "aria-label": series.map(function (s) { return s.label; }).join(" and ") + " over the last " + (state.hours >= 24 ? state.hours / 24 + " days" : state.hours + " hours") });
    for (var i = 0; i <= 4; i++) {
      var v = yMax * i / 4, y = Y(v);
      svg.appendChild(svgEl("line", { x1: m.l, x2: W - m.r, y1: y, y2: y, "class": i ? "gridline" : "baseline" }));
      var tx = svgEl("text", { x: m.l - 6, y: y + 4, "text-anchor": "end" });
      tx.textContent = v.toLocaleString(undefined, { maximumFractionDigits: yMax < 4 ? 1 : 0 });
      svg.appendChild(tx);
    }
    var tt = timeTicks(start, end, iw);
    tt.ticks.forEach(function (v) {
      var tx = svgEl("text", { x: X(v), y: H - 6, "text-anchor": "middle" });
      tx.textContent = tickLabel(v, tt.step);
      svg.appendChild(tx);
    });
    if (threshold) svg.appendChild(svgEl("line", { x1: m.l, x2: W - m.r, y1: Y(threshold), y2: Y(threshold), "class": "thresh" }));
    series.forEach(function (s) {
      var d = "", prev = null;
      pts.forEach(function (p) {
        var ok = isNum(p[s.key]) && p.status !== "Offline";
        if (!ok) { prev = null; return; }
        d += (prev === null || p.t - prev > gap ? "M" : "L") + X(p.t).toFixed(1) + "," + Y(p[s.key]).toFixed(1);
        prev = p.t;
      });
      if (d) svg.appendChild(svgEl("path", { d: d, "class": "line s" + s.cls }));
    });
    if (!pts.length) {
      var e = svgEl("text", { x: m.l + iw / 2, y: m.t + ih / 2, "text-anchor": "middle" });
      e.textContent = state.series ? "No readings in this period" : "Loading…";
      svg.appendChild(e);
    }
    var cross = svgEl("line", { y1: m.t, y2: m.t + ih, "class": "crosshair", visibility: "hidden" });
    svg.appendChild(cross);
    var dots = series.map(function (s) {
      var c = svgEl("circle", { r: 4, "class": "dot" + s.cls, visibility: "hidden" });
      svg.appendChild(c);
      return c;
    });
    var hit = svgEl("rect", { x: m.l, y: 0, width: iw, height: H, fill: "transparent" });
    svg.appendChild(hit);
    function nearest(cx) {
      var tv = start + (cx - m.l) / iw * (end - start), best = null, bd = Infinity;
      for (var i = 0; i < pts.length; i++) {
        var dd = Math.abs(pts[i].t - tv);
        if (dd < bd) { bd = dd; best = pts[i]; }
      }
      return best && bd < gap ? best : null;
    }
    hit.addEventListener("mousemove", function (ev) {
      var r = svg.getBoundingClientRect(), cx = (ev.clientX - r.left) * W / r.width;
      var p = nearest(cx);
      if (!p) { hideTip(); cross.setAttribute("visibility", "hidden"); dots.forEach(function (d) { d.setAttribute("visibility", "hidden"); }); return; }
      cross.setAttribute("x1", X(p.t)); cross.setAttribute("x2", X(p.t)); cross.setAttribute("visibility", "visible");
      var html = "<b>" + esc(dateTime(new Date(p.t))) + "</b>";
      series.forEach(function (s, i) {
        var v = p[s.key], ok = isNum(v) && p.status !== "Offline";
        dots[i].setAttribute("visibility", ok ? "visible" : "hidden");
        if (ok) { dots[i].setAttribute("cx", X(p.t)); dots[i].setAttribute("cy", Y(v)); }
        html += '<div class="row"><span>' + s.label + "</span><span>" + (ok ? plain(v, s.nd, s.unit) : "–") + "</span></div>";
      });
      html += '<div class="row"><span>Status</span><span>' + esc(p.status) + "</span></div>";
      showTip(html, ev.clientX, ev.clientY);
    });
    hit.addEventListener("mouseleave", function () {
      hideTip(); cross.setAttribute("visibility", "hidden");
      dots.forEach(function (d) { d.setAttribute("visibility", "hidden"); });
    });
    el.replaceChildren(svg);
  }

  function statusStrip(el, pts, start, end, gap) {
    var W = Math.max(280, el.clientWidth || 600), H = 34, m = { l: 40, r: 10 };
    var iw = W - m.l - m.r;
    var X = function (v) { return m.l + (v - start) / (end - start) * iw; };
    var svg = svgEl("svg", { viewBox: "0 0 " + W + " " + H, height: H, role: "img", "aria-label": "Connection status over time" });
    svg.appendChild(svgEl("rect", { x: m.l, y: 4, width: iw, height: 14, rx: 4, "class": "fill-none" }));
    var segs = [];
    pts.forEach(function (p, i) {
      var next = pts[i + 1], to = next && next.t - p.t <= gap ? next.t : Math.min(p.t + gap / 3, end);
      var last = segs[segs.length - 1];
      if (last && last.status === p.status && Math.abs(last.to - p.t) < 1) last.to = to;
      else segs.push({ from: p.t, to: to, status: p.status });
    });
    segs.forEach(function (s) {
      var x1 = X(Math.max(s.from, start)), x2 = X(Math.min(s.to, end));
      var r = svgEl("rect", { x: x1, y: 4, width: Math.max(1.5, x2 - x1), height: 14, "class": "fill-" + (STATUS[s.status] || STATUS.New).cls });
      r.addEventListener("mousemove", function (ev) {
        showTip("<b>" + esc(s.status) + "</b><div>" + esc(dateTime(new Date(s.from))) + " – " + esc(timeOf(new Date(s.to))) +
          "</div><div>" + dur((s.to - s.from) / 60000) + "</div>", ev.clientX, ev.clientY);
      });
      r.addEventListener("mouseleave", hideTip);
      svg.appendChild(r);
    });
    var tt = timeTicks(start, end, iw);
    tt.ticks.forEach(function (v) {
      var tx = svgEl("text", { x: X(v), y: H - 2, "text-anchor": "middle" });
      tx.textContent = tickLabel(v, tt.step);
      svg.appendChild(tx);
    });
    el.replaceChildren(svg);
  }

  // ------------------------------------------------------------ map
  // Web Mercator, like street maps, so OpenStreetMap tiles line up: x = longitude,
  // y = -mercator(latitude), both in degree-like units. A view is the visible box;
  // state.view null means "fit the terminals".
  var RAD = Math.PI / 180;
  function mercY(lat) { lat = Math.max(-85, Math.min(85, lat)); return Math.log(Math.tan(Math.PI / 4 + lat * RAD / 2)) / RAD; }
  function invLat(y) { return (2 * Math.atan(Math.exp(-y * RAD)) - Math.PI / 2) / RAD; }
  function autoView(ts, W, H) {
    var lat0, lat1, lon0, lon1;
    if (ts.length) {
      lat0 = Math.min.apply(null, ts.map(function (x) { return x.lat; }));
      lat1 = Math.max.apply(null, ts.map(function (x) { return x.lat; }));
      lon0 = Math.min.apply(null, ts.map(function (x) { return x.lon; }));
      lon1 = Math.max.apply(null, ts.map(function (x) { return x.lon; }));
    } else { lat0 = -55; lat1 = 75; lon0 = -170; lon1 = 180; }
    var y0 = -mercY(lat1), y1 = -mercY(lat0);
    var minSpan = 10, spanX = Math.max(lon1 - lon0, minSpan) * 1.8, spanY = Math.max(y1 - y0, minSpan * 0.6) * 1.8;
    if (spanX / spanY < W / H) spanX = spanY * W / H;
    return { cx: (lon0 + lon1) / 2, cy: (y0 + y1) / 2, spanX: Math.min(spanX, 400) };
  }
  function mapView(ts, W, H) {
    var v = state.view || autoView(ts, W, H);
    var spanY = v.spanX * H / W;
    return { cx: v.cx, cy: v.cy, spanX: v.spanX, spanY: spanY, x0: v.cx - v.spanX / 2, y0: v.cy - spanY / 2 };
  }
  function zoomMap(factor, px, py) {  // px, py: the point to keep still, 0..1 across the map
    var el = $("map"), W = el.clientWidth || 600, H = el.clientHeight || 375;
    var v = mapView(located(), W, H);
    px = px == null ? 0.5 : px; py = py == null ? 0.5 : py;
    var fx = v.x0 + px * v.spanX, fy = v.y0 + py * v.spanY;
    var spanX = Math.min(400, Math.max(0.002, v.spanX * factor)), spanY = spanX * H / W;
    state.view = { spanX: spanX, cx: fx - (px - 0.5) * spanX, cy: fy - (py - 0.5) * spanY };
    renderMap();
  }
  function centerMap(lat, lon, spanDeg) { state.view = { cx: lon, cy: -mercY(lat), spanX: spanDeg }; }
  function located() { return state.data.terminals.filter(function (x) { return isNum(x.lat) && isNum(x.lon); }); }
  function gridStep(spanDeg, W) {
    var steps = [0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 30], most = Math.max(3, Math.min(8, Math.floor(W / 85)));
    for (var i = 0; i < steps.length; i++) if (spanDeg / steps[i] <= most) return steps[i];
    return 30;
  }
  // OpenStreetMap tiles under the pins. Kept between renders so panning doesn't flicker.
  var TILE_URL = "https://tile.openstreetmap.org/";
  function tileLayer(v, W, H) {
    var box = state.tileBox || (state.tileBox = document.createElement("div"));
    box.className = "tiles";
    var z = Math.max(0, Math.min(19, Math.round(Math.log2(W / v.spanX * 360 / 256)))), n = Math.pow(2, z), u = 360 / n;
    var size = u / v.spanX * W;
    var tx0 = Math.floor((v.x0 + 180) / u), tx1 = Math.floor((v.x0 + v.spanX + 180) / u);
    var ty0 = Math.max(0, Math.floor((v.y0 + 180) / u)), ty1 = Math.min(n - 1, Math.floor((v.y0 + v.spanY + 180) / u));
    if ((tx1 - tx0 + 1) * (ty1 - ty0 + 1) > 80) return box;  // too far out to be useful
    for (var tx = tx0; tx <= tx1; tx++) {
      for (var ty = ty0; ty <= ty1; ty++) {
        var key = z + "/" + (((tx % n) + n) % n) + "/" + ty, img = box.querySelector('img[data-k="' + key + '"]');
        if (!img) {
          img = document.createElement("img");
          img.dataset.k = key; img.alt = ""; img.draggable = false;
          img.referrerPolicy = "strict-origin-when-cross-origin";  // OpenStreetMap asks for a referrer
          img.onerror = function () { this.style.visibility = "hidden"; };
          img.src = TILE_URL + key + ".png";
          box.appendChild(img);
        }
        img.style.left = ((tx * u - 180 - v.x0) / v.spanX * W).toFixed(1) + "px";
        img.style.top = ((ty * u - 180 - v.y0) / v.spanY * H).toFixed(1) + "px";
        img.style.width = img.style.height = Math.ceil(size + 0.5) + "px";
        img.dataset.keep = "1";
      }
    }
    Array.prototype.slice.call(box.children).forEach(function (img) {
      if (img.dataset.keep) delete img.dataset.keep; else box.removeChild(img);
    });
    return box;
  }
  function attribution() {
    var a = document.createElement("div");
    a.className = "attrib";
    a.innerHTML = '© <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a> contributors';
    return a;
  }
  function renderMap() {
    var el = $("map");
    var ts = located();
    var missing = state.data.terminals.length - ts.length;
    $("map-note").textContent = missing ? missing + " without a location" : "";
    if (!state.world) {
      fetch("world.json").then(function (r) { return r.json(); }).then(function (w) { state.world = w; renderMap(); })
        .catch(function () { state.world = { rings: [] }; renderMap(); });
      return;
    }
    var W = el.clientWidth || 600, H = el.clientHeight || 375;
    var v = mapView(ts, W, H);
    var vb = [v.x0, v.y0, v.spanX, v.spanY];
    var svg = svgEl("svg", { viewBox: vb.join(" "), preserveAspectRatio: "xMidYMid slice", "aria-hidden": "true" });
    if (!state.land) {  // projected once; panning and zooming only move the viewBox
      var d = [];
      state.world.rings.forEach(function (r) {
        var parts = [];
        for (var i = 0; i < r.length; i += 2) parts.push((i ? "L" : "M") + r[i].toFixed(3) + "," + (-mercY(r[i + 1])).toFixed(3));
        d.push(parts.join("") + "Z");
      });
      state.land = d.join("");
    }
    svg.appendChild(svgEl("path", { d: state.land, "class": "land" }));
    var over = svgEl("svg", { viewBox: "0 0 " + W + " " + H, role: "img", "aria-label": "Map of terminal locations" });
    var P = function (lon, lat) { return [(lon - vb[0]) / v.spanX * W, (-mercY(lat) - vb[1]) / v.spanY * H]; };
    // lines of latitude and longitude, so a spot can be read off the map when zoomed in
    if (state.view) {
      var lonSpan = v.spanX, step = gridStep(lonSpan, W), nd = step < 0.1 ? 2 : step < 1 ? 1 : 0;
      var lonA = vb[0], latTop = invLat(vb[1]), latBot = invLat(vb[1] + v.spanY);
      for (var lo = Math.ceil(lonA / step) * step; lo < lonA + lonSpan; lo += step) {
        var gx = P(lo, 0)[0];
        over.appendChild(svgEl("line", { x1: gx, x2: gx, y1: 0, y2: H, "class": "grat" }));
        var tl = svgEl("text", { x: gx + 3, y: 12, "class": "grat-label" }); tl.textContent = Math.abs(lo).toFixed(nd) + "°" + (lo < 0 ? "W" : "E");
        over.appendChild(tl);
      }
      for (var la = Math.ceil(latBot / step) * step; la < latTop; la += step) {
        var gy = P(0, la)[1];
        over.appendChild(svgEl("line", { x1: 0, x2: W, y1: gy, y2: gy, "class": "grat" }));
        var tt2 = svgEl("text", { x: 4, y: gy - 3, "class": "grat-label" }); tt2.textContent = Math.abs(la).toFixed(nd) + "°" + (la < 0 ? "S" : "N");
        over.appendChild(tt2);
      }
    }
    // group terminals at the same spot so labels don't overlap
    var spots = {};
    ts.forEach(function (x) {
      var k = x.lat.toFixed(2) + "," + x.lon.toFixed(2);
      (spots[k] = spots[k] || []).push(x);
    });
    Object.keys(spots).forEach(function (k) {
      var g = spots[k], p = P(g[0].lon, g[0].lat);
      g.forEach(function (x, i) {
        var ang = g.length > 1 ? (i / g.length) * 2 * Math.PI : 0, rr = g.length > 1 ? 10 : 0;
        var px = p[0] + Math.cos(ang) * rr, py = p[1] + Math.sin(ang) * rr;
        if (x.terminal_id === state.selected) over.appendChild(svgEl("circle", { cx: px, cy: py, r: 11, "class": "pin-ring" }));
        var c = svgEl("circle", { cx: px, cy: py, r: 7, "class": "pin fill-" + (STATUS[x.status] || STATUS.New).cls, tabindex: state.picking ? -1 : 0 });
        c.addEventListener("mousemove", function (ev) {
          showTip("<b>" + esc(x.name) + "</b><div>" + esc(x.site || "") + "</div><div>" + esc(x.status) +
            (x.status === "Offline" ? "" : " · " + plain(x.latency_ms, 0, " ms")) + "</div><div class=\"muted\">" +
            esc(LOC_SOURCES[x.location_source] || "") + "</div>", ev.clientX, ev.clientY);
        });
        c.addEventListener("mouseleave", hideTip);
        c.addEventListener("click", function () { if (!state.dragged) select(x.terminal_id); });
        over.appendChild(c);
      });
      var lbl = svgEl("text", { x: p[0] + (g.length > 1 ? 22 : 12), y: p[1] + 4, "class": "pin-label" });
      lbl.textContent = g[0].site || g.map(function (x) { return x.name; }).join(", ");
      over.appendChild(lbl);
    });
    if (state.picking && state.draft) {
      var dp = P(state.draft.lon, state.draft.lat);
      over.appendChild(svgEl("path", { d: "M" + dp[0] + "," + (dp[1] - 16) + "v32M" + (dp[0] - 16) + "," + dp[1] + "h32", "class": "draft-cross" }));
      over.appendChild(svgEl("circle", { cx: dp[0], cy: dp[1], r: 6, "class": "draft-pin" }));
    }
    over.style.position = "absolute";
    over.style.inset = "0";
    var nodes = [svg];
    if (state.streets) nodes.push(tileLayer(v, W, H), attribution());
    nodes.push(over);
    var tools = document.createElement("div");
    tools.className = "map-tools";
    tools.innerHTML = '<button type="button" class="btn icon text" data-zoom="streets" aria-pressed="' + state.streets +
      '" title="Street map from OpenStreetMap (needs internet)">Streets</button><button type="button" class="btn icon" data-zoom="in" aria-label="Zoom in" title="Zoom in">+</button>' +
      '<button type="button" class="btn icon" data-zoom="out" aria-label="Zoom out" title="Zoom out">−</button>' +
      (state.view ? '<button type="button" class="btn icon" data-zoom="fit" aria-label="Show all terminals" title="Show all terminals">⤢</button>' : "");
    nodes.push(tools);
    if (state.picking) {
      var x = byId(state.picking), bar = document.createElement("div");
      bar.className = "pick-bar";
      bar.innerHTML = (state.draft
        ? "<span><b>" + esc(x ? x.name : "") + "</b> at <span class=\"num\">" + state.draft.lat.toFixed(5) + ", " + state.draft.lon.toFixed(5) +
          "</span><span class=\"long\">. Click again to adjust</span>.</span><span class=\"pick-btns\"><button type=\"button\" class=\"btn primary\" data-act=\"save-loc\">Save</button>"
        : "<span>Click where <b>" + esc(x ? x.name : "the terminal") + "</b> is<span class=\"long\">. Drag to move, scroll or +/− to zoom in for accuracy</span>.</span><span class=\"pick-btns\">") +
        '<button type="button" class="btn" data-act="cancel-pick">Cancel</button></span>';
      nodes.push(bar);
    } else if (!ts.length) {
      var e = document.createElement("div");
      e.className = "map-empty";
      e.textContent = state.data.terminals.length
        ? "No locations yet. Select a terminal and choose Set on map, add a GPS to the Pi, or turn on location access in the Starlink app."
        : "Terminals appear here once they report a location.";
      nodes.push(e);
    }
    el.classList.toggle("picking", !!state.picking);
    el.replaceChildren.apply(el, nodes);
  }
  // drag to pan; a click without a drag places the pin while picking
  (function () {
    var el = $("map"), start = null;
    el.addEventListener("pointerdown", function (ev) {
      if (ev.button !== 0 || ev.target.closest("button")) return;
      start = { x: ev.clientX, y: ev.clientY, view: null };
      state.dragged = false;
    });
    el.addEventListener("pointermove", function (ev) {
      if (!start) return;
      var dx = ev.clientX - start.x, dy = ev.clientY - start.y;
      if (!state.dragged && Math.abs(dx) + Math.abs(dy) < 5) return;
      if (!state.dragged) {
        state.dragged = true;
        var W = el.clientWidth, H = el.clientHeight, v = mapView(located(), W, H);
        start.view = { cx: v.cx, cy: v.cy, spanX: v.spanX, W: W, H: H };
        el.setPointerCapture(ev.pointerId);
        hideTip();
      }
      var s = start.view, k = s.spanX / s.W;
      state.view = { spanX: s.spanX, cx: s.cx - dx * k, cy: s.cy - dy * k };
      if (!start.raf) start.raf = requestAnimationFrame(function () { if (start) start.raf = 0; renderMap(); });
    });
    function end(ev) {
      if (!start) return;
      var wasDrag = state.dragged;
      start = null;
      if (wasDrag || !state.picking || ev.type !== "pointerup" || ev.target.closest("button")) return;
      var r = el.getBoundingClientRect(), v = mapView(located(), r.width, r.height);
      var lon = v.x0 + (ev.clientX - r.left) / r.width * v.spanX;
      var lat = invLat(v.y0 + (ev.clientY - r.top) / r.height * v.spanY);
      lon = ((lon + 540) % 360) - 180;
      if (lat < -85 || lat > 85) return;
      state.draft = { lat: lat, lon: lon };
      state.draftText = lat.toFixed(5) + ", " + lon.toFixed(5);
      state.locMsg = "";
      renderMap();
      renderDetail();
    }
    el.addEventListener("pointerup", end);
    el.addEventListener("pointercancel", end);
    el.addEventListener("wheel", function (ev) {
      if (!state.picking && !state.view) return;  // leave page scrolling alone until the map is in use
      ev.preventDefault();
      var r = el.getBoundingClientRect();
      zoomMap(ev.deltaY > 0 ? 1.25 : 0.8, (ev.clientX - r.left) / r.width, (ev.clientY - r.top) / r.height);
    }, { passive: false });
  })();

  // ------------------------------------------------------------ heatmap
  function renderHeatmap() {
    var el = $("heatmap");
    var ts = sorted(state.data.terminals);
    var hours = [], byKey = {};
    state.data.hourly.forEach(function (h) { byKey[h.terminal_id + "|" + h.hour] = h; });
    var now = new Date(); now.setUTCMinutes(0, 0, 0);
    for (var i = 23; i >= 0; i--) hours.push(new Date(now.getTime() - i * 3600000));
    var key = function (d) { return d.toISOString().replace(".000Z", "Z"); };
    var W = Math.max(300, el.clientWidth || 600), labelW = W < 480 ? 96 : 140, rowH = 30, top = 4;
    var cw = (W - labelW - 4) / 24, H = top + ts.length * rowH + 22;
    var svg = svgEl("svg", { viewBox: "0 0 " + W + " " + H, height: H, role: "img", "aria-label": "Hourly connection status for each terminal over the last 24 hours" });
    ts.forEach(function (x, r) {
      var y = top + r * rowH;
      var lb = svgEl("text", { x: 0, y: y + rowH / 2 + 4, "class": "rowlabel" + (x.terminal_id === state.selected ? " sel" : "") });
      var maxc = labelW < 120 ? 12 : 20, label = x.name + (x.site ? " · " : "");
      lb.textContent = label.length > maxc ? label.slice(0, maxc - 1) + "…" : label;
      if (x.site && label.length <= maxc) {
        var sp = svgEl("tspan", { "class": "rowsite" });
        sp.textContent = x.site.length > maxc - label.length + 2 ? x.site.slice(0, Math.max(1, maxc - label.length)) + "…" : x.site;
        lb.appendChild(sp);
      }
      svg.appendChild(lb);
      hours.forEach(function (h, c) {
        var rec = byKey[x.terminal_id + "|" + key(h)];
        var cls = rec ? (STATUS[rec.state] || STATUS.New).cls : "none";
        var cell = svgEl("rect", { x: labelW + c * cw + 1, y: y + 2, width: Math.max(1, cw - 2), height: rowH - 4, rx: 3, "class": "cell fill-" + cls });
        cell.addEventListener("mousemove", function (ev) {
          var h2 = new Date(h.getTime() + 3600000);
          showTip("<b>" + esc(x.name) + "</b><div>" + esc(timeOf(h)) + "–" + esc(timeOf(h2)) + "</div><div>" +
            (rec ? esc(rec.state) + (rec.latency_ms != null ? " · " + plain(rec.latency_ms, 0, " ms") : "") +
              (rec.downlink_mbps != null ? " · " + plain(rec.downlink_mbps, 1, " Mbps") : "") : "No data") + "</div>", ev.clientX, ev.clientY);
        });
        cell.addEventListener("mouseleave", hideTip);
        cell.addEventListener("click", function () { select(x.terminal_id); });
        svg.appendChild(cell);
      });
    });
    [0, 6, 12, 18, 23].forEach(function (c) {
      var tx = svgEl("text", { x: labelW + c * cw + cw / 2, y: H - 4, "text-anchor": "middle" });
      tx.textContent = c === 23 ? "now" : timeOf(hours[c]);
      svg.appendChild(tx);
    });
    if (!ts.length) {
      el.innerHTML = '<p class="muted empty">No history yet.</p>';
    } else {
      el.replaceChildren(svg);
    }
    $("heat-legend").innerHTML = legendStatus();
  }

  // ------------------------------------------------------------ outages & events
  function renderOutages() {
    var os = state.data.outages.slice().sort(function (a, b) { return a.start < b.start ? 1 : -1; });
    if (!os.length) { $("outages").innerHTML = '<p class="muted empty">No outages in the last 24 hours.</p>'; return; }
    $("outages").innerHTML = "<table><thead><tr><th>Terminal</th><th>Started</th><th class=\"num\">Length</th><th>Cause</th></tr></thead><tbody>" +
      os.map(function (o) {
        return "<tr><td>" + esc(o.name || o.terminal_id) + '<div class="muted small">' + esc(o.site || "") + "</div></td><td>" +
          esc(dateTime(t(o.start))) + '</td><td class="num">' + (o.ongoing === "yes" ? '<span class="st">' + glyph("Offline") + "Ongoing, " + dur(o.duration_min) + "</span>" : dur(o.duration_min)) +
          "</td><td>" + esc(o.cause || "–") + "</td></tr>";
      }).join("") + "</tbody></table>";
  }
  function renderEvents() {
    var ev = state.data.events.slice(0, 200);
    if (!ev.length) { $("events").innerHTML = '<li class="muted">Nothing yet.</li>'; return; }
    var sev = { critical: "Offline", warning: "Degraded", info: "Online" };
    $("events").innerHTML = ev.map(function (e) {
      return "<li>" + glyph(sev[e.severity] || "New") + '<div><div class="what">' + esc(e.kind) + " · " + esc(e.name || e.terminal_id) +
        '</div><div class="muted small">' + esc(e.detail || "") + (e.site ? " · " + esc(e.site) : "") + '</div></div><div class="when" title="' +
        esc(dateTime(t(e.time))) + '">' + esc(timeOf(t(e.time))) + "</div></li>";
    }).join("");
  }

  // ------------------------------------------------------------ admin page
  var admin = { data: null, timer: null, failing: false, tokenMsg: "", notifyDirty: false, notifyMsg: "" };
  var BUSY = { checking: 1, installing: 1 };
  function vkey(v) { return (String(v || "").match(/\d+/g) || []).map(Number); }
  function vcmp(a, b) {
    var x = vkey(a), y = vkey(b);
    for (var i = 0; i < Math.max(x.length, y.length); i++) { var d = (x[i] || 0) - (y[i] || 0); if (d) return d; }
    return 0;
  }
  function adminMode() { return location.hash === "#admin"; }
  function route() {
    var on = adminMode();
    document.body.classList.toggle("admin-mode", on);
    $("admin").hidden = !on;
    $("admin-link").setAttribute("aria-current", on ? "page" : "false");
    clearTimeout(admin.timer);
    if (on) { loadAdmin(); window.scrollTo(0, 0); }
    else if (state.data) { renderMap(); renderCharts(); renderHeatmap(); }
  }
  function adminBusy() {
    var u = admin.data && admin.data.update;
    return !!(u && (BUSY[u.state] || u.request_pending));
  }
  function loadAdmin() {
    clearTimeout(admin.timer);
    return fetch("ui/admin.json", { cache: "no-store", credentials: "same-origin" })
      .then(function (r) { if (!r.ok) throw new Error("The receiver answered " + r.status + "."); return r.json(); })
      .then(function (d) { admin.data = d; admin.failing = false; renderAdmin(); })
      .catch(function (e) { admin.failing = String(e.message || e); renderAdmin(); })
      .then(function () {
        if (!adminMode()) return;
        // poll quickly while an update runs; the dashboard itself restarts during an install
        admin.timer = setTimeout(loadAdmin, adminBusy() || admin.failing ? 3000 : 30000);
      });
  }
  function adminPost(body) {
    return fetch("ui/admin", {
      method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body)
    }).then(function (r) {
      if (!r.ok) return r.text().then(function (t) { throw new Error(t.trim() || "The receiver answered " + r.status); });
      if (admin.data) admin.data.update.request_pending = true;
      renderAdmin();
      setTimeout(loadAdmin, 1000);
    });
  }
  function kv(rows) {
    return '<dl class="kv">' + rows.filter(function (r) { return r && r[1] != null && r[1] !== ""; }).map(function (r) {
      return "<dt>" + r[0] + "</dt><dd>" + r[1] + "</dd>";
    }).join("") + "</dl>";
  }
  function relDate(s) { return s ? esc(dateTime(t(s))) + ' <span class="muted">(' + esc(ago(s)) + ")</span>" : ""; }
  function updatePill(u) {
    if (u.request_pending && !BUSY[u.state]) return '<span class="pill">' + glyph("New") + "Starting…</span>";
    if (u.state === "installing") return '<span class="pill">' + glyph("Degraded") + "Installing</span>";
    if (u.state === "checking") return '<span class="pill">' + glyph("New") + "Checking</span>";
    if (u.state === "error" || u.state === "missing") return '<span class="pill">' + glyph("Offline") + (u.state === "missing" ? "Not set up" : "Problem") + "</span>";
    if (u.update_available) return '<span class="pill">' + glyph("Degraded") + "Update available</span>";
    return '<span class="pill">' + glyph("Online") + "Up to date</span>";
  }
  function renderAdmin() {
    if (!adminMode()) return;
    var d = admin.data;
    if (!d) {
      $("adm-software").innerHTML = '<p class="muted">' + (admin.failing ? esc(admin.failing) : "Loading…") + "</p>";
      return;
    }
    renderNotify();
    var u = d.update || {}, rel = u.latest || null, busy = adminBusy();
    var focused = document.activeElement && document.activeElement.id === "gh-token";
    var banner = admin.failing
      ? '<div class="cause">' + (u.state === "installing" ? "The dashboard is restarting as part of the update. This page reconnects by itself." : "Can’t reach the receiver: " + esc(admin.failing)) + "</div>" : "";
    var buttons = '<div class="adm-actions"><button type="button" class="btn" data-adm="check"' + (busy || u.state === "missing" ? " disabled" : "") + ">Check for updates</button>" +
      (u.update_available && rel ? '<button type="button" class="btn primary" data-adm="install"' + (busy ? " disabled" : "") + ">Install " + esc(rel.tag) + "</button>" : "") + "</div>";
    var log = (u.log || []).slice(-20);
    var showLog = log.length && (u.state === "installing" || u.state === "error" || u.last_result);
    $("adm-software").innerHTML =
      '<div class="card-head"><h2>Software updates</h2>' + updatePill(u) + "</div>" + banner +
      '<p class="adm-msg">' + esc(u.message || "") + "</p>" +
      kv([
        ["Installed", esc(u.installed || (d.system && d.system.receiver_version ? "v" + d.system.receiver_version : "unknown"))],
        ["Latest release", rel ? esc(rel.tag) + (rel.published ? ' <span class="muted">· ' + esc(dateTime(t(rel.published))) + "</span>" : "") : ""],
        ["Last checked", relDate(u.checked_at)],
        ["Source", u.repo ? '<span class="num">github.com/' + esc(u.repo) + "</span>" + (rel && rel.url ? ' · <a href="' + esc(rel.url) + '" target="_blank" rel="noopener">release page</a>' : "") : ""],
        ["Last update", u.last_result ? esc(u.last_result.tag) + " " + (u.last_result.ok ? "installed" : "failed, rolled back") + ", " + esc(ago(u.last_result.at)) : ""]
      ]) + buttons +
      (rel && rel.notes && u.update_available ? '<details class="notes" open><summary>What’s new in ' + esc(rel.tag) + '</summary><pre>' + esc(rel.notes) + "</pre></details>" : "") +
      (showLog ? '<details class="notes"' + (u.state === "installing" || u.state === "error" ? " open" : "") + '><summary>Update log</summary><pre class="log">' + esc(log.join("\n")) + "</pre></details>" : "") +
      (u.state === "missing" ? "" :
      '<h3 class="adm-h">Settings</h3>' +
      '<label class="check"><input type="checkbox" id="auto-install"' + (u.auto_install ? " checked" : "") + (busy ? " disabled" : "") +
        "> Install new releases automatically</label>" +
      '<p class="small muted">This Pi checks GitHub once a day. Automatic updates install a new release by themselves and roll back if the services don’t come back.</p>' +
      '<h3 class="adm-h">GitHub access</h3>' +
      '<p class="small">' + (u.token_set ? glyph("Online") + " A token is saved on this Pi." : glyph("Degraded") + " No token saved. The repository is private, so this Pi needs one to see releases.") + "</p>" +
      '<div class="loc-row"><input id="gh-token" class="search" type="password" autocomplete="off" spellcheck="false" placeholder="github_pat_…" aria-label="GitHub access token">' +
      '<button type="button" class="btn" data-adm="token"' + (busy ? " disabled" : "") + ">Save token</button>" +
      (u.token_set ? '<button type="button" class="btn" data-adm="token-clear"' + (busy ? " disabled" : "") + ">Remove</button>" : "") + "</div>" +
      (admin.tokenMsg ? '<p class="small loc-msg" role="alert">' + esc(admin.tokenMsg) + "</p>" : "") +
      '<p class="small muted">On github.com: Settings → Developer settings → Fine-grained tokens → Generate new token. Choose only this repository and set Repository permissions → Contents to Read-only. The token is kept on this Pi, readable only by root, and never shown again.</p>');
    if (focused && $("gh-token")) $("gh-token").focus();

    var s = d.system || {}, svc = s.services || {};
    var memUsed = s.mem_total_mb ? Math.round(100 * (1 - s.mem_available_mb / s.mem_total_mb)) : null;
    $("adm-system").innerHTML = '<div class="card-head"><h2>This Pi</h2><span class="muted small num">' + esc(s.hostname || "") + "</span></div>" +
      kv([
        ["Model", esc(s.model || "")], ["System", esc(s.os || "")],
        ["Up for", isNum(s.uptime_s) ? (s.uptime_s >= 172800 ? fmt(s.uptime_s / 86400, 1, "days") : esc(dur(s.uptime_s / 60))) : ""],
        ["CPU temperature", isNum(s.cpu_temp_c) ? (s.cpu_temp_c >= 80 ? glyph("Offline") : s.cpu_temp_c >= 70 ? glyph("Degraded") : "") + fmt(s.cpu_temp_c, 1, "°C") : ""],
        ["Load", s.load ? esc(s.load.join(" · ")) + ' <span class="muted">(' + esc(s.cpus) + " cores)</span>" : ""],
        ["Memory", memUsed != null ? memUsed + "% used of " + fmt(s.mem_total_mb / 1024, 1, "GB") : ""],
        ["SD card", isNum(s.disk_free_gb) ? (s.disk_free_gb < 1 ? glyph("Offline") : "") + fmt(s.disk_free_gb, 1, "GB") + " free of " + fmt(s.disk_total_gb, 0, "GB") + (s.read_only ? " · read-only" : "") : ""]
      ]) +
      '<h3 class="adm-h">Services</h3><ul class="svc">' + Object.keys(svc).map(function (k) {
        var st = svc[k], g = st === "active" ? "Online" : st === "activating" || st === "reloading" ? "Degraded" : "Offline";
        return "<li>" + glyph(g) + '<span class="num">' + esc(k.replace(/\.(service|path|timer)$/, "")) + '</span><span class="muted small">' + esc(st) + "</span></li>";
      }).join("") + "</ul>";

    var latest = rel ? rel.tag : u.installed;
    var agents = d.agents || [];
    var behindPis = agents.filter(function (a) { return a.kind === "pi" && !a.push && a.version && rel && vcmp(a.version, rel.tag) < 0; });
    var pushIcon = { sent: "New", installing: "Degraded", waiting: "Degraded", error: "Offline" };
    var updateCell = function (a) {
      if (a.kind !== "pi") return '<span class="muted small">Connector: updates with this Pi</span>';
      if (a.push) {
        return '<div class="push">' + glyph(pushIcon[a.push.state] || "New") + esc(a.push.text) + "</div>" +
          '<div class="push-actions">' + (a.push.state === "error" && rel ? '<button type="button" class="btn small" data-push="' + esc(a.agent_id) + '">Try again</button>' : "") +
          '<button type="button" class="btn small" data-push-cancel="' + esc(a.agent_id) + '">Cancel</button></div>';
      }
      if (!a.version || !rel) return '<span class="muted">–</span>';
      if (vcmp(a.version, rel.tag) >= 0) return glyph("Online") + "Up to date";
      return '<button type="button" class="btn small" data-push="' + esc(a.agent_id) + '">Update to ' + esc(rel.tag) + "</button>" +
        (a.updater && a.updater.auto_install ? '<div class="muted small">Automatic updates are on: it also updates itself within a day.</div>' : "");
    };
    $("adm-agents").innerHTML = '<div class="card-head"><h2>Field Pis and connectors</h2><span class="muted small">' + agents.length + "</span></div>" +
      (agents.length ? (behindPis.length ? '<div class="adm-actions"><button type="button" class="btn primary" data-push-all="1">Update all field Pis to ' + esc(rel.tag) + " (" + behindPis.length + ")</button></div>" : "") +
        '<table class="tbl"><thead><tr><th>Agent</th><th>Version</th><th>Last reading</th><th>Software update</th></tr></thead><tbody>' + agents.map(function (a) {
        var behind = a.version && latest && vcmp(a.version, latest) < 0;
        return "<tr><td>" + esc(a.agent_id) + '<div class="muted small">' + esc(a.site || "") + " · " + a.terminals + (a.terminals === 1 ? " dish" : " dishes") + "</div></td>" +
          '<td class="ver">' + (a.version ? (behind ? glyph("Degraded") : "") + esc(a.version) : '<span class="muted">unknown</span>') + "</td>" +
          "<td>" + esc(a.last_reading ? ago(a.last_reading) : "–") + "</td><td>" + updateCell(a) + "</td></tr>";
      }).join("") + "</tbody></table>" +
      '<p class="small muted">' + (rel ? "“Update” asks a field Pi to install " + esc(rel.tag) + " the next time it reports in, usually within a minute. " : "Click Check for updates above to see the latest release. ") +
        "Each Pi downloads the release from GitHub itself, so it needs internet access and, while the repository is private, its own GitHub token. " +
        "It checks the download, and rolls back if its services don’t come back. Pis on v0.4.0 or older need one update over SSH (<code>sudo starlink-update install</code>) before they can be updated from here.</p>"
        : '<p class="muted">No agents have reported yet.</p>');
  }
  // ------------------------------------------------------------ admin: email notifications
  function renderNotify() {
    var card = $("adm-notify"), n = admin.data && admin.data.notify;
    card.hidden = !n;
    if (!n) return;
    if (!$("ntf-form")) {
      card.innerHTML = '<div class="card-head"><h2>Email notifications</h2><span id="ntf-pill"></span></div>' +
        '<p class="small muted">Emails the admins, and each terminal’s custodian, when a terminal needs attention: once when a problem starts or gets worse, ' +
        "a reminder while it lasts, and when it clears. Choose per terminal in its details (Emails): incident-only terminals never email for being offline.</p>" +
        '<div id="ntf-form"></div><div id="ntf-log"></div>';
    }
    var s = n.settings;
    $("ntf-pill").innerHTML = '<span class="pill">' + (s.enabled && !n.problem ? glyph("Online") + "On" : glyph("Offline") + (s.enabled ? "Not ready" : "Off")) + "</span>";
    var ae = document.activeElement, inForm = ae && $("ntf-form").contains(ae);
    if (!admin.notifyDirty && !inForm) {
      var chk = function (id, on, label) { return '<label class="check"><input type="checkbox" id="' + id + '"' + (on ? " checked" : "") + "> " + label + "</label>"; };
      var numIn = function (id, v, min, max, label) {
        return '<input id="' + id + '" class="search num-in" type="number" min="' + min + '" max="' + max + '" value="' + esc(v) + '" aria-label="' + esc(label) + '">';
      };
      var txt = function (id, v, label, type, ph) {
        return '<label for="' + id + '" class="small muted">' + label + '</label><input id="' + id + '" class="search" type="' + (type || "text") +
          '" autocomplete="off" spellcheck="false" value="' + esc(v || "") + '"' + (ph ? ' placeholder="' + esc(ph) + '"' : "") + ">";
      };
      var opt = function (v, label) { return '<option value="' + v + '"' + (s.smtp_security === v ? " selected" : "") + ">" + label + "</option>"; };
      $("ntf-form").innerHTML =
        chk("ntf-enabled", s.enabled, "<strong>Send email notifications</strong>") +
        (n.problem ? '<p class="small loc-msg">' + glyph("Degraded") + esc(n.problem) + "</p>" : "") +
        '<div class="ntf-cols"><div>' +
        '<h3 class="adm-h">Who gets them</h3>' +
        '<label for="ntf-admins" class="small muted">Admin emails, one per line</label>' +
        '<textarea id="ntf-admins" class="search" rows="3" spellcheck="false">' + esc((s.admin_emails || []).join("\n")) + "</textarea>" +
        '<p class="small muted">Custodians get emails at the address in each terminal’s custodian details. For texts, a phone’s email-to-text address ' +
        "(for example 5551234567@vtext.com) can go here, but carriers can delay or drop those.</p>" +
        '<h3 class="adm-h">Mail account to send from</h3>' +
        txt("ntf-host", s.smtp_host, "Mail server", "text", "smtp.gmail.com") +
        '<div class="ntf-row"><div><label for="ntf-port" class="small muted">Port</label>' + numIn("ntf-port", s.smtp_port, 1, 65535, "Port") + "</div>" +
        '<div><label for="ntf-sec" class="small muted">Security</label><select id="ntf-sec" class="search sel">' +
        opt("starttls", "STARTTLS (port 587)") + opt("ssl", "SSL/TLS (port 465)") + opt("none", "None (local relay only)") + "</select></div></div>" +
        txt("ntf-user", s.smtp_user, "Sign-in (usually the email address)", "text", "fleet.alerts@gmail.com") +
        txt("ntf-from", s.from_addr, "From address (blank: the sign-in)", "email") +
        '<label for="ntf-pw" class="small muted">Password</label><div class="loc-row"><input id="ntf-pw" class="search" type="password" autocomplete="new-password" placeholder="' +
          (n.password_set ? "A password is saved" : "App password") + '"><button type="button" class="btn" data-ntf="pw">Save password</button>' +
          (n.password_set ? '<button type="button" class="btn" data-ntf="pw-clear">Remove</button>' : "") + "</div>" +
        '<p class="small muted">Gmail: server smtp.gmail.com, port 587, STARTTLS, your Gmail address, and an <em>app password</em> ' +
        "(Google Account → Security → 2-Step Verification → App passwords), not your normal password. The password is kept on this Pi, " +
        "readable only by the dashboard service, and never shown again.</p>" +
        txt("ntf-url", s.dashboard_url, "Dashboard address, for links in emails (optional)", "url", "http://192.168.1.46:8080/") +
        "</div><div>" +
        '<h3 class="adm-h">What to email</h3><table class="tbl ntf-rules"><thead><tr><th>Problem</th><th>Admins</th><th>Custodian</th></tr></thead><tbody>' +
        Object.keys(n.kinds).map(function (k) {
          var r = s.rules[k] || {};
          return "<tr><td>" + esc(n.kinds[k]) + '</td><td><input type="checkbox" id="ntf-r-' + k + '-admin"' + (r.admin ? " checked" : "") + ' aria-label="Admins"></td>' +
            '<td><input type="checkbox" id="ntf-r-' + k + '-custodian"' + (r.custodian ? " checked" : "") + (k === "pi_update_failed" ? " disabled" : "") + ' aria-label="Custodian"></td></tr>';
        }).join("") + "</tbody></table>" +
        '<h3 class="adm-h">When</h3><div class="ntf-when">' +
        "<p>Firmware out of date: warning at " + numIn("ntf-warn", s.firmware_warn_days, 7, 365, "Warning days") + " days, critical at " +
          numIn("ntf-crit", s.firmware_crit_days, 8, 730, "Critical days") + " days behind the fleet’s newest.</p>" +
        "<p>Offline: email after " + numIn("ntf-off", s.offline_minutes, 10, 10080, "Offline minutes") + " minutes (always-on terminals only).</p>" +
        "<p>Remind every " + numIn("ntf-rep", s.repeat_days, 0, 60, "Reminder days") + " days while a problem lasts (0: only once).</p>" +
        "<p>Email custodians between " + numIn("ntf-cs", s.custodian_start, 0, 23, "From hour") + ":00 and " + numIn("ntf-ce", s.custodian_end, 1, 24, "To hour") +
          ":00, this Pi’s time.</p>" +
        chk("ntf-resolved", s.resolved, "Email the admins when a problem clears") +
        '<label class="check"><input type="checkbox" id="ntf-sum"' + (s.daily_summary ? " checked" : "") + "> Daily summary at&nbsp;" +
          numIn("ntf-sumh", s.summary_hour, 0, 23, "Summary hour") + ":00, when something needs attention</label>" +
        "</div></div></div>" +
        '<div class="adm-actions"><button type="button" class="btn primary" data-ntf="save">Save</button>' +
        '<button type="button" class="btn" data-ntf="test">Send test email</button></div>' +
        '<p class="small ' + (admin.notifyOk ? "ok-msg" : "loc-msg") + '" id="ntf-msg" role="status">' + esc(admin.notifyMsg || "") + "</p>";
    }
    var log = (n.log || []).slice(0, 10);
    $("ntf-log").innerHTML = log.length ? '<details class="notes"><summary>Recent emails (' + n.open_notices + " problem" + (n.open_notices === 1 ? "" : "s") +
      ' open)</summary><table class="tbl"><thead><tr><th>When</th><th>To</th><th>Subject</th></tr></thead><tbody>' + log.map(function (l) {
        return "<tr><td>" + esc(ago(l.ts)) + "</td><td>" + esc(l.role) + '<div class="muted small">' + esc(l.recipients) + "</div></td><td>" +
          (l.ok ? "" : glyph("Offline")) + esc(l.subject) + (l.ok ? "" : '<div class="small loc-msg">Not sent: ' + esc(l.error || "") + "</div>") + "</td></tr>";
      }).join("") + "</tbody></table></details>" : "";
  }
  function notifySettings() {
    var v = function (id) { return $(id).value; }, n = function (id) { return Number($(id).value); };
    var rules = {};
    Object.keys(admin.data.notify.kinds).forEach(function (k) {
      rules[k] = { admin: $("ntf-r-" + k + "-admin").checked, custodian: $("ntf-r-" + k + "-custodian").checked };
    });
    return { enabled: $("ntf-enabled").checked, admin_emails: v("ntf-admins"), smtp_host: v("ntf-host").trim(), smtp_port: n("ntf-port"),
      smtp_security: v("ntf-sec"), smtp_user: v("ntf-user").trim(), from_addr: v("ntf-from").trim(), dashboard_url: v("ntf-url").trim(),
      rules: rules, resolved: $("ntf-resolved").checked, firmware_warn_days: n("ntf-warn"), firmware_crit_days: n("ntf-crit"),
      offline_minutes: n("ntf-off"), repeat_days: n("ntf-rep"), daily_summary: $("ntf-sum").checked, summary_hour: n("ntf-sumh"),
      custodian_start: n("ntf-cs"), custodian_end: n("ntf-ce") };
  }
  function notifyPost(body) {
    return fetch("ui/notify", {
      method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body)
    }).then(function (r) {
      return r.text().then(function (t) {
        if (!r.ok) throw new Error(t.trim() || "The receiver answered " + r.status);
        return JSON.parse(t);
      });
    });
  }
  function notifyDone(msg) {
    return function (d) {
      admin.notifyDirty = false;
      if (d && d.notify) admin.data.notify = d.notify;
      admin.notifyMsg = typeof msg === "function" ? msg(admin.data.notify) : msg;
      admin.notifyOk = true;
      if (document.activeElement && $("ntf-form").contains(document.activeElement)) document.activeElement.blur();
      renderNotify();
    };
  }
  function notifyFail(e) {
    admin.notifyMsg = "Not done: " + (e.message || e);
    admin.notifyOk = false;
    var m = $("ntf-msg");
    if (m) { m.textContent = admin.notifyMsg; m.className = "small loc-msg"; }
  }
  document.addEventListener("input", function (ev) { if (ev.target.closest && ev.target.closest("#ntf-form") && ev.target.id !== "ntf-pw") admin.notifyDirty = true; });
  document.addEventListener("change", function (ev) { if (ev.target.closest && ev.target.closest("#ntf-form") && ev.target.id !== "ntf-pw") admin.notifyDirty = true; });
  document.addEventListener("click", function (ev) {
    var b = ev.target.closest("button[data-ntf]");
    if (!b) return;
    var act = b.dataset.ntf, msg = $("ntf-msg");
    if (act === "save") {
      notifyPost({ action: "settings", settings: notifySettings() }).then(notifyDone("Saved.")).catch(notifyFail);
    } else if (act === "test") {
      if (msg) { msg.textContent = "Sending…"; msg.className = "small ok-msg"; }
      var first = admin.notifyDirty ? notifyPost({ action: "settings", settings: notifySettings() }) : Promise.resolve(null);
      first.then(function () { return notifyPost({ action: "test" }); })
        .then(notifyDone(function (n) { return "Test email sent to " + n.settings.admin_emails.join(", ") + ". Check the inbox, and the spam folder."; }))
        .then(loadAdmin).catch(function (e) { notifyFail(e); loadAdmin(); });
    } else if (act === "pw" || act === "pw-clear") {
      var pw = act === "pw" ? $("ntf-pw").value : "";
      if (act === "pw" && !pw) { notifyFail("type the password first"); return; }
      if (act === "pw-clear" && !window.confirm("Remove the mail password from this Pi? Emails stop until you add one again.")) return;
      notifyPost({ action: "password", password: pw }).then(notifyDone(pw ? "Password saved." : "Password removed.")).catch(notifyFail);
    }
  });

  function pushUpdate(body) {
    return fetch("ui/push-update", {
      method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body)
    }).then(function (r) {
      if (!r.ok) return r.text().then(function (t) { throw new Error(t.trim() || "The receiver answered " + r.status); });
      return r.json();
    }).then(function () { return loadAdmin(); });
  }
  document.addEventListener("click", function (ev) {
    var b = ev.target.closest("button[data-adm]");
    if (!b) return;
    var u = (admin.data && admin.data.update) || {};
    var fail = function (e) { window.alert("Not sent: " + (e.message || e)); loadAdmin(); };
    if (b.dataset.adm === "check") adminPost({ action: "check" }).catch(fail);
    else if (b.dataset.adm === "install") {
      var tag = u.latest && u.latest.tag;
      if (tag && window.confirm("Install " + tag + " on this Pi?\n\nThe dashboard and agent restart during the update, usually for under a minute. If they don’t come back healthy, the previous version is restored.")) {
        adminPost({ action: "install", tag: tag }).catch(fail);
      }
    } else if (b.dataset.adm === "token") {
      var v = $("gh-token").value.trim();
      if (!/^[A-Za-z0-9_\-]{20,255}$/.test(v)) { admin.tokenMsg = "Paste the whole token. It starts with github_pat_ or ghp_."; renderAdmin(); return; }
      admin.tokenMsg = "";
      adminPost({ action: "token", token: v }).catch(fail);
    } else if (b.dataset.adm === "token-clear") {
      if (window.confirm("Remove the GitHub token from this Pi? It won’t see new releases until you add one again.")) adminPost({ action: "token", token: "" }).catch(fail);
    }
  });
  document.addEventListener("click", function (ev) {
    var b = ev.target.closest("button[data-push],button[data-push-all],button[data-push-cancel]");
    if (!b) return;
    var rel = admin.data && admin.data.update && admin.data.update.latest;
    var fail = function (e) { window.alert("Not sent: " + (e.message || e)); loadAdmin(); };
    var note = "\n\nIt installs the next time it reports in, usually within a minute. Its agent restarts for under a minute. If it doesn’t come back healthy, the previous version is restored.";
    if (b.dataset.pushCancel) {
      pushUpdate({ agents: [b.dataset.pushCancel], cancel: true }).catch(fail);
    } else if (b.dataset.pushAll) {
      if (rel && window.confirm("Update every field Pi that’s behind to " + rel.tag + "?" + note)) pushUpdate({ agents: "all" }).catch(fail);
    } else if (rel && window.confirm("Update " + b.dataset.push + " to " + rel.tag + "?" + note)) {
      b.disabled = true;
      pushUpdate({ agents: [b.dataset.push] }).catch(fail);
    }
  });
  document.addEventListener("change", function (ev) {
    if (ev.target.id === "auto-install") {
      adminPost({ action: "settings", auto_install: ev.target.checked }).catch(function (e) { window.alert("Not saved: " + (e.message || e)); loadAdmin(); });
    }
  });
  window.addEventListener("hashchange", route);

  // ------------------------------------------------------------ interaction
  function select(id) {
    if (id === state.selected) return;
    if (state.picking) { state.picking = null; state.draft = null; state.draftText = ""; state.locMsg = ""; }
    if (state.custEdit) { state.custEdit = null; state.custDraft = null; state.custMsg = ""; }
    state.selected = id;
    state.series = null;
    renderList();
    renderDetail();
    renderMap();
    renderHeatmap();
    loadSeries();
  }
  document.addEventListener("click", function (ev) {
    var b = ev.target.closest("button");
    if (!b) return;
    if (b.dataset.f) { state.filter = b.dataset.f; renderFilters(); renderList(); }
    else if (b.dataset.id) select(b.dataset.id);
    else if (b.dataset.h) { state.hours = +b.dataset.h; state.series = null; renderDetail(); loadSeries(); }
    else if (b.id === "refresh") load();
    else if (b.dataset.zoom === "in") zoomMap(0.5);
    else if (b.dataset.zoom === "out") zoomMap(2);
    else if (b.dataset.zoom === "fit") { state.view = null; renderMap(); }
    else if (b.dataset.zoom === "streets") {
      state.streets = !state.streets;
      try { localStorage.setItem("streets", state.streets ? "on" : "off"); } catch (e) { /* private mode */ }
      renderMap();
    }
    else if (b.dataset.act === "pick") startPick();
    else if (b.dataset.act === "cancel-pick") stopPick();
    else if (b.dataset.act === "save-loc") saveLocation();
    else if (b.dataset.act === "unpin") removePin();
    else if (b.dataset.act === "edit-cust") editCustodian();
    else if (b.dataset.act === "cancel-cust") stopCustodian();
    else if (b.dataset.act === "save-cust") saveCustodian(false);
    else if (b.dataset.act === "clear-cust") saveCustodian(true);
    else if (b.dataset.act === "msg-cust") {
      var mx = byId(state.selected);
      if (mx) showText("Message for the custodian", custodianMessage(mx),
        "Edit it as you like, then copy it into a text or email" + (mx.custodian_name ? " to " + mx.custodian_name : "") + ".");
    }
    else if (b.id === "sitrep") showText("SITREP: Starlink fleet status", sitrep(), "A plain-text summary for a briefing, email or log. Edit it as you like.");
    else if (b.id === "textdlg-copy") copyText();
    else if (b.id === "textdlg-close") { var dl = $("textdlg"); if (dl.close) dl.close(); else dl.removeAttribute("open"); }
  });
  document.addEventListener("input", function (ev) {
    var cm = /^cust-(name|phone|email|notes)$/.exec(ev.target.id);
    if (cm && state.custDraft) { state.custDraft[cm[1]] = ev.target.value; return; }
    if (ev.target.id !== "loc-input") return;
    state.draftText = ev.target.value;
    var p = parseCoords(state.draftText);
    if (p) {  // show typed coordinates on the map as well
      state.draft = p;
      var el = $("map"), v = mapView(located(), el.clientWidth || 600, el.clientHeight || 375);
      var x = p.lon, y = -mercY(p.lat);
      if (x < v.x0 || x > v.x0 + v.spanX || y < v.y0 || y > v.y0 + v.spanY) centerMap(p.lat, p.lon, 4);
      renderMap();
    }
  });
  document.addEventListener("keydown", function (ev) {
    if (ev.target.id === "loc-input" && ev.key === "Enter") { ev.preventDefault(); saveLocation(); }
    if (/^cust-(name|phone|email)$/.test(ev.target.id) && ev.key === "Enter") { ev.preventDefault(); saveCustodian(false); }
  });
  document.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape" && state.picking) { stopPick(); return; }
    if (ev.key === "Escape" && state.custEdit && /^cust-/.test(ev.target.id || "")) { stopCustodian(); return; }
    if (ev.key === "Escape") { hideTip(); var m = document.querySelector("details.menu[open]"); if (m) m.open = false; }
    if ((ev.key === "Enter" || ev.key === " ") && ev.target.classList && ev.target.classList.contains("pin")) ev.target.dispatchEvent(new MouseEvent("click"));
  });
  $("search").addEventListener("input", function (ev) { state.query = ev.target.value; renderList(); });
  var rt;
  window.addEventListener("resize", function () {
    clearTimeout(rt);
    rt = setTimeout(function () { if (state.data) { renderCharts(); renderMap(); renderHeatmap(); } }, 150);
  });
  setInterval(function () { if (!document.hidden) load(); }, REFRESH_MS);
  setInterval(freshness, 10000);
  document.addEventListener("visibilitychange", function () { if (!document.hidden) { load(); if (adminMode()) loadAdmin(); } });
  load();
  route();
})();
