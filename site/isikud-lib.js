// Ühised abifunktsioonid isikuotsingule (laetakse nii lehel kui ka Web Workeris).
// Peab olema samas loogikas kui pipeline/persons.py.
"use strict";

const TRANSLIT = { "ø": "o", "æ": "ae", "ß": "ss", "ł": "l", "đ": "d", "þ": "th", "œ": "oe" };

function nameTokens(s) {
  s = (s || "").toLowerCase().replace(/[øæßłđþœ]/g, c => TRANSLIT[c])
    .normalize("NFD").replace(/\p{M}/gu, "").replace(/[^a-z0-9]+/g, " ").trim();
  return s ? s.split(" ").sort() : [];
}

// -> "YYYY-MM-DD" või null
function parseDate(s) {
  s = (s || "").trim();
  let m = s.match(/^(\d{1,2})[./-](\d{1,2})[./-](\d{4})/);
  let y, mo, d;
  if (m) { d = +m[1]; mo = +m[2]; y = +m[3]; }
  else if ((m = s.match(/^(\d{4})-(\d{1,2})-(\d{1,2})/))) { y = +m[1]; mo = +m[2]; d = +m[3]; }
  else return null;
  const dt = new Date(Date.UTC(y, mo - 1, d));
  if (dt.getUTCFullYear() !== y || dt.getUTCMonth() !== mo - 1 || dt.getUTCDate() !== d) return null;
  return `${y}-${String(mo).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
}

// Eesti isikukood -> { ok: kontrollsumma õige, bd: "YYYY-MM-DD" | null }
function isikukoodInfo(code) {
  if (!/^\d{11}$/.test(code)) return { ok: false, bd: null };
  const d = [...code].map(Number);
  const w1 = [1, 2, 3, 4, 5, 6, 7, 8, 9, 1], w2 = [3, 4, 5, 6, 7, 8, 9, 1, 2, 3];
  let r = w1.reduce((a, w, i) => a + w * d[i], 0) % 11;
  if (r === 10) { r = w2.reduce((a, w, i) => a + w * d[i], 0) % 11; if (r === 10) r = 0; }
  const century = { 1: 1800, 2: 1800, 3: 1900, 4: 1900, 5: 2000, 6: 2000, 7: 2100, 8: 2100 }[d[0]];
  const bd = century ? parseDate(`${code.slice(5, 7)}.${code.slice(3, 5)}.${century + +code.slice(1, 3)}`) : null;
  return { ok: r === d[10], bd };
}

const HEADER_WORDS = new Set(["nimi", "isiku nimi", "name", "synnikuupaev", "sunnikuupaev", "synniaeg",
  "sunniaeg", "isikukood", "kood", "registrikood"]);
const plain = s => (s || "").normalize("NFD").replace(/\p{M}/gu, "").toLowerCase().trim();

function splitCsvLine(line, delim) {
  const out = []; let cur = "", q = false;
  for (let i = 0; i < line.length; i++) {
    const c = line[i];
    if (q) {
      if (c === '"') { if (line[i + 1] === '"') { cur += '"'; i++; } else q = false; }
      else cur += c;
    } else if (c === '"') q = true;
    else if (c === delim) { out.push(cur); cur = ""; }
    else cur += c;
  }
  out.push(cur);
  return out;
}

// Isikute nimekiri -> [{rida, nimi, synnikuupaev, isikukood, tokens, bd, regkood, markus[], viga}]
function parseInput(text) {
  const lines = text.replace(/^﻿/, "").split(/\r?\n/);
  const first = lines.find(l => l.trim()) || "";
  const delim = (first.match(/;/g) || []).length >= (first.match(/,/g) || []).length ? ";" : (first.includes("\t") ? "\t" : ",");
  let rows = lines.map(l => splitCsvLine(l, delim));
  if (rows.length && rows[0].some(c => HEADER_WORDS.has(plain(c)))) rows = rows.slice(1);
  const out = [];
  rows.forEach((r, i) => {
    const nimi = (r[0] || "").trim(), bdRaw = (r[1] || "").trim(), kood = (r[2] || "").replace(/\s/g, "");
    if (!nimi && !bdRaw && !kood) return;
    const rec = { rida: i + 1, nimi, synnikuupaev: bdRaw, isikukood: kood, tokens: nameTokens(nimi),
                  bd: null, regkood: null, markus: [], viga: null };
    let bd = bdRaw ? parseDate(bdRaw) : null;
    if (bdRaw && !bd) rec.markus.push("sünnikuupäev on vigane");
    if (/^\d{8}$/.test(kood)) rec.regkood = kood;
    else if (kood) {
      const ik = isikukoodInfo(kood);
      if (!ik.ok) rec.markus.push("isikukoodi kontrollsumma ei klapi");
      if (ik.bd && bd && ik.bd !== bd) rec.markus.push("sünnikuupäev ja isikukood ei klapi – kasutan isikukoodi oma");
      bd = ik.bd || bd;
    }
    rec.bd = bd;
    if (rec.regkood) { /* registrikood piisab */ }
    else if (!nimi && kood) rec.viga = "isikukoode avaandmetes pole – lisa reale isiku nimi";
    else if (!nimi) rec.viga = "nimi puudub";
    else if (!bd && !kood) rec.viga = "lisa sünnikuupäev või isikukood (nõue: nimi + üks neist)";
    out.push(rec);
  });
  return out;
}

if (typeof self !== "undefined") Object.assign(self, { nameTokens, parseDate, isikukoodInfo, splitCsvLine, parseInput });
