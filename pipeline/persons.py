"""Isikute hulgiotsing: CSV isikutest -> nendega seotud ettevõtted (juhtorganid ja osanikud).

Töötab AINULT kasutaja arvutis. RIK-i failid laetakse otse RIK-ist kohalikku vahemällu
(.cache/isikud) ja midagi ei avaldata. Sisend- ja tulemusfail jäävad sinna, kus sisendfail on.

Kasutus:
  python -m pipeline.persons isikud.csv                  # tulemus: isikud_tulemus.csv
  python -m pipeline.persons isikud.csv --ainult-kehtivad
  python -m pipeline.persons isikud.csv --uuenda         # lae RIK-i failid igal juhul uuesti
  python -m pipeline.persons isikud.csv --from-dir DIR   # kasuta käsitsi allalaetud faile

Sisend (eraldaja ; või ,  päiserida võib olla või puududa):
  isiku nimi ; sünnikuupäev ; isikukood
Reegel: nimi + (sünnikuupäev või isikukood). Isikukoodi veergu võib panna ka 8-kohalise
registrikoodi: siis otsitakse, kus see ETTEVÕTE on osanik või juhtorganis.

Avaandmete piirangud (RIK, alates 1.11.2024):
  * isikukoode failides pole -> sobitamine käib nime järgi;
  * eestlaste sünniaega failides pole (on ainult välismaalastel);
  * sama isik saab kõigis ettevõtetes sama varjunimelise võtme (isikukood_hash),
    seega samanimelised eri isikud eristatakse ja loetakse kokku.
"""
from __future__ import annotations

import argparse
import csv
import json
import logging
import re
import sys
import time
import unicodedata
import zipfile
from datetime import date
from pathlib import Path

import duckdb

from . import fetch
from .build import MACROS, load_csv, prepare_csv
from .config import PERSON_SOURCES

log = logging.getLogger("isikud")

LIST_KEYS = {"rik_kaardil": ("kaardile_kantud_isikud", "juhtorgan"),
             "rik_osanikud": ("osanikud", "osanik")}
MAX_AGE_H = 20          # nii värske vahemälu kasutatakse ilma RIK-i poole pöördumata
INDEX_VERSION = 1

# Ühtne nime normaliseerimine nii andmetele kui sisendile (sama SQL-makro mõlemal).
NAME_SQL = r"""
CREATE OR REPLACE TEMP MACRO translit(x) AS
  replace(replace(replace(replace(replace(replace(replace(lower(coalesce(x, '')),
    'ø', 'o'), 'æ', 'ae'), 'ß', 'ss'), 'ł', 'l'), 'đ', 'd'), 'þ', 'th'), 'œ', 'oe');
CREATE OR REPLACE TEMP MACRO name_tokens(x) AS list_sort(list_filter(string_split(
  trim(regexp_replace(strip_accents(translit(x)), '[^a-z0-9]+', ' ', 'g')), ' '), lambda t: t <> ''));
CREATE OR REPLACE TEMP MACRO pdate(x) AS COALESCE(
  TRY_STRPTIME(left(trim(x), 10), '%d.%m.%Y'), TRY_STRPTIME(left(trim(x), 10), '%Y-%m-%d'))::DATE;
"""


# ------------------------------------------------------------------ sisend
def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c)).lower().strip()


def parse_birthdate(s: str) -> date | None:
    s = (s or "").strip()
    for rx, order in ((r"^(\d{1,2})[./-](\d{1,2})[./-](\d{4})$", "dmy"), (r"^(\d{4})-(\d{1,2})-(\d{1,2})$", "ymd")):
        m = re.match(rx, s)
        if m:
            a, b, c = map(int, m.groups())
            try:
                return date(c, b, a) if order == "dmy" else date(a, b, c)
            except ValueError:
                return None
    return None


def isikukood_info(code: str) -> tuple[bool, date | None]:
    """(kontrollsumma õige, sünnikuupäev) Eesti isikukoodist."""
    if not re.fullmatch(r"\d{11}", code):
        return False, None
    d = [int(c) for c in code]
    w1, w2 = [1, 2, 3, 4, 5, 6, 7, 8, 9, 1], [3, 4, 5, 6, 7, 8, 9, 1, 2, 3]
    r = sum(a * b for a, b in zip(d, w1)) % 11
    if r == 10:
        r = sum(a * b for a, b in zip(d, w2)) % 11
        r = 0 if r == 10 else r
    century = {1: 1800, 2: 1800, 3: 1900, 4: 1900, 5: 2000, 6: 2000, 7: 2100, 8: 2100}.get(d[0])
    try:
        bd = date(century + int(code[1:3]), int(code[3:5]), int(code[5:7])) if century else None
    except ValueError:
        bd = None
    return r == d[10], bd


HEADER_WORDS = {"nimi", "isiku nimi", "name", "synnikuupaev", "sunnikuupaev", "synniaeg", "sunniaeg",
                "isikukood", "kood", "registrikood"}


def read_input(path: Path, work: Path) -> list[dict]:
    p = prepare_csv(path, work)
    with open(p, encoding="utf-8-sig", newline="") as f:
        text = f.read()
    first = text.splitlines()[0] if text else ""
    delim = ";" if first.count(";") >= first.count(",") else ","
    rows = list(csv.reader(text.splitlines(), delimiter=delim))
    if rows and any(_norm(c) in HEADER_WORDS for c in rows[0]):
        rows = rows[1:]
    out = []
    for i, r in enumerate(rows, start=1):
        r = [c.strip() for c in r] + ["", "", ""]
        nimi, bd_raw, kood = r[0], r[1], re.sub(r"\s", "", r[2])
        if not (nimi or bd_raw or kood):
            continue
        rec = {"rida": i, "nimi": nimi, "synnikuupaev": bd_raw, "isikukood": kood,
               "otsi_bd": None, "otsi_regkood": None, "markus": [], "viga": None}
        bd = parse_birthdate(bd_raw) if bd_raw else None
        if bd_raw and not bd:
            rec["markus"].append("sünnikuupäev on vigane")
        if re.fullmatch(r"\d{8}", kood):
            rec["otsi_regkood"] = kood
        elif kood:
            ok, ik_bd = isikukood_info(kood)
            if not ok:
                rec["markus"].append("isikukoodi kontrollsumma ei klapi")
            if ik_bd and bd and ik_bd != bd:
                rec["markus"].append("sünnikuupäev ja isikukood ei klapi – kasutan isikukoodi oma")
            bd = ik_bd or bd
        rec["otsi_bd"] = bd
        if rec["otsi_regkood"]:
            pass
        elif not nimi and kood:
            rec["viga"] = "isikukoode avaandmetes pole – lisa reale isiku nimi"
        elif not nimi:
            rec["viga"] = "nimi puudub"
        elif not (bd or kood):
            rec["viga"] = "lisa sünnikuupäev või isikukood (nõue: nimi + üks neist)"
        out.append(rec)
    return out


# ------------------------------------------------------------------ andmed
def _state_path(cache: Path) -> Path:
    return cache / "allikad.json"


def ensure_files(cache: Path, force: bool) -> dict[str, dict]:
    cache.mkdir(parents=True, exist_ok=True)
    sp = _state_path(cache)
    state = json.loads(sp.read_text()) if sp.exists() else {}
    fresh = state and all((cache / v["filename"]).exists() for v in state.values()) and \
        time.time() - min(v.get("kontrollitud", 0) for v in state.values()) < MAX_AGE_H * 3600
    if fresh and not force:
        log.info("RIK-i failid on vahemälus värsked (< %d h) – allalaadimist pole vaja.", MAX_AGE_H)
        return state
    found = fetch.discover(PERSON_SOURCES)
    new = {}
    for key, items in found.items():
        it = items[0]
        old = state.get(key, {})
        fp = fetch.head_fingerprint(it["url"])
        if not force and old.get("filename") == it["filename"] and fp and old.get("fingerprint") == fp \
                and (cache / it["filename"]).exists():
            log.info("%s: muutumata, kasutan vahemälu", it["filename"])
            sha = old["sha256"]
        else:
            sha = fetch.download(it["url"], cache / it["filename"])
        new[key] = {"filename": it["filename"], "url": it["url"], "fingerprint": fp, "sha256": sha,
                    "kontrollitud": time.time()}
    sp.write_text(json.dumps(new, indent=1))
    return new


def files_from_dir(d: Path) -> dict[str, dict]:
    out = {}
    for key, (_, pattern, _) in PERSON_SOURCES.items():
        hits = sorted(p for p in d.iterdir() if re.search(pattern, p.name))
        if not hits:
            raise RuntimeError(f"Kaustas {d} pole allika '{key}' faili (muster {pattern})")
        out[key] = {"filename": hits[-1].name, "sha256": f"{hits[-1].stat().st_size}-{hits[-1].stat().st_mtime_ns}"}
    return out


def _extract_json(zpath: Path, work: Path) -> Path:
    with zipfile.ZipFile(zpath) as z:
        m = max((m for m in z.infolist() if m.filename.lower().endswith(".json")), key=lambda x: x.file_size)
        out = work / Path(m.filename).name
        if not out.exists() or out.stat().st_size != m.file_size:
            log.info("Pakin lahti %s (%.0f MB)", m.filename, m.file_size / 1e6)
            with z.open(m) as src, open(out, "wb") as dst:
                while chunk := src.read(1 << 22):
                    dst.write(chunk)
    return out


def _first_object_keys(path: Path) -> tuple[str, list[str]]:
    """Loeb faili algusest esimese ettevõtte objekti -> (registrikoodi võti, nimekirja võtmed)."""
    dec = json.JSONDecoder()
    with open(path, encoding="utf-8") as f:
        buf = f.read(8 << 20)
    i = buf.index("[") + 1
    while buf[i].isspace():
        i += 1
    obj, _ = dec.raw_decode(buf, i)
    code_key = next((k for k in obj if "kood" in k), None)
    lists = [k for k, v in obj.items() if isinstance(v, list)]
    if not code_key or not lists:
        raise RuntimeError(f"{path.name}: ootamatu ülesehitus, esimese objekti võtmed {list(obj)}")
    return code_key, lists


def build_index(cache: Path, files: dict[str, dict], src_dir: Path) -> Path:
    db_path = cache / "isikud.duckdb"
    sig = json.dumps({"v": INDEX_VERSION, **{k: v["sha256"] for k, v in sorted(files.items())}})
    if db_path.exists():
        try:
            with duckdb.connect(str(db_path), read_only=True) as c:
                if c.execute("SELECT v FROM meta WHERE k = 'sig'").fetchone()[0] == sig:
                    log.info("Isikuindeks on ajakohane.")
                    return db_path
        except duckdb.Error:
            pass
        db_path.unlink()
    log.info("Ehitan isikuindeksi (esimesel korral mõni minut)…")
    work = cache / "_lahti"
    work.mkdir(exist_ok=True)
    tmp = cache / "isikud.tmp.duckdb"
    tmp.unlink(missing_ok=True)
    con = duckdb.connect(str(tmp))
    con.execute(f"SET temp_directory = '{(cache / '_tmp').as_posix()}'")
    con.execute(MACROS)
    con.execute(NAME_SQL)

    parts = []
    for key, (want, allikas) in LIST_KEYS.items():
        jpath = _extract_json(src_dir / files[key]["filename"], work)
        code_key, lists = _first_object_keys(jpath)
        list_key = want if want in lists else lists[0]
        log.info("%s: registrikood '%s', isikute nimekiri '%s'", jpath.name, code_key, list_key)
        src = (f"read_json('{jpath.as_posix()}', format='array', maximum_object_size=268435456, "
               f"columns={{'{code_key}': 'VARCHAR', '{list_key}': 'JSON[]'}})")
        con.execute(f"""CREATE OR REPLACE TABLE raw_{allikas} AS
            SELECT lpad(regexp_replace("{code_key}", '\\.0$', ''), 8, '0') AS ettevote_kood,
                   unnest("{list_key}") AS p FROM {src}""")
        parts.append(f"""SELECT ettevote_kood, '{allikas}' AS allikas,
            p->>'isiku_tyyp' AS isiku_tyyp, p->>'isiku_roll' AS roll_kood, p->>'isiku_roll_tekstina' AS roll,
            clean(p->>'eesnimi') AS eesnimi, clean(coalesce(p->>'nimi_arinimi', p->>'nimi')) AS nimi_arinimi,
            clean(p->>'isikukood_hash') AS isiku_voti,
            regexp_replace(clean(p->>'isikukood_registrikood'), '\\.0$', '') AS reg_kood,
            clean(p->>'valis_kood_riik_tekstina') AS valisriik, pdate(p->>'synniaeg') AS synniaeg,
            pdate(p->>'algus_kpv') AS algus, pdate(p->>'lopp_kpv') AS lopp,
            num(p->>'osaluse_protsent') AS osalus_pct, num(p->>'osaluse_suurus') AS osaluse_suurus,
            clean(p->>'osaluse_valuuta') AS valuuta
          FROM raw_{allikas}""")
    con.execute("CREATE TABLE isikud AS SELECT *, name_tokens(concat_ws(' ', eesnimi, nimi_arinimi)) AS tokens FROM ("
                + " UNION ALL ".join(parts) + ")")
    for a in LIST_KEYS.values():
        con.execute(f"DROP TABLE raw_{a[1]}")
    con.execute("CREATE TABLE tokens AS SELECT DISTINCT tokens, unnest(tokens) AS t FROM isikud WHERE len(tokens) > 0")

    load_csv(con, prepare_csv(src_dir / files["rik_lihtandmed"]["filename"], work), "lihtandmed", "src_reg")
    con.execute("""CREATE TABLE ettevotted AS SELECT lpad(kood(kood), 8, '0') AS ettevote_kood,
        any_value(clean(nimi)) AS ettevote_nimi, any_value(clean(staatus)) AS ettevote_staatus
        FROM src_reg WHERE clean(kood) IS NOT NULL GROUP BY 1""")
    con.execute("DROP TABLE src_reg")
    con.execute("CREATE TABLE meta (k VARCHAR, v VARCHAR)")
    con.execute("INSERT INTO meta VALUES ('sig', ?), ('ehitatud', ?)", [sig, date.today().isoformat()])
    n = con.execute("SELECT count(*), count(DISTINCT isiku_voti) FROM isikud").fetchone()
    log.info("Isikuindeks valmis: %s kirjet, %s eri isikut (võtmega).", f"{n[0]:,}", f"{n[1]:,}")
    if n[0] == 0:
        raise RuntimeError("Isikuindeks on tühi – kontrolli RIK-i failide ülesehitust (vt logi).")
    con.close()
    tmp.replace(db_path)
    for p in work.glob("*.json"):
        p.unlink()
    return db_path


# ------------------------------------------------------------------ sobitamine
OUT_COLS = ["sisendi_rida", "sisend_nimi", "sisend_synnikuupaev", "sisend_isikukood", "staatus", "vaste_alus",
            "isikuid_selle_nimega", "isik_nr", "leitud_nimi", "synniaeg_registris", "valisriik",
            "ettevote_kood", "ettevote_nimi", "ettevote_staatus", "seos", "roll", "algus", "lopp", "kehtiv",
            "osalus_pct", "osaluse_suurus", "markus"]


def match(db_path: Path, rows: list[dict], only_active: bool) -> list[dict]:
    con = duckdb.connect()
    con.execute(f"ATTACH '{db_path.as_posix()}' AS ix (READ_ONLY)")
    con.execute(NAME_SQL)
    con.execute("""CREATE TEMP TABLE q (rida INT, nimi VARCHAR, bd DATE, regkood VARCHAR)""")
    ok = [r for r in rows if not r["viga"]]
    con.executemany("INSERT INTO q VALUES (?, ?, ?, ?)",
                    [(r["rida"], r["nimi"], r["otsi_bd"], r["otsi_regkood"]) for r in ok])
    con.execute("CREATE TEMP TABLE qn AS SELECT *, name_tokens(nimi) AS tokens FROM q")
    active = "AND (i.lopp IS NULL OR i.lopp >= current_date)" if only_active else ""
    # 1) registrikood -> juriidiline isik; 2) täpne nimevaste; 3) osaline (kõik sisendi nimed sisalduvad)
    con.execute(f"""
      CREATE TEMP TABLE hits AS
      WITH reg AS (
        SELECT q.rida, 'registrikood' AS alus, i.* FROM qn q JOIN ix.isikud i ON i.reg_kood = q.regkood
        WHERE q.regkood IS NOT NULL {active}),
      exact AS (
        SELECT q.rida, 'nimi' AS alus, i.* FROM qn q JOIN ix.isikud i ON i.tokens = q.tokens
        WHERE q.regkood IS NULL AND len(q.tokens) > 0 AND coalesce(i.isiku_tyyp, 'F') <> 'J'
          AND (q.bd IS NULL OR i.synniaeg IS NULL OR i.synniaeg = q.bd) {active}),
      need_partial AS (
        SELECT *, list_reduce(tokens, lambda a, b: CASE WHEN length(b) > length(a) THEN b ELSE a END) AS longest
        FROM qn WHERE regkood IS NULL AND len(tokens) >= 2 AND rida NOT IN (SELECT rida FROM exact)),
      cand AS (
        SELECT DISTINCT q.rida, t.tokens FROM need_partial q
        JOIN ix.tokens t ON t.t = q.longest
        WHERE list_has_all(t.tokens, q.tokens)),
      partial AS (
        SELECT q.rida, 'osaline nimi' AS alus, i.* FROM need_partial q JOIN cand c USING (rida)
        JOIN ix.isikud i ON i.tokens = c.tokens
        WHERE coalesce(i.isiku_tyyp, 'F') <> 'J'
          AND (q.bd IS NULL OR i.synniaeg IS NULL OR i.synniaeg = q.bd) {active})
      SELECT * FROM reg UNION ALL SELECT * FROM exact UNION ALL SELECT * FROM partial""")
    res = con.execute("""
      WITH h AS (
        SELECT h.*, coalesce(h.isiku_voti, h.reg_kood,
                             array_to_string(h.tokens, ' ') || '|' || coalesce(h.synniaeg::VARCHAR, '')) AS pkey
        FROM hits h)
      SELECT h.rida, h.alus, h.pkey,
        dense_rank() OVER (PARTITION BY h.rida ORDER BY h.pkey) AS isik_nr,
        count(DISTINCT h.pkey) OVER (PARTITION BY h.rida) AS isikuid,
        concat_ws(' ', h.eesnimi, h.nimi_arinimi) AS leitud_nimi,
        strftime(h.synniaeg, '%d.%m.%Y') AS synniaeg, h.valisriik, h.ettevote_kood, e.ettevote_nimi,
        e.ettevote_staatus, h.allikas, coalesce(h.roll, h.roll_kood) AS roll,
        strftime(h.algus, '%d.%m.%Y') AS algus, strftime(h.lopp, '%d.%m.%Y') AS lopp,
        (h.lopp IS NULL OR h.lopp >= current_date) AS kehtiv, h.osalus_pct, h.osaluse_suurus, h.synniaeg IS NOT NULL AS bd_reg
      FROM h LEFT JOIN ix.ettevotted e USING (ettevote_kood)
      ORDER BY h.rida, isik_nr, kehtiv DESC, h.algus DESC NULLS LAST""").fetchall()
    cols = [d[0] for d in con.description]
    con.close()

    by_row: dict[int, list[dict]] = {}
    for t in res:
        by_row.setdefault(t[0], []).append(dict(zip(cols, t)))
    out = []
    for r in rows:
        base = {"sisendi_rida": r["rida"], "sisend_nimi": r["nimi"], "sisend_synnikuupaev": r["synnikuupaev"],
                "sisend_isikukood": r["isikukood"]}
        notes = list(r["markus"])
        if r["viga"]:
            out.append({**base, "staatus": "jäeti vahele", "markus": "; ".join([r["viga"], *notes])})
            continue
        hits = by_row.get(r["rida"], [])
        if not hits:
            if r["otsi_bd"] and not r["otsi_regkood"]:
                notes.append("eestlaste sünniaeg ja isikukood avaandmetes puuduvad – sobitati ainult nime järgi")
            out.append({**base, "staatus": "ei leitud", "markus": "; ".join(notes)})
            continue
        for h in hits:
            n = list(notes)
            if h["alus"] == "nimi" and r["otsi_bd"] and not h["bd_reg"]:
                n.append("sünniaeg registris puudub – vaste ainult nime järgi")
            if h["alus"] == "osaline nimi":
                n.append("osaline nimevaste (nt topeltnimi registris) – kontrolli")
            if h["isikuid"] > 1:
                n.append(f"sama nimega {h['isikuid']} eri isikut – vali ettevõtete järgi õige")
            alus = {"registrikood": "registrikood", "osaline nimi": "osaline nimi"}.get(h["alus"]) or \
                ("nimi + sünniaeg" if h["bd_reg"] and r["otsi_bd"] else "nimi")
            out.append({**base, "staatus": "leitud", "vaste_alus": alus, "isikuid_selle_nimega": h["isikuid"],
                        "isik_nr": h["isik_nr"], "leitud_nimi": h["leitud_nimi"], "synniaeg_registris": h["synniaeg"],
                        "valisriik": h["valisriik"], "ettevote_kood": h["ettevote_kood"],
                        "ettevote_nimi": h["ettevote_nimi"], "ettevote_staatus": h["ettevote_staatus"],
                        "seos": h["allikas"], "roll": h["roll"], "algus": h["algus"], "lopp": h["lopp"],
                        "kehtiv": "jah" if h["kehtiv"] else "ei",
                        "osalus_pct": _fmt(h["osalus_pct"]), "osaluse_suurus": _fmt(h["osaluse_suurus"]),
                        "markus": "; ".join(n)})
    return out


def _fmt(v):
    return "" if v is None else f"{v:.2f}".replace(".", ",")


def write_output(path: Path, rows: list[dict]):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=OUT_COLS, delimiter=";", extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def main():
    ap = argparse.ArgumentParser(description="Isikute hulgiotsing RIK-i avaandmetest (ainult kohalikult).")
    ap.add_argument("sisend", help="CSV: isiku nimi ; sünnikuupäev ; isikukood")
    ap.add_argument("-o", "--valjund", help="tulemusfail (vaikimisi <sisend>_tulemus.csv)")
    ap.add_argument("--ainult-kehtivad", action="store_true", help="ainult praegu kehtivad seosed")
    ap.add_argument("--uuenda", action="store_true", help="lae RIK-i failid uuesti ka siis, kui vahemälu on värske")
    ap.add_argument("--cache", default=str(Path(__file__).resolve().parent.parent / ".cache" / "isikud"))
    ap.add_argument("--from-dir", help="kasuta selles kaustas olevaid RIK-i faile")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")

    inp = Path(a.sisend)
    out = Path(a.valjund) if a.valjund else inp.with_name(inp.stem + "_tulemus.csv")
    cache = Path(a.cache)
    rows = read_input(inp, cache / "_sisend")
    if not rows:
        raise RuntimeError(f"{inp.name}: ridu ei leitud")
    log.info("Sisendis %d rida (%d sobivat).", len(rows), sum(not r["viga"] for r in rows))
    if a.from_dir:
        files, src_dir = files_from_dir(Path(a.from_dir)), Path(a.from_dir)
    else:
        files, src_dir = ensure_files(cache, a.uuenda), cache
    db = build_index(cache, files, src_dir)
    res = match(db, rows, a.ainult_kehtivad)
    write_output(out, res)
    found = len({r["sisendi_rida"] for r in res if r.get("staatus") == "leitud"})
    log.info("Valmis: %d/%d sisendreal leiti seoseid -> %s", found, len(rows), out)
    for p in (cache / "_sisend").glob("*"):
        p.unlink()


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as e:
        logging.getLogger("isikud").error(str(e))
        sys.exit(1)
