/* Starlink fleet dashboard, served by the receiver. No outside libraries. */
(function () {
  "use strict";

  var REFRESH_MS = 30000;
  var state = {
    data: null, selected: null, filter: "All", query: "", hours: 6,
    series: null, seriesFor: null, lastOk: null, failing: false, world: null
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
  function sorted(ts) {
    return ts.slice().sort(function (a, b) {
      return (ORDER[a.status] - ORDER[b.status]) || String(a.site).localeCompare(b.site) || String(a.name).localeCompare(b.name);
    });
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
      ["lat", "Median latency", lat == null ? "–" : fmt(lat, 0, "ms"), "to the Starlink network"],
      ["down", "Current downlink", fmt(down, down < 10 ? 1 : 0, "Mbps"), "uplink " + plain(up, 1, " Mbps")],
      ["upt", "Uptime, 24 h", upt == null ? "–" : fmt(upt, upt >= 99.95 ? 0 : 1, "%"), "fleet average"]
    ];
    $("kpis").innerHTML = tiles.map(function (k) {
      return '<div class="kpi"><div class="label">' + k[1] + '</div><div class="value">' + k[2] +
        '</div><div class="sub">' + esc(k[3]) + "</div></div>";
    }).join("");
  }

  function renderFilters() {
    var opts = ["All", "Online", "Degraded", "Offline"];
    $("filters").innerHTML = opts.map(function (o) {
      var n = o === "All" ? state.data.terminals.length : countOf(o);
      return '<button type="button" class="chip" data-f="' + o + '" aria-pressed="' + (state.filter === o) + '">' +
        (o === "All" ? "" : glyph(o)) + o + " " + n + "</button>";
    }).join("");
  }

  function visible() {
    var q = state.query.trim().toLowerCase();
    return sorted(state.data.terminals).filter(function (x) {
      if (state.filter !== "All" && x.status !== state.filter) return false;
      if (!q) return true;
      return [x.name, x.site, x.region, x.terminal_id, x.hardware].join(" ").toLowerCase().indexOf(q) >= 0;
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
        '<span class="meta"><span>' + esc(x.site || "–") + "</span>" + meta + "</span></button></li>";
    }).join("");
  }

  function renderDetail() {
    var x = byId(state.selected);
    var el = $("detail");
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
    var stats = [
      ["Latency", off ? "–" : fmt(x.latency_ms, 0, "ms")],
      ["Downlink", off ? "–" : fmt(x.downlink_mbps, 1, "Mbps")],
      ["Uplink", off ? "–" : fmt(x.uplink_mbps, 1, "Mbps")],
      ["Obstruction", off ? "–" : fmt(x.obstruction_pct, 1, "%")],
      ["Uptime, 24 h", fmt(x.uptime_24h_pct, x.uptime_24h_pct >= 99.95 ? 0 : 2, "%")],
      ["Since reboot", isNum(x.hours_since_reboot) ? (x.hours_since_reboot >= 48 ? fmt(x.hours_since_reboot / 24, 1, "days") : fmt(x.hours_since_reboot, 1, "h")) : "–"],
      ["Firmware", '<span class="small">' + esc(x.software_version || "–") + "</span>"],
      ["Update", esc(x.update_state || "–")]
    ];
    var alerts = x.alerts ? x.alerts.split("; ").map(function (a) { return '<span class="pill">' + glyph("Degraded") + esc(a) + "</span>"; }).join("") : "None";
    el.innerHTML =
      '<div class="detail-head"><div><h2>' + esc(x.name) + '</h2><div class="ids">' + esc(x.site || "–") +
      (x.region ? " · " + esc(x.region) : "") + " · " + esc(x.terminal_id) + "</div></div>" + pill(x.status) + "</div>" + cause +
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
      '<dl class="info-list"><dt>Hardware</dt><dd>' + esc(x.hardware || "–") + "</dd><dt>Alerts</dt><dd class=\"alerts\">" + alerts +
      "</dd><dt>Last reading</dt><dd>" + esc(x.last_reading ? dateTime(t(x.last_reading)) + " (" + ago(x.last_reading) + ")" : "–") +
      "</dd><dt>Location</dt><dd>" + (isNum(x.lat) ? plain(x.lat, 3) + ", " + plain(x.lon, 3) : "Not shared (turn on location access in the Starlink app)") +
      "</dd><dt>Agent</dt><dd>" + esc(x.agent_id || "–") + ", every " + esc(x.interval_s) + " s</dd></dl>";
    renderCharts();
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
  function renderMap() {
    var el = $("map");
    var ts = state.data.terminals.filter(function (x) { return isNum(x.lat) && isNum(x.lon); });
    var missing = state.data.terminals.length - ts.length;
    $("map-note").textContent = missing ? missing + " without a location" : "";
    if (!state.world) {
      fetch("world.json").then(function (r) { return r.json(); }).then(function (w) { state.world = w; renderMap(); })
        .catch(function () { state.world = { rings: [] }; renderMap(); });
      return;
    }
    var W = el.clientWidth || 600, H = el.clientHeight || 375;
    var lat0, lat1, lon0, lon1;
    if (ts.length) {
      lat0 = Math.min.apply(null, ts.map(function (x) { return x.lat; }));
      lat1 = Math.max.apply(null, ts.map(function (x) { return x.lat; }));
      lon0 = Math.min.apply(null, ts.map(function (x) { return x.lon; }));
      lon1 = Math.max.apply(null, ts.map(function (x) { return x.lon; }));
    } else { lat0 = -55; lat1 = 75; lon0 = -170; lon1 = 180; }
    var cosc = Math.cos(((lat0 + lat1) / 2) * Math.PI / 180);
    var minSpan = 10, spanX = Math.max((lon1 - lon0) * cosc, minSpan), spanY = Math.max(lat1 - lat0, minSpan * 0.6);
    spanX *= 1.8; spanY *= 1.8;
    if (spanX / spanY < W / H) spanX = spanY * W / H; else spanY = spanX * H / W;
    var cx = (lon0 + lon1) / 2 * cosc, cy = -(lat0 + lat1) / 2;
    var vb = [cx - spanX / 2, cy - spanY / 2, spanX, spanY];
    var svg = svgEl("svg", { viewBox: vb.join(" "), preserveAspectRatio: "xMidYMid slice", "aria-hidden": "true" });
    var d = [];
    state.world.rings.forEach(function (r) {
      var parts = [], inView = false;
      for (var i = 0; i < r.length; i += 2) {
        var px = r[i] * cosc, py = -r[i + 1];
        parts.push((i ? "L" : "M") + px.toFixed(2) + "," + py.toFixed(2));
        if (!inView && px > vb[0] - spanX && px < vb[0] + 2 * spanX && py > vb[1] - spanY && py < vb[1] + 2 * spanY) inView = true;
      }
      if (inView) d.push(parts.join("") + "Z");
    });
    svg.appendChild(svgEl("path", { d: d.join(""), "class": "land" }));
    var over = svgEl("svg", { viewBox: "0 0 " + W + " " + H, role: "img", "aria-label": "Map of terminal locations" });
    var P = function (lon, lat) { return [(lon * cosc - vb[0]) / spanX * W, (-lat - vb[1]) / spanY * H]; };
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
        var c = svgEl("circle", { cx: px, cy: py, r: 7, "class": "pin fill-" + (STATUS[x.status] || STATUS.New).cls, tabindex: 0 });
        c.addEventListener("mousemove", function (ev) {
          showTip("<b>" + esc(x.name) + "</b><div>" + esc(x.site || "") + "</div><div>" + esc(x.status) +
            (x.status === "Offline" ? "" : " · " + plain(x.latency_ms, 0, " ms")) + "</div>", ev.clientX, ev.clientY);
        });
        c.addEventListener("mouseleave", hideTip);
        c.addEventListener("click", function () { select(x.terminal_id); });
        over.appendChild(c);
      });
      var lbl = svgEl("text", { x: p[0] + (g.length > 1 ? 22 : 12), y: p[1] + 4, "class": "pin-label" });
      lbl.textContent = g[0].site || g.map(function (x) { return x.name; }).join(", ");
      over.appendChild(lbl);
    });
    over.style.position = "absolute";
    over.style.inset = "0";
    var nodes = [svg, over];
    if (!ts.length) {
      var e = document.createElement("div");
      e.className = "map-empty";
      e.textContent = state.data.terminals.length
        ? "No locations yet. Turn on location access in the Starlink app (Settings, Advanced) to place terminals on the map."
        : "Terminals appear here once they report a location.";
      nodes.push(e);
    }
    el.replaceChildren.apply(el, nodes);
  }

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

  // ------------------------------------------------------------ interaction
  function select(id) {
    if (id === state.selected) return;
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
  });
  document.addEventListener("keydown", function (ev) {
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
  document.addEventListener("visibilitychange", function () { if (!document.hidden) load(); });
  load();
})();
