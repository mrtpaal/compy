"use strict";
(() => {
  const $ = s => document.querySelector(s);
  const files = {};
  let rows = [], results = [], worker = null;

  const KEY_OF = name => /kaardile_kantud_isikud/i.test(name) ? "kaardil"
    : /osanikud/i.test(name) ? "osanikud" : /lihtandmed/i.test(name) ? "lihtandmed" : null;
  const fmtDate = s => (s ? `${s.slice(8, 10)}.${s.slice(5, 7)}.${s.slice(0, 4)}` : "");
  const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

  // ---------------------------------------------------------------- sisend
  async function readText(file) {
    const buf = await file.arrayBuffer();
    try { return new TextDecoder("utf-8", { fatal: true }).decode(buf); }
    catch { return new TextDecoder("windows-1257").decode(buf); }   // Excel (Balti) kodeering
  }
  function setRows(text) {
    rows = parseInput(text);
    const ok = rows.filter(r => !r.viga).length, bad = rows.length - ok;
    $("#list-summary").textContent = rows.length
      ? `${rows.length} rida: ${ok} sobib otsinguks${bad ? `, ${bad} jäetakse vahele (põhjus tulemuses)` : ""}.`
      : "";
    $("#step-list").classList.toggle("done", ok > 0);
    update();
  }
  $("#csv").addEventListener("change", async e => {
    const f = e.target.files[0];
    if (!f) return;
    const t = await readText(f);
    $("#paste").value = t.length > 200000 ? "" : t;
    setRows(t);
  });
  let pt;
  $("#paste").addEventListener("input", () => { clearTimeout(pt); pt = setTimeout(() => setRows($("#paste").value), 250); });

  // ---------------------------------------------------------------- RIK-i failid
  function addZips(list) {
    for (const f of list) {
      const k = KEY_OF(f.name);
      if (k) files[k] = f;
    }
    for (const li of document.querySelectorAll("#files li")) {
      const f = files[li.dataset.key];
      li.classList.toggle("ok", !!f);
      li.querySelector(".st").textContent = f ? `${f.name} · ${Math.round(f.size / 1e6)} MB` : "puudub";
    }
    $("#step-data").classList.toggle("done", !!(files.kaardil && files.osanikud));
    update();
  }
  const drop = $("#drop");
  $("#zips").addEventListener("change", e => addZips(e.target.files));
  ["dragenter", "dragover"].forEach(ev => drop.addEventListener(ev, e => { e.preventDefault(); drop.classList.add("over"); }));
  ["dragleave", "drop"].forEach(ev => drop.addEventListener(ev, e => { e.preventDefault(); drop.classList.remove("over"); }));
  drop.addEventListener("drop", e => addZips(e.dataTransfer.files));
  // ka lehe suvalisse kohta lohistatud failid
  document.addEventListener("dragover", e => e.preventDefault());
  document.addEventListener("drop", e => {
    e.preventDefault();
    const fs = [...e.dataTransfer.files];
    const csv = fs.find(f => /\.(csv|txt)$/i.test(f.name) && !KEY_OF(f.name));
    if (csv) readText(csv).then(setRows);
    addZips(fs.filter(f => /\.zip$/i.test(f.name)));
  });

  function update() {
    const missing = [];
    if (!rows.some(r => !r.viga)) missing.push("isikute nimekiri");
    if (!files.kaardil) missing.push("kaardile kantud isikute fail");
    if (!files.osanikud) missing.push("osanike fail");
    $("#run").disabled = missing.length > 0 || !!worker;
    if (!worker) $("#run-summary").textContent = missing.length ? `Puudu: ${missing.join(", ")}.` :
      (files.lihtandmed ? "" : "Lihtandmete failita jäävad ettevõtete nimed tühjaks (registrikood on alati olemas).");
  }

  // ---------------------------------------------------------------- otsing
  $("#run").addEventListener("click", () => {
    worker = new Worker("isikud-worker.js");
    $("#run").disabled = true;
    $("#progress").hidden = false;
    $("#out").hidden = true;
    $("#run-summary").textContent = "";
    const t0 = performance.now();
    let lastFrac = -1;
    worker.onmessage = ({ data }) => {
      if (data.type === "progress") {
        if (data.label) $("#plabel").textContent = data.label;
        if (data.frac === 0 || data.frac - lastFrac > 0.004 || data.frac === 1) {
          $("#bar").style.width = `${(data.frac * 100).toFixed(1)}%`; lastFrac = data.frac;
        }
      } else if (data.type === "done") {
        results = data.hits;
        finish();
        const found = new Set(results.filter(r => r.staatus === "leitud").map(r => r.rida)).size;
        $("#run-summary").textContent = `Valmis ${Math.round((performance.now() - t0) / 1000)} s: ` +
          `${found} sisendreal ${rows.length}-st leiti seoseid, kokku ${results.filter(r => r.staatus === "leitud").length} seost.`;
        render();
      } else if (data.type === "error") {
        finish();
        $("#run-summary").textContent = `Viga: ${data.message}`;
      }
    };
    worker.onerror = e => { finish(); $("#run-summary").textContent = `Viga: ${e.message}`; };
    worker.postMessage({ files, rows });
  });
  function finish() { worker?.terminate(); worker = null; $("#progress").hidden = true; update(); }

  // ---------------------------------------------------------------- tulemus
  const visible = () => results.filter(r =>
    (!$("#only-active").checked || r.staatus !== "leitud" || r.kehtiv) &&
    (!$("#only-found").checked || r.staatus === "leitud"));
  $("#only-active").addEventListener("change", render);
  $("#only-found").addEventListener("change", render);

  const LIMIT = 3000;
  function render() {
    if (!results.length) return;
    const v = visible();
    $("#out").hidden = false;
    $("#tbody").innerHTML = v.slice(0, LIMIT).map(r => {
      const input = r.nimi || r.isikukood || "";
      const st = r.staatus === "leitud" ? "" : r.staatus === "ei leitud" ? "miss" : "skip";
      return `<tr class="${st}${r.staatus === "leitud" && !r.kehtiv ? " ended" : ""}">
        <td>${r.rida}</td><td>${esc(input)}</td><td>${esc(r.staatus)}${r.alus ? `<br><small>${esc(r.alus)}</small>` : ""}</td>
        <td>${r.isik_nr ? `${r.isik_nr}/${r.isikuid}` : ""}</td>
        <td>${esc(r.leitud)}${r.synniaeg ? `<br><small>${fmtDate(r.synniaeg)} ${esc(r.valisriik)}</small>` : ""}</td>
        <td>${r.kood ? `<a href="./#${r.kood}" target="_blank" rel="noopener">${esc(r.ettevote || r.kood)}</a><br><small>${r.kood}${r.ettevote_staatus ? ` · ${esc(r.ettevote_staatus)}` : ""}</small>` : ""}</td>
        <td>${esc(r.seos)}</td><td>${esc(r.roll)}</td>
        <td>${r.kood ? `${fmtDate(r.algus) || "?"} – ${fmtDate(r.lopp)}` : ""}</td>
        <td>${r.pct !== undefined && r.pct !== "" ? `${esc(String(r.pct).replace(".", ","))} %` : ""}</td>
        <td class="m">${esc(r.markus)}</td></tr>`;
    }).join("");
    $("#more").textContent = v.length > LIMIT ? `Näidatakse ${LIMIT} rida ${v.length}-st – kõik read on allalaetavas CSV-s.` : "";
  }

  $("#dl").addEventListener("click", () => {
    const head = ["sisendi_rida", "sisend_nimi", "sisend_synnikuupaev", "sisend_isikukood", "staatus", "vaste_alus",
      "isikuid_selle_nimega", "isik_nr", "leitud_nimi", "synniaeg_registris", "valisriik", "ettevote_kood",
      "ettevote_nimi", "ettevote_staatus", "seos", "roll", "algus", "lopp", "kehtiv", "osalus_pct",
      "osaluse_suurus", "markus"];
    const cell = v => { v = String(v ?? ""); return /[;"\n\r]/.test(v) ? `"${v.replace(/"/g, '""')}"` : v; };
    const lines = visible().map(r => [r.rida, r.nimi, r.synnikuupaev, r.isikukood, r.staatus, r.alus, r.isikuid,
      r.isik_nr, r.leitud, fmtDate(r.synniaeg), r.valisriik, r.kood, r.ettevote, r.ettevote_staatus, r.seos, r.roll,
      fmtDate(r.algus), fmtDate(r.lopp), r.staatus === "leitud" ? (r.kehtiv ? "jah" : "ei") : "",
      String(r.pct ?? "").replace(".", ","), String(r.suurus ?? "").replace(".", ","), r.markus].map(cell).join(";"));
    const blob = new Blob(["﻿" + [head.join(";"), ...lines].join("\r\n")], { type: "text/csv;charset=utf-8" });
    const a = Object.assign(document.createElement("a"), { href: URL.createObjectURL(blob), download: "isikud_tulemus.csv" });
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 5000);
  });

  update();
})();
