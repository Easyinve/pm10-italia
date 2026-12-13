"""
PM10 giornaliero dalle agenzie regionali che non mandano dati aggiornati all'EEA.

Ogni fonte ha due funzioni:
  stazioni_<regione>()  anagrafica: id_regionale, nome, coordinate, tipo (usata da
                        costruisci_anagrafica.py, una volta)
  dati_<regione>()      valori giornalieri: fonte, id_regionale, data, pm10
                        (usata ogni giorno da pm10_italia.py)

Fonti:
- Veneto, ARPAV: API REST pubblica usata dal sito (api.arpa.veneto.it), ultimi 11 giorni
- Sardegna, ARPAS: servizio ArcGIS pubblico del cruscotto "Qualità dell'aria", ultimi 30 giorni
- Liguria, ARPAL: bollettini giornalieri in PDF per provincia, con la prima validazione
"""

import io
import re
import sys
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import pandas as pd

from rete import NonTrovato, http, http_json

COLONNE_DATI = ["fonte", "id_regionale", "data", "pm10"]

# ---------------------------------------------------------------- Veneto (ARPAV)

ARPAV = "https://api.arpa.veneto.it/REST/v1"
ARPAV_TIPI = {"Traffico": "traffic", "Fondo": "background", "Industriale": "industrial"}
ARPAV_ZONE = {"Urbano": "urban", "Suburbano": "suburban", "Rurale": "rural"}


def stazioni_veneto():
    d = http_json(f"{ARPAV}/aria_elenco_stazioni/aria_elenco_stazioni_point?pm10=a")["data"]
    return pd.DataFrame([{
        "fonte": "ARPAV",
        "id_regionale": str(s["codseqst"]),
        "nome_stazione": s["name"],
        "codice_eea": s.get("eoi") or None,
        "latitudine": s["latitudine"],
        "longitudine": s["longitudine"],
        "tipo_stazione": ARPAV_TIPI.get(s.get("class")),
        "tipo_zona": ARPAV_ZONE.get(s.get("subclass")),
    } for s in d if s.get("attiva") == "s"])


def dati_veneto(ids):
    def una(i):
        d = http_json(f"{ARPAV}/aria_valori_giornalieri?codseqst={i}&cod_parametro=25")["data"]
        return [{"fonte": "ARPAV", "id_regionale": str(i), "data": x["DATA"][:10], "pm10": x["MEDIA"]}
                for x in d if x.get("PARAMETRO") == "PM10" and x.get("MEDIA") is not None]
    righe = []
    with ThreadPoolExecutor(6) as ex:
        for r in ex.map(una, ids):
            righe += r
    return pd.DataFrame(righe, columns=COLONNE_DATI)


# ---------------------------------------------------------------- Sardegna (ARPAS)

ARPAS = ("https://services6.arcgis.com/VdOe78ROZ6pyB2c8/arcgis/rest/services/"
         "VIEW_STAZIONI_RETE_MEDIE_GIORNALIERE/FeatureServer/0/query")


def _arpas(campi):
    righe, offset = [], 0
    while True:
        q = urllib.parse.urlencode({
            "where": "parametro='PM10'", "outFields": campi, "outSR": 4326, "f": "json",
            "resultOffset": offset, "resultRecordCount": 2000, "orderByFields": "data_rilevamento",
        })
        d = http_json(f"{ARPAS}?{q}")
        if "error" in d:
            raise RuntimeError(f"ARPAS: {d['error']}")
        righe += [{**f["attributes"], "lon": f["geometry"]["x"], "lat": f["geometry"]["y"]}
                  for f in d.get("features", [])]
        if not d.get("exceededTransferLimit"):
            return pd.DataFrame(righe)
        offset += 2000


def stazioni_sardegna():
    d = _arpas("stazione,comune,localita").drop_duplicates("stazione")
    return pd.DataFrame({
        "fonte": "ARPAS",
        "id_regionale": d["stazione"],
        "nome_stazione": (d["comune"].str.strip() + " - " + d["localita"].str.strip()),
        "codice_eea": None,
        "latitudine": d["lat"], "longitudine": d["lon"],
        "tipo_stazione": None, "tipo_zona": None,
    })


def dati_sardegna():
    d = _arpas("stazione,data_rilevamento,valore,unita_misura")
    if d.empty:
        return pd.DataFrame(columns=COLONNE_DATI)
    # data_rilevamento è la mezzanotte del giorno, in millisecondi UTC
    giorno = pd.to_datetime(d["data_rilevamento"], unit="ms").dt.strftime("%Y-%m-%d")
    return pd.DataFrame({"fonte": "ARPAS", "id_regionale": d["stazione"], "data": giorno,
                         "pm10": d["valore"]})


# ---------------------------------------------------------------- Liguria (ARPAL)

ARPAL = "https://www.arpal.liguria.it/contenuti_statici/bollettini_aria/report_giornaliero_{p}-{d}.pdf"
PROVINCE_LIGURIA = ["IM", "SV", "GE", "SP"]
ARPAL_TIPI = {"Traffico": "traffic", "Fondo": "background", "Industria": "industrial"}
ARPAL_ZONE = {"Urbana": "urban", "Suburbana": "suburban", "Rurale": "rural"}
PIEDE = ("ARPAL", "Tel.", "Pagina", "C.F.", "MOD-")


def chiave_nome(nome):
    """I bollettini scrivono i nomi a volte con gli spazi, a volte senza."""
    return re.sub(r"[^a-z0-9]", "", nome.lower())


def _pdf_arpal(provincia, giorno):
    try:
        return http(ARPAL.format(p=provincia, d=f"{giorno:%Y-%m-%d}"), tentativi=2)
    except NonTrovato:
        return None


def _righe(parole, tolleranza=3):
    righe = []
    for w in sorted(parole, key=lambda w: (w["top"], w["x0"])):
        if righe and abs(righe[-1][0] - w["top"]) <= tolleranza:
            righe[-1][1].append(w)
        else:
            righe.append((w["top"], [w]))
    return [sorted(r, key=lambda w: w["x0"]) for _, r in righe]


def stazioni_liguria(giorno=None):
    """Anagrafica dalla prima pagina dei bollettini: nome, indirizzo, classificazione."""
    import pdfplumber
    giorno = giorno or date.today() - timedelta(days=1)
    out = []
    for p in PROVINCE_LIGURIA:
        pdf = _pdf_arpal(p, giorno) or _pdf_arpal(p, giorno - timedelta(days=1))
        if pdf is None:
            print(f"  ARPAL: bollettino {p} non trovato", file=sys.stderr)
            continue
        with pdfplumber.open(io.BytesIO(pdf)) as doc:
            pg = doc.pages[0]
            parole = pg.extract_words(x_tolerance=1.5)
            intest = {w["text"]: w["x0"] for w in parole if w["text"] in ("STAZIONE", "INDIRIZZO", "CLASSIFICAZIONE")}
            if len(intest) < 3:
                continue
            y0 = next(w["bottom"] for w in parole if w["text"] == "STAZIONE")
            for r in _righe([w for w in parole if w["top"] > y0 + 2]):
                testo = " ".join(w["text"] for w in r)
                if testo.startswith(PIEDE):
                    break
                nome = " ".join(w["text"] for w in r if w["x0"] < intest["INDIRIZZO"] - 2)
                indirizzo = " ".join(w["text"] for w in r if intest["INDIRIZZO"] - 2 <= w["x0"] < intest["CLASSIFICAZIONE"] - 2)
                classe = [w["text"] for w in r if w["x0"] >= intest["CLASSIFICAZIONE"] - 2]
                zona = next((ARPAL_ZONE[c] for c in classe if c in ARPAL_ZONE), None)
                tipo = next((ARPAL_TIPI[c] for c in classe if c in ARPAL_TIPI), None)
                if nome:
                    out.append({"fonte": "ARPAL", "id_regionale": chiave_nome(nome), "nome_stazione": nome,
                                "indirizzo": indirizzo, "provincia": p, "codice_eea": None,
                                "tipo_stazione": tipo, "tipo_zona": zona})
    return pd.DataFrame(out)


def _valori_bollettino(pdf):
    """Dalle pagine "indicatori giornalieri": media 24 ore del PM10 per stazione."""
    import pdfplumber
    valori = []
    with pdfplumber.open(io.BytesIO(pdf)) as doc:
        for pg in doc.pages:
            tabelle = pg.find_tables()
            intest = next((t for t in tabelle if len(t.rows) and len(t.rows[0].cells) == 12), None)
            if intest is None:
                continue
            celle = intest.rows[0].cells
            x_nomi = celle[0][0]
            px0, _, px1, _ = celle[10]  # PM10 media 24 ore (concentrazione, superamenti)
            parole = [w for w in pg.extract_words() if w["top"] > intest.bbox[3]]
            corrente = None
            for r in _righe(parole):
                testo = " ".join(w["text"] for w in r)
                if testo.startswith(PIEDE) or testo == "STAZIONI":
                    corrente = None
                    continue
                etichetta = [w["text"] for w in r if w["x1"] < x_nomi]
                dati = [w for w in r if w["x0"] >= x_nomi]
                if dati:
                    pm = [w["text"] for w in r if w["x0"] >= px0 - 1 and w["x1"] <= px1 + 1]
                    corrente = {"nome": etichetta, "pm10": pm[0] if pm else None}
                    valori.append(corrente)
                elif corrente is not None:
                    corrente["nome"] += etichetta
    out = {}
    for v in valori:
        try:
            out[chiave_nome(" ".join(v["nome"]))] = float(v["pm10"].replace(",", "."))
        except (TypeError, ValueError, AttributeError):
            pass  # "nr" non rilevato, "nd" non disponibile
    return out


def _abbina(chiave, note):
    """Il nome letto nella tabella può avere pezzi in più (note a piè di pagina) o in meno
    (righe spezzate): si sceglie il nome dell'anagrafica più simile."""
    from difflib import SequenceMatcher
    if chiave in note:
        return chiave
    migliore, punteggio = None, 0.0
    for n in note:
        s = SequenceMatcher(None, chiave, n).ratio()
        if chiave.startswith(n) or n.endswith(chiave):
            s += 0.3
        if s > punteggio:
            migliore, punteggio = n, s
    return migliore if punteggio >= 0.6 else chiave


def dati_liguria(giorni=7, note=None):
    note = set(note) if note is not None else set()
    righe = []
    oggi = date.today()
    for k in range(1, giorni + 1):
        g = oggi - timedelta(days=k)
        for p in PROVINCE_LIGURIA:
            pdf = _pdf_arpal(p, g)
            if pdf is None:
                continue
            try:
                for chiave, v in _valori_bollettino(pdf).items():
                    righe.append({"fonte": "ARPAL", "id_regionale": _abbina(chiave, note) if note else chiave,
                                  "data": f"{g:%Y-%m-%d}", "pm10": v})
            except Exception as e:
                print(f"  ARPAL: bollettino {p} del {g} non leggibile ({e})", file=sys.stderr)
    return pd.DataFrame(righe, columns=COLONNE_DATI)


# ---------------------------------------------------------------- tutte insieme

def dati_regionali(anagrafica):
    """Valori giornalieri delle tre regioni, già collegati al codice_stazione dell'anagrafica."""
    if anagrafica is None or "fonte_regionale" not in anagrafica:
        print("  anagrafica senza stazioni regionali: rilancia costruisci_anagrafica.py", file=sys.stderr)
        return pd.DataFrame()
    mappa = anagrafica.dropna(subset=["fonte_regionale"])
    frames = []
    for nome, f in [("Veneto", lambda: dati_veneto(mappa.loc[mappa.fonte_regionale == "ARPAV", "id_regionale"])),
                    ("Sardegna", dati_sardegna),
                    ("Liguria", lambda: dati_liguria(note=mappa.loc[mappa.fonte_regionale == "ARPAL", "id_regionale"]))]:
        try:
            d = f()
            print(f"  {nome}: {len(d)} valori giornalieri")
            frames.append(d)
        except Exception as e:
            print(f"  {nome}: dati non disponibili ({e})", file=sys.stderr)
    if not frames:
        return pd.DataFrame()
    d = pd.concat(frames, ignore_index=True)
    d["id_regionale"] = d["id_regionale"].astype(str)
    chiavi = mappa[["fonte_regionale", "id_regionale", "codice_stazione"]].astype(str)
    d = d.merge(chiavi, left_on=["fonte", "id_regionale"], right_on=["fonte_regionale", "id_regionale"], how="left")
    sconosciute = d.loc[d["codice_stazione"].isna(), ["fonte", "id_regionale"]].drop_duplicates()
    if len(sconosciute):
        print(f"  {len(sconosciute)} stazioni regionali non in anagrafica (rilancia costruisci_anagrafica.py): "
              + ", ".join(sconosciute["fonte"] + ":" + sconosciute["id_regionale"]), file=sys.stderr)
    d = d.dropna(subset=["codice_stazione"])
    d["data"] = pd.to_datetime(d["data"])
    d["punto_campionamento"] = d["fonte"] + ":" + d["id_regionale"]
    return d.drop(columns=["fonte_regionale", "id_regionale"])
