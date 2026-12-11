// Web Worker: loeb RIK-i zip-failid voona ja leiab sisendnimekirja isikute seosed.
// Midagi ei saadeta välja – kõik toimub selles brauseris.
"use strict";
importScripts("isikud-lib.js");

const LISTS = { kaardil: ["kaardile_kantud_isikud", "juhtorgan"], osanikud: ["osanikud", "osanik"] };

// ------------------------------------------------------------------ zip
async function zipEntry(blob, ext) {
  const tailStart = Math.max(0, blob.size - 65557);
  const tail = new DataView(await blob.slice(tailStart).arrayBuffer());
  let eocd = -1;
  for (let i = tail.byteLength - 22; i >= 0; i--) if (tail.getUint32(i, true) === 0x06054b50) { eocd = i; break; }
  if (eocd < 0) throw new Error("fail ei ole zip");
  let cdSize = tail.getUint32(eocd + 12, true), cdOff = tail.getUint32(eocd + 16, true);
  if (cdOff === 0xffffffff || cdSize === 0xffffffff) {                     // ZIP64
    const loc = eocd - 20;
    const z64 = Number(tail.getBigUint64(loc + 8, true));
    const zv = new DataView(await blob.slice(z64, z64 + 56).arrayBuffer());
    cdSize = Number(zv.getBigUint64(40, true)); cdOff = Number(zv.getBigUint64(48, true));
  }
  const cd = new DataView(await blob.slice(cdOff, cdOff + cdSize).arrayBuffer());
  const dec = new TextDecoder();
  let best = null;
  for (let p = 0; p + 46 <= cd.byteLength && cd.getUint32(p, true) === 0x02014b50;) {
    const method = cd.getUint16(p + 10, true);
    let comp = cd.getUint32(p + 20, true), size = cd.getUint32(p + 24, true);
    const nl = cd.getUint16(p + 28, true), xl = cd.getUint16(p + 30, true), cl = cd.getUint16(p + 32, true);
    let off = cd.getUint32(p + 42, true);
    const name = dec.decode(new Uint8Array(cd.buffer, p + 46, nl));
    for (let x = p + 46 + nl; x < p + 46 + nl + xl;) {                    // ZIP64 lisaväli
      const id = cd.getUint16(x, true), len = cd.getUint16(x + 2, true);
      if (id === 1) {
        let q = x + 4;
        if (size === 0xffffffff) { size = Number(cd.getBigUint64(q, true)); q += 8; }
        if (comp === 0xffffffff) { comp = Number(cd.getBigUint64(q, true)); q += 8; }
        if (off === 0xffffffff) { off = Number(cd.getBigUint64(q, true)); }
      }
      x += 4 + len;
    }
    if (name.toLowerCase().endsWith(ext) && (!best || size > best.size)) best = { method, comp, size, off, name };
    p += 46 + nl + xl + cl;
  }
  if (!best) throw new Error(`zip-is pole ${ext}-faili`);
  const lh = new DataView(await blob.slice(best.off, best.off + 30).arrayBuffer());
  const start = best.off + 30 + lh.getUint16(26, true) + lh.getUint16(28, true);
  let stream = blob.slice(start, start + best.comp).stream();
  if (best.method === 8) stream = stream.pipeThrough(new DecompressionStream("deflate-raw"));
  else if (best.method !== 0) throw new Error(`zip-i pakkimisviis ${best.method} pole toetatud`);
  return { stream: stream.pipeThrough(new TextDecoderStream()), size: best.size, name: best.name };
}

// ------------------------------------------------------------------ JSON massiivi voog
// Kutsub onObj iga massiivi elemendi (ettevõtte objekti) kohta; kogu faili mällu ei loeta.
async function streamArray(textStream, onObj, onProgress) {
  const reader = textStream.getReader();
  let depth = 0, inStr = false, esc = false, carry = "", seen = 0;
  for (;;) {
    const { value: s, done } = await reader.read();
    if (done) break;
    let seg = depth >= 2 ? 0 : -1;
    for (let i = 0; i < s.length; i++) {
      const c = s.charCodeAt(i);
      if (inStr) {
        if (esc) esc = false;
        else if (c === 92) esc = true;
        else if (c === 34) inStr = false;
        continue;
      }
      if (c === 34) inStr = true;
      else if (c === 123 || c === 91) {          // { [
        if (depth === 1 && c === 123) seg = i;
        depth++;
      } else if (c === 125 || c === 93) {        // } ]
        depth--;
        if (depth === 1 && c === 125) {
          onObj(JSON.parse(carry + s.slice(seg, i + 1)));
          carry = ""; seg = -1;
        }
      }
    }
    if (seg >= 0) carry += s.slice(seg);
    seen += s.length;
    onProgress(seen);
  }
}

// ------------------------------------------------------------------ sobitamine
function buildQuery(rows) {
  const exact = new Map(), byToken = new Map(), reg = new Map();
  for (const r of rows) {
    if (r.viga) continue;
    if (r.regkood) { (reg.get(r.regkood) || reg.set(r.regkood, []).get(r.regkood)).push(r); continue; }
    if (!r.tokens.length) continue;
    const k = r.tokens.join(" ");
    (exact.get(k) || exact.set(k, []).get(k)).push(r);
    if (r.tokens.length >= 2) {
      const longest = r.tokens.reduce((a, b) => (b.length > a.length ? b : a));
      (byToken.get(longest) || byToken.set(longest, []).get(longest)).push(r);
    }
  }
  return { exact, byToken, reg };
}

function scanCompany(obj, allikas, listKey, Q, hits) {
  const code = String(obj.ariregistri_kood ?? "").replace(/\.0$/, "").padStart(8, "0");
  const list = obj[listKey] || Object.values(obj).find(Array.isArray) || [];
  for (const p of list) {
    const regKood = p.isikukood_registrikood != null ? String(p.isikukood_registrikood).replace(/\.0$/, "") : "";
    const isJ = (p.isiku_tyyp || "F") === "J";
    const base = () => ({
      allikas, code, coName: obj.nimi || obj.arinimi || "",
      leitud: [p.eesnimi, p.nimi_arinimi ?? p.nimi].filter(Boolean).join(" "),
      hash: p.isikukood_hash || "", reg: regKood, synniaeg: parseDate(p.synniaeg || ""),
      valisriik: p.valis_kood_riik_tekstina || "", roll: p.isiku_roll_tekstina || p.isiku_roll || "",
      algus: parseDate(p.algus_kpv || ""), lopp: parseDate(p.lopp_kpv || ""),
      pct: p.osaluse_protsent ?? "", suurus: p.osaluse_suurus ?? "" });
    if (regKood && Q.reg.has(regKood)) for (const r of Q.reg.get(regKood)) hits.push({ r, alus: "registrikood", ...base() });
    if (isJ) continue;
    const toks = nameTokens(`${p.eesnimi || ""} ${p.nimi_arinimi ?? p.nimi ?? ""}`);
    if (!toks.length) continue;
    const sb = parseDate(p.synniaeg || "");
    const bdOk = r => !r.bd || !sb || r.bd === sb;
    const ex = Q.exact.get(toks.join(" "));
    if (ex) for (const r of ex) if (bdOk(r)) hits.push({ r, alus: "nimi", ...base() });
    let set = null;
    for (const t of toks) {
      const cands = Q.byToken.get(t);
      if (!cands) continue;
      set ||= new Set(toks);
      for (const r of cands)
        if (r.tokens.length !== toks.length || r.tokens.join(" ") !== toks.join(" "))
          if (r.tokens.every(x => set.has(x)) && bdOk(r)) hits.push({ r, alus: "osaline nimi", ...base() });
    }
  }
}

async function companyNames(blob, codes, progress) {
  const { stream, size } = await zipEntry(blob, ".csv");
  const reader = stream.getReader();
  const names = new Map();
  let rest = "", header = null, iK, iN, iS, seen = 0;
  const handle = line => {
    if (!line) return;
    if (!header) {
      header = splitCsvLine(line.replace(/^﻿/, ""), ";").map(h => h.trim().toLowerCase());
      iK = header.indexOf("ariregistri_kood"); iN = header.indexOf("nimi");
      iS = header.indexOf("ettevotja_staatus_tekstina");
      if (iK < 0 || iN < 0) throw new Error("lihtandmete failis puudub veerg ariregistri_kood või nimi");
      return;
    }
    const f = splitCsvLine(line, ";");
    const k = (f[iK] || "").trim().padStart(8, "0");
    if (codes.has(k)) names.set(k, { nimi: f[iN], staatus: iS >= 0 ? f[iS] : "" });
  };
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    const lines = (rest + value).split(/\r?\n/);
    rest = lines.pop();
    lines.forEach(handle);
    seen += value.length;
    progress(seen / size);
  }
  handle(rest);
  return names;
}

// ------------------------------------------------------------------ peatöö
self.onmessage = async ({ data }) => {
  const { files, rows } = data;
  const post = (type, x) => self.postMessage({ type, ...x });
  try {
    const Q = buildQuery(rows);
    const hits = [];
    let step = 0;
    for (const [key, [listKey, allikas]] of Object.entries(LISTS)) {
      step++;
      const { stream, size, name } = await zipEntry(files[key], ".json");
      post("progress", { label: `${step}/3 · ${allikas === "osanik" ? "osanikud" : "juhtorganid"} (${Math.round(size / 1e6)} MB)`, frac: 0 });
      let n = 0;
      await streamArray(stream, obj => { n++; scanCompany(obj, allikas, listKey, Q, hits); },
        seen => post("progress", { frac: Math.min(1, seen / size) }));
      if (!n) throw new Error(`${name}: ettevõtteid ei leitud – faili ülesehitus on muutunud`);
    }
    const codes = new Set(hits.map(h => h.code));
    let names = new Map();
    if (files.lihtandmed) {
      post("progress", { label: "3/3 · ettevõtete nimed", frac: 0 });
      names = await companyNames(files.lihtandmed, codes, f => post("progress", { frac: f }));
    }
    post("done", { hits: finalize(rows, hits, names) });
  } catch (e) {
    post("error", { message: e.message || String(e) });
  }
};

function finalize(rows, hits, names) {
  const today = new Date().toISOString().slice(0, 10);
  const byRow = new Map();
  for (const h of hits) (byRow.get(h.r.rida) || byRow.set(h.r.rida, []).get(h.r.rida)).push(h);
  const out = [];
  for (const r of rows) {
    const base = { rida: r.rida, nimi: r.nimi, synnikuupaev: r.synnikuupaev, isikukood: r.isikukood };
    if (r.viga) { out.push({ ...base, staatus: "jäeti vahele", markus: [r.viga, ...r.markus].join("; ") }); continue; }
    let hs = byRow.get(r.rida) || [];
    if (hs.some(h => h.alus !== "osaline nimi")) hs = hs.filter(h => h.alus !== "osaline nimi");
    const seenKey = new Set();
    hs = hs.filter(h => { const k = [h.allikas, h.code, h.hash, h.leitud, h.roll, h.algus].join("|");
      return seenKey.has(k) ? false : (seenKey.add(k), true); });
    if (!hs.length) {
      const m = [...r.markus];
      if (!r.regkood) m.push("eestlaste sünniaeg ja isikukood avaandmetes puuduvad – sobitati ainult nime järgi");
      out.push({ ...base, staatus: "ei leitud", markus: m.join("; ") }); continue;
    }
    const pkey = h => h.hash || h.reg || `${nameTokens(h.leitud).join(" ")}|${h.synniaeg || ""}`;
    const persons = [...new Set(hs.map(pkey))].sort();
    for (const h of hs) {
      const kehtiv = !h.lopp || h.lopp >= today;
      const m = [...r.markus];
      if (h.alus === "nimi" && r.bd && !h.synniaeg) m.push("sünniaeg registris puudub – vaste ainult nime järgi");
      if (h.alus === "osaline nimi") m.push("osaline nimevaste (nt topeltnimi registris) – kontrolli");
      if (persons.length > 1) m.push(`sama nimega ${persons.length} eri isikut – vali ettevõtete järgi õige`);
      const co = names.get(h.code) || {};
      out.push({ ...base, staatus: "leitud",
        alus: h.alus === "nimi" && h.synniaeg && r.bd ? "nimi + sünniaeg" : h.alus,
        isikuid: persons.length, isik_nr: persons.indexOf(pkey(h)) + 1, leitud: h.leitud,
        synniaeg: h.synniaeg || "", valisriik: h.valisriik, kood: h.code,
        ettevote: co.nimi || h.coName || "", ettevote_staatus: co.staatus || "", seos: h.allikas, roll: h.roll,
        algus: h.algus || "", lopp: h.lopp || "", kehtiv, pct: h.pct, suurus: h.suurus, markus: m.join("; ") });
    }
  }
  out.sort((a, b) => a.rida - b.rida || (a.isik_nr || 0) - (b.isik_nr || 0) || (b.kehtiv - a.kehtiv) ||
    String(b.algus).localeCompare(String(a.algus)));
  return out;
}
