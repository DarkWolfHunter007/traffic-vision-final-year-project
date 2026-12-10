/* Shared helpers for the Pattom editor pages. */
(function () {
  const P = (window.Pattom = {});
  P.$ = (s, r = document) => r.querySelector(s);
  P.$$ = (s, r = document) => Array.from(r.querySelectorAll(s));

  // Theme: follow the system unless the user picked one here.
  try { const t = localStorage.getItem("pattom.theme"); if (t) document.documentElement.dataset.theme = t; } catch (e) {}

  P.api = async function (path, body) {
    const r = await fetch(path, body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.error || ("Server error " + r.status));
    return d;
  };

  // Which video to preselect: the one used last on any page, else the pipeline's converted copy, else a sensible guess.
  P.pickVideo = function (select, videos) {
    let want = null;
    try { want = localStorage.getItem("pattom.lastVideo"); } catch (e) {}
    if (!want || !videos.includes(want)) {
      try {
        const g = JSON.parse(localStorage.getItem("pattom.graph") || "null");
        const out = g && g.nodes && Object.values(g.nodes).find((n) => n.type === "cfr");
        const o = out && out.params && String(out.params.out || "").replace(/\\/g, "/");
        if (o && videos.includes(o)) want = o;
      } catch (e) {}
    }
    if (!want || !videos.includes(want)) want = videos.find((v) => /trial|IMG/.test(v)) || videos[0];
    if (want) select.value = want;
    select.addEventListener("change", () => { try { localStorage.setItem("pattom.lastVideo", select.value); } catch (e) {} });
    return want;
  };
  P.rememberVideo = (v) => { try { localStorage.setItem("pattom.lastVideo", v); } catch (e) {} };

  P.say = function (msg, cls) {
    const s = document.getElementById("status"); if (!s) return;
    s.className = cls || ""; s.textContent = msg;
  };

  P.esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  // The shared top bar. `current` is "pipeline" | "calibrate" | "signals".
  P.topbar = function (current, extraHtml) {
    const link = (id, href, n, label) =>
      `<a href="${href}" ${id === current ? 'aria-current="page"' : ""}><span class="n">${n}</span>${label}</a>`;
    const bar = document.createElement("header");
    bar.className = "topbar";
    bar.innerHTML = `<div class="brand">Traffic Vision<small>Pattom</small></div>
      <nav class="nav" aria-label="Pages">
        ${link("calibrate", "/calibrate", 1, "Calibrate camera")}
        ${link("signals", "/signals", 2, "Signal timings")}
        ${link("pipeline", "/", 3, "Pipeline")}
      </nav>
      <div class="grow"></div>
      <div class="tools">${extraHtml || ""}<button id="themeBtn" class="sm" title="Switch light / dark">Theme</button></div>`;
    document.body.prepend(bar);
    P.$("#themeBtn").onclick = () => {
      const cur = document.documentElement.dataset.theme ||
        (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
      const next = cur === "dark" ? "light" : "dark";
      document.documentElement.dataset.theme = next;
      try { localStorage.setItem("pattom.theme", next); } catch (e) {}
    };
  };
})();
