#!/usr/bin/env python3
"""
Da lanciare una volta (o quando compaiono stazioni nuove senza posizione).

Costruisce:
  dati/stazioni_italia.csv   codice, coordinate, tipo, comune, provincia, regione e,
                             per le stazioni di ARPAV, ARPAS e ARPAL, il loro codice regionale
  mappa/fondo_italia.json    confini regionali già proiettati, per la mappa

Fonti:
- coordinate e tipo delle stazioni: copia dei metadati EEA archiviata su Zenodo
  (record 17085064), usata perché il servizio metadati EEA è spesso irraggiungibile;
- stazioni di Veneto, Sardegna e Liguria: anagrafiche delle agenzie regionali
  (vedi fonti_regionali.py). Per la Liguria le coordinate si ricavano dagli indirizzi
  del bollettino con Nominatim (OpenStreetMap), una richiesta al secondo, con cache;
- comuni e regioni: confini ISTAT nella versione di openpolis/geojson-italy.

Ogni stazione regionale viene collegata alla stazione EEA più vicina dello stesso tipo
(entro 300 m se l'agenzia dà le coordinate, entro 1,5 km se vengono dall'indirizzo):
così ha il codice europeo e non viene contata due volte se un giorno arriva anche dall'EEA.
"""

import io
import json
import math
import re
import time
import urllib.parse
from pathlib import Path

import geopandas as gpd
import pandas as pd

import fonte_ispra
import fonti_regionali as fr
import proiezione as proietta
from proiezione import PROJ
from rete import http

QUI = Path(__file__).resolve().parent
ZENODO = "https://zenodo.org/api/records/17085064/files/EEA_stations_meta_table.parquet/content"
OPENPOLIS = "https://raw.githubusercontent.com/openpolis/geojson-italy/master/geojson/"
NOMINATIM = "https://nominatim.openstreetmap.org/search"
CACHE_GEO = QUI / "dati" / "geocodifica_liguria.csv"


def scarica(url):
    return http(url, timeout=300)


# ------------------------------------------------------------------ comuni ISTAT

_comuni = None


def comuni():
    global _comuni
    if _comuni is None:
        print("Scarico i confini dei comuni (ISTAT/openpolis)…")
        c = gpd.read_file(io.BytesIO(scarica(OPENPOLIS + "limits_IT_municipalities.geojson")))
        _comuni = c[["name", "prov_acr", "reg_name", "geometry"]].to_crs(4326)
    return _comuni


def aggiungi_comuni(df):
    """Comune, provincia e regione dalle coordinate."""
    punti = gpd.GeoDataFrame(df.reset_index(drop=True),
                             geometry=gpd.points_from_xy(df.longitudine, df.latitudine), crs=4326)
    j = gpd.sjoin(punti, comuni(), how="left", predicate="within")
    j = j[~j.index.duplicated()]
    # Le stazioni sulla costa possono cadere appena fuori dal poligono: comune più vicino
    fuori = j["name"].isna()
    if fuori.any():
        vicini = gpd.sjoin_nearest(punti[fuori.values].to_crs(PROJ), comuni().to_crs(PROJ), how="left")
        vicini = vicini[~vicini.index.duplicated()]
        j.loc[fuori, ["name", "prov_acr", "reg_name"]] = vicini[["name", "prov_acr", "reg_name"]].values
    j = j.rename(columns={"name": "comune", "prov_acr": "provincia", "reg_name": "regione"})
    return pd.DataFrame(j.drop(columns=["geometry", "index_right"], errors="ignore"))


# ------------------------------------------------------------------ Liguria: indirizzi → coordinate

ABBREVIAZIONI = {"Albisola S.": "Albisola Superiore", "Cairo M.": "Cairo Montenotte",
                 "Vado L.": "Vado Ligure", "Porto Venere": "Portovenere", "Mini Cabina 02": "Genova"}


def comune_da_nome(nome):
    c = re.sub(r"\s+(IM|SV|GE|SP)$", "", nome.split(" - ")[0].strip())
    return ABBREVIAZIONI.get(c, c)


VIE = r"(?:Via|Viale|Piazza|Piazzale|Corso|Largo|Salita|Strada|Località|Loc\.)\s+[^,;]+?(?=\s+(?:e|presso|angolo|all’incrocio|all'incrocio)\s|,|$)"


def candidati_indirizzo(indirizzo):
    """Dalle descrizioni del bollettino ("Aiola tra corso Europa e via San Martino") alle vie."""
    indirizzo = indirizzo or ""
    vie = [re.sub(r"^(Località|Loc\.)\s+", "", v.strip()) for v in re.findall(VIE, indirizzo, flags=re.I)]
    altri = [p.strip() for p in re.split(r",| presso | - ", indirizzo) if p.strip()]
    altri = [p for p in altri if not re.match(r"(presso|vicino|angolo|tra|aiola)\b", p, flags=re.I)
             and len(re.sub(r"[^A-Za-zÀ-ÿ]", "", p)) >= 4 and "metropolitana" not in p.lower()]
    visti, out = set(), []
    for v in vie + altri:
        if v.lower() not in visti:
            visti.add(v.lower())
            out.append(v)
    return out


def nel_comune(lat, lon, comune):
    p = gpd.GeoDataFrame(geometry=gpd.points_from_xy([lon], [lat]), crs=4326)
    j = gpd.sjoin(p, comuni(), how="left", predicate="within")
    return isinstance(j["name"].iloc[0], str) and j["name"].iloc[0].lower() == comune.lower()


def nominatim(**parametri):
    time.sleep(1.1)  # regole d'uso di Nominatim: al massimo una richiesta al secondo
    q = {"format": "json", "limit": 3, "countrycodes": "it", **parametri}
    return json.loads(http(f"{NOMINATIM}?" + urllib.parse.urlencode(q)))


def geocodifica_liguria(staz):
    cache = pd.read_csv(CACHE_GEO) if CACHE_GEO.exists() else pd.DataFrame(
        columns=["id_regionale", "latitudine", "longitudine", "precisione", "trovato"])
    nuove = staz[~staz.id_regionale.isin(cache.id_regionale)]
    righe = []
    for s in nuove.itertuples():
        comune = comune_da_nome(s.nome_stazione)
        esito = {"id_regionale": s.id_regionale, "latitudine": None, "longitudine": None,
                 "precisione": None, "trovato": None}
        tentativi = []
        for v in candidati_indirizzo(s.indirizzo):
            tentativi += [dict(street=v, city=comune, state="Liguria", country="Italia"),
                          dict(q=f"{v}, {comune}, Liguria")]
        for par in tentativi:
            for r in nominatim(**par):
                lat, lon = float(r["lat"]), float(r["lon"])
                if nel_comune(lat, lon, comune):
                    esito.update(latitudine=lat, longitudine=lon, precisione="indirizzo",
                                 trovato=r["display_name"][:120])
                    break
            if esito["precisione"]:
                break
        if not esito["precisione"]:
            for r in nominatim(city=comune, state="Liguria", country="Italia"):
                esito.update(latitudine=float(r["lat"]), longitudine=float(r["lon"]), precisione="comune",
                             trovato=r["display_name"][:120])
                break
        print(f"  {s.nome_stazione}: {esito['precisione'] or 'non trovata'}")
        righe.append(esito)
    if righe:
        cache = pd.concat([cache, pd.DataFrame(righe)], ignore_index=True)
        cache.to_csv(CACHE_GEO, index=False)
    out = staz.drop(columns=["latitudine", "longitudine"], errors="ignore").merge(cache, on="id_regionale", how="left")
    out["comune_atteso"] = out["nome_stazione"].map(comune_da_nome)
    return out


# ------------------------------------------------------------------ collegamento alle stazioni EEA

def distanza_m(lat1, lon1, lat2, lon2):
    p = math.pi / 180
    a = (math.sin((lat2 - lat1) * p / 2) ** 2 +
         math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lon2 - lon1) * p / 2) ** 2)
    return 12742000 * math.asin(math.sqrt(a))


def collega(reg, eea):
    """Assegna a ogni stazione regionale un codice EEA, se c'è una stazione EEA vicina e compatibile."""
    reg = reg.reset_index(drop=True).copy()
    reg["codice_stazione"] = None
    usati = set()
    # 1. codice europeo dichiarato dall'agenzia
    for i, r in reg.iterrows():
        if isinstance(r.codice_eea, str) and r.codice_eea in set(eea.codice_stazione):
            reg.at[i, "codice_stazione"] = r.codice_eea
            usati.add(r.codice_eea)
    # 2. stazione EEA più vicina, dello stesso tipo se il tipo è noto
    def compatibili(r):
        for e in eea.itertuples():
            if abs(e.latitudine - r.latitudine) > 0.06 or abs(e.longitudine - r.longitudine) > 0.08:
                continue
            if isinstance(r.tipo_stazione, str) and isinstance(e.tipo_stazione, str) and r.tipo_stazione != e.tipo_stazione:
                continue
            yield e, distanza_m(r.latitudine, r.longitudine, e.latitudine, e.longitudine)

    coppie = []
    for i, r in reg[reg.codice_stazione.isna() & reg.latitudine.notna()].iterrows():
        prec = r.get("precisione")
        if prec == "comune":
            # posizione nota solo al centro del comune: si collega solo se nel comune
            # c'è una sola stazione EEA compatibile
            nel = [(e, d) for e, d in compatibili(r) if e.comune == r.get("comune_atteso")]
            if len(nel) == 1:
                coppie.append((nel[0][1], i, nel[0][0].codice_stazione))
            continue
        soglia = 1500 if prec == "indirizzo" else 300
        coppie += [(d, i, e.codice_stazione) for e, d in compatibili(r) if d <= soglia]
    for d, i, cod in sorted(coppie):
        if reg.at[i, "codice_stazione"] is None and cod not in usati:
            reg.at[i, "codice_stazione"] = cod
            usati.add(cod)
    return reg


def anagrafica():
    print("Scarico le coordinate delle stazioni (Zenodo)…")
    meta = pd.read_parquet(io.BytesIO(scarica(ZENODO)))
    eea = meta[meta["Countrycode"] == "IT"].rename(columns={
        "Air.Quality.Station.EoI.Code": "codice_stazione",
        "Station.Type": "tipo_stazione",
        "Station.Area": "tipo_zona",
        "Longitude": "longitudine",
        "Latitude": "latitudine",
    }).drop(columns="Countrycode").drop_duplicates("codice_stazione")

    eea = aggiungi_comuni(eea)[["codice_stazione", "tipo_stazione", "tipo_zona", "longitudine",
                                "latitudine", "comune"]]

    print("Scarico le anagrafiche regionali (ARPAV, ARPAS, ARPAL)…")
    liguria = fr.stazioni_liguria()
    print(f"  Liguria: {len(liguria)} stazioni; cerco le coordinate dagli indirizzi…")
    liguria = geocodifica_liguria(liguria)
    reg = pd.concat([fr.stazioni_veneto(), fr.stazioni_sardegna(), liguria], ignore_index=True)
    reg = collega(reg, eea)
    print(f"  {reg.codice_stazione.notna().sum()} stazioni regionali su {len(reg)} collegate a una stazione EEA")

    reg = reg.rename(columns={"fonte": "fonte_regionale"})
    reg["id_regionale"] = reg["id_regionale"].astype(str)
    collegate = reg[reg.codice_stazione.notna()].drop_duplicates("codice_stazione")
    nuove = reg[reg.codice_stazione.isna() & reg.latitudine.notna()].copy()
    nuove["codice_stazione"] = nuove.fonte_regionale + "-" + nuove.id_regionale
    senza = reg[reg.codice_stazione.isna() & reg.latitudine.isna()]
    for r in senza.itertuples():
        print(f"  ATTENZIONE: {r.fonte_regionale} {r.nome_stazione} senza coordinate, esclusa")

    # stazioni EEA: aggiungo nome e codice regionale di quelle collegate
    extra = ["nome_stazione", "fonte_regionale", "id_regionale"]
    eea = eea.merge(collegate[["codice_stazione"] + extra], on="codice_stazione", how="left")
    # il tipo dichiarato dall'agenzia vale se l'EEA non lo dà
    tipi = collegate.set_index("codice_stazione")[["tipo_stazione", "tipo_zona"]]
    eea = eea.set_index("codice_stazione")
    eea[["tipo_stazione", "tipo_zona"]] = eea[["tipo_stazione", "tipo_zona"]].fillna(tipi)
    eea = eea.reset_index()

    nuove["posizione"] = nuove.get("precisione").map(
        {"indirizzo": "dall'indirizzo", "comune": "centro del comune, approssimata"}).fillna("dell'agenzia regionale")
    eea["posizione"] = "EEA"
    colonne = ["codice_stazione", "tipo_stazione", "tipo_zona", "longitudine", "latitudine", "posizione"] + extra
    tutte = pd.concat([eea[colonne], nuove[colonne]], ignore_index=True)

    # stazioni ISPRA: aggiungono i nomi e le stazioni che mancano nella copia EEA
    print("Scarico l'anagrafica delle stazioni ISPRA…")
    try:
        ispra = fonte_ispra.stazioni_ispra()
        nomi = ispra.set_index("codice_stazione")["nome_stazione"]
        tutte["nome_stazione"] = tutte["nome_stazione"].fillna(tutte["codice_stazione"].map(nomi))
        mancanti = ispra[~ispra.codice_stazione.isin(tutte.codice_stazione)].assign(posizione="ISPRA")
        tutte = pd.concat([tutte, mancanti], ignore_index=True)
        print(f"  {len(mancanti)} stazioni aggiunte da ISPRA")
    except Exception as e:
        print(f"  anagrafica ISPRA non disponibile ({e})")
    tutte = aggiungi_comuni(tutte).drop_duplicates("codice_stazione")

    out = QUI / "dati" / "stazioni_italia.csv"
    out.parent.mkdir(exist_ok=True)
    tutte.to_csv(out, index=False)
    print(f"  {len(tutte)} stazioni in {out}, di cui {len(nuove)} solo regionali")
    for f, n in reg.groupby("fonte_regionale").size().items():
        print(f"    {f}: {n} stazioni")


def fondo():
    print("Preparo i confini regionali per la mappa…")
    reg = gpd.read_file(io.BytesIO(scarica(OPENPOLIS + "limits_IT_regions.geojson"))).to_crs(4326)
    reg = reg.to_crs(PROJ)
    reg["geometry"] = reg.geometry.simplify(800)  # metri: abbastanza per una mappa nazionale
    def path(geom):
        parti = []
        poligoni = getattr(geom, "geoms", [geom])
        for p in poligoni:
            if p.area < 3e6:  # isolotti sotto i 3 km² non si vedrebbero
                continue
            for anello in [p.exterior, *p.interiors]:
                xy = [proietta.da_metri(x, y) for x, y in anello.coords]
                parti.append("M" + "L".join(f"{x:.1f},{y:.1f}" for x, y in xy) + "Z")
        return "".join(parti)

    dati = {
        "larghezza": proietta.LARGHEZZA,
        "altezza": proietta.ALTEZZA,
        "regioni": [path(g) for g in reg.geometry],
    }
    out = QUI / "mappa" / "fondo_italia.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(dati, separators=(",", ":")))
    print(f"  {out} ({out.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    anagrafica()
    fondo()
