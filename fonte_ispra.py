"""
PM10 giornaliero del giorno precedente dal servizio ArcGIS pubblico di ISPRA
(cruscotto "Dati in tempo quasi reale", sinacloud.isprambiente.it).

Sono gli stessi dati che le regioni mandano a ISPRA e che ISPRA gira all'EEA, ma qui
arrivano prima e per più stazioni. Il servizio dà solo l'ultimo giorno: lo storico si
costruisce lanciando lo script ogni giorno.
"""

import sys
import urllib.parse

import pandas as pd

from rete import http_json

SERVIZIO = ("https://sinacloud.isprambiente.it/arcgisadv/rest/services/"
            "Particulate_matter10_informambiente/MapServer")
GIORNALIERO = SERVIZIO + "/2"   # "Particulate matter 10 Giornaliero giorno precedente"
STAZIONI = SERVIZIO + "/1"      # "Stazioni PM10"
CAMPIONI_MINIMI = {"ORARIA": 18, "BI-ORARIA": 9, "GIORNALIERA": 1}  # 75% del giorno


def _interroga(url, campi):
    righe, offset = [], 0
    while True:
        q = urllib.parse.urlencode({"where": "1=1", "outFields": campi, "returnGeometry": "false",
                                    "f": "json", "resultOffset": offset, "resultRecordCount": 2000})
        d = http_json(f"{url}/query?{q}")
        if "error" in d:
            raise RuntimeError(f"ISPRA: {d['error']}")
        righe += [f["attributes"] for f in d.get("features", [])]
        if not d.get("exceededTransferLimit"):
            return pd.DataFrame(righe)
        offset += 2000


def stazioni_ispra():
    """Anagrafica: codice europeo, nome e coordinate (per costruisci_anagrafica.py)."""
    d = _interroga(STAZIONI, "station_eu_code,station_name,station_lat,station_lon")
    return pd.DataFrame({
        "codice_stazione": d["station_eu_code"],
        # alcuni nomi hanno le lettere accentate sostituite da "?": meglio non usarli
        "nome_stazione": d["station_name"].where(~d["station_name"].str.contains(r"\?", na=False)),
        "latitudine": d["station_lat"], "longitudine": d["station_lon"],
    }).dropna(subset=["codice_stazione"]).drop_duplicates("codice_stazione")


def dati_ispra():
    d = _interroga(GIORNALIERO, "station_eu_code,data_record,data_record_value,frequence,num_samples")
    if d.empty:
        return pd.DataFrame(columns=["fonte", "codice_stazione", "data", "pm10", "ore_valide", "punto_campionamento"])
    minimo = d["frequence"].map(CAMPIONI_MINIMI).fillna(1)
    pochi = d["num_samples"].fillna(0) < minimo
    if pochi.any():
        print(f"  ISPRA: scartati {pochi.sum()} valori con troppe misure mancanti", file=sys.stderr)
    d = d[~pochi]
    return pd.DataFrame({
        "fonte": "ISPRA",
        "codice_stazione": d["station_eu_code"],
        # data_record è la mezzanotte del giorno, in millisecondi
        "data": pd.to_datetime(d["data_record"], unit="ms").dt.normalize(),
        "pm10": pd.to_numeric(d["data_record_value"], errors="coerce"),
        "ore_valide": d["num_samples"].where(d["frequence"] == "ORARIA"),
        "punto_campionamento": "ISPRA:" + d["station_eu_code"],
    }).dropna(subset=["pm10"])
