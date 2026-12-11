"""Sünteetilised isikufailid RIK-i avaandmete kujul (väljamõeldud nimed ja koodid).
Kasutus: python tests/make_person_sample.py tests/isikud_sample
         python -m pipeline.persons tests/isikud_sample/sisend.csv --from-dir tests/isikud_sample
"""
import csv
import io
import json
import sys
import zipfile
from pathlib import Path

out = Path(sys.argv[1] if len(sys.argv) > 1 else "tests/isikud_sample")
out.mkdir(parents=True, exist_ok=True)

H = lambda n: f"00000000-0000-5000-8000-{n:012d}"   # varjunimeline võti
COMP = {"11111111": "Näidis Kütus OÜ", "22222222": "Proov Logistika AS", "33333333": "Test Holding OÜ",
        "44444444": "Katse Kinnisvara OÜ"}


def off(**kw):
    base = {"kirje_id": 1, "kaardi_piirkond": 1, "kaardi_nr": 1, "kaardi_tyyp": "R", "kande_nr": 1,
            "isiku_tyyp": "F", "isiku_roll": "JUHL", "isiku_roll_tekstina": "Juhatuse liige",
            "eesnimi": None, "nimi_arinimi": None, "isikukood_hash": None, "isikukood_registrikood": None,
            "valis_kood": None, "valis_kood_riik": None, "valis_kood_riik_tekstina": None, "synniaeg": None,
            "algus_kpv": "01.01.2020", "lopp_kpv": None}
    base.update(kw)
    return base


def sh(**kw):
    base = {"kirje_id": 2, "isiku_tyyp": "F", "isiku_roll": "OSAN", "isiku_roll_tekstina": "Osanik",
            "eesnimi": None, "nimi_arinimi": None, "isikukood_registrikood": None, "valis_kood": None,
            "valis_kood_riik_tekstina": None, "synniaeg": None, "osaluse_protsent": "100.00",
            "osaluse_suurus": "2500.00", "osaluse_valuuta": "EUR", "algus_kpv": "01.01.2020", "lopp_kpv": None,
            "isikukood_hash": None}
    base.update(kw)
    return base


officers = [
    {"ariregistri_kood": 11111111, "kaardile_kantud_isikud": [
        off(eesnimi="Jaan", nimi_arinimi="Tamm", isikukood_hash=H(1)),
        off(eesnimi="Mari-Liis", nimi_arinimi="Kask", isikukood_hash=H(2), lopp_kpv="31.12.2023")]},
    {"ariregistri_kood": 22222222, "kaardile_kantud_isikud": [
        off(eesnimi="Jaan", nimi_arinimi="Tamm", isikukood_hash=H(3)),             # teine Jaan Tamm
        off(eesnimi="Lars", nimi_arinimi="Jørgensen", isikukood_hash=H(4), valis_kood="X1",
            valis_kood_riik="DEN", valis_kood_riik_tekstina="Taani", synniaeg="20.01.1987")]},
    {"ariregistri_kood": 44444444, "kaardile_kantud_isikud": [
        off(eesnimi="Lars", nimi_arinimi="Jørgensen", isikukood_hash=H(5), valis_kood="X2",
            valis_kood_riik="DEN", valis_kood_riik_tekstina="Taani", synniaeg="03.03.1970")]},
]
holders = [
    {"ariregistri_kood": 11111111, "osanikud": [
        sh(isiku_tyyp="J", nimi_arinimi="Test Holding OÜ", isikukood_registrikood="33333333",
           osaluse_protsent="60.00"),
        sh(eesnimi="Jaan", nimi_arinimi="Tamm", isikukood_hash=H(1), osaluse_protsent="40.00")]},
    {"ariregistri_kood": 33333333, "osanikud": [
        sh(eesnimi="Mari-Liis", nimi_arinimi="Kask", isikukood_hash=H(2))]},
]
for name, data in (("kaardile_kantud_isikud", officers), ("osanikud", holders)):
    fn = f"ettevotja_rekvisiidid__{name}.json"
    with zipfile.ZipFile(out / f"{fn}.zip", "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(fn, json.dumps(data, ensure_ascii=False, indent=2))   # RIK: kenasti joondatud massiiv

buf = io.StringIO()
w = csv.writer(buf, delimiter=";")
w.writerow(["nimi", "ariregistri_kood", "ettevotja_oiguslik_vorm", "ettevotja_staatus_tekstina"])
for k, n in COMP.items():
    w.writerow([n, k, "Osaühing", "Registrisse kantud"])
with zipfile.ZipFile(out / "ettevotja_rekvisiidid__lihtandmed.csv.zip", "w") as z:
    z.writestr("ettevotja_rekvisiidid__lihtandmed.csv", buf.getvalue().encode("utf-8-sig"))

# Sisend: Excelist salvestatud kujul (cp1257, semikoolon, päiserida)
rows = [["Isiku nimi", "Sünnikuupäev", "Isikukood"],
        ["Jaan Tamm", "15.05.1980", ""],                  # 2 eri isikut
        ["TAMM JAAN", "", "38005150000"],                 # nimi tagurpidi + isikukood (kontrollsumma vale)
        ["Mari Kask", "1.2.1975", ""],                    # osaline vaste: Mari-Liis Kask
        ["Lars Jorgensen", "20.01.1987", ""],             # välismaalane, sünniaeg eristab
        ["", "", "49001010000"],                          # ainult isikukood -> vahele
        ["Peeter Puu", "", ""],                           # nõue täitmata -> vahele
        ["", "", "33333333"],                             # registrikood -> Test Holding OÜ osalused
        ["Olematu Isik", "01.01.1990", ""]]
with open(out / "sisend.csv", "w", encoding="cp1257", newline="") as f:
    csv.writer(f, delimiter=";").writerows(rows)
print("Näidisandmed:", out)
