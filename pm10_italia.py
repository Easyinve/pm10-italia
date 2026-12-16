#!/usr/bin/env python3
"""
Scarica i dati PM10 di tutte le centraline italiane dall'Agenzia europea
dell'ambiente (EEA, dataset E2a "up-to-date", non validato) e li unisce in
un CSV giornaliero con le anagrafiche delle stazioni. Aggiunge il giorno precedente dal
servizio pubblico di ISPRA (fonte_ispra.py) e, per Veneto, Sardegna e Liguria, i dati di ARPAV,
ARPAS e ARPAL (fonti_regionali.py). Per ogni stazione e giorno vale una sola fonte:
prima l'EEA, poi ISPRA, poi le agenzie regionali.

Uso:
    python3 pm10_italia.py                 # aggiorna i file in ./dati
    python3 pm10_italia.py --out /percorso # cartella di output diversa

Output (nella cartella di output):
    pm10_italia_giornaliero.csv  archivio storico, una riga per stazione/giorno
    pm10_italia_ultimo_giorno.csv solo l'ultimo giorno disponibile
    metadati_stazioni.csv         anagrafiche EEA (copia locale, usata se
                                  il server dei metadati non risponde)

Note:
- Il dataset E2a copre solo l'anno in corso: lo script conserva i dati già
  scaricati in passato e sovrascrive solo i giorni ripresi dall'EEA, così
  l'archivio cresce nel tempo.
- Alcune stazioni inviano solo valori orari: per loro si calcola la media
  giornaliera, valida se ci sono almeno 18 ore valide (75%, come da norma UE).
- Si tengono solo i valori con Validity > 0 (1 valido, 2 sotto il limite di
  rilevabilità, 3 valido ma con dati sostitutivi); -1 e -99 sono scartati.
"""

import argparse
import io
import json
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import pandas as pd

import fonte_ispra
import fonti_regionali
from rete import http

QUI = Path(__file__).resolve().parent
API = "https://eeadmz1-downloads-api-appservice.azurewebsites.net"
METADATA_URL = (
    "https://discomap.eea.europa.eu/App/AQViewer/download"
    "?fqn=Airquality_Dissem.b2g.measurements&f=csv"
)
PAESE = "IT"
INQUINANTE = "PM10"
DATASET_E2A = 1  # 1 = up-to-date non validato, 2 = E1a validato
ORE_MINIME = 18
PM10_MAX = 1000       # µg/m³: sopra, la media giornaliera è un errore di misura
PM10_SOSPETTO = 300   # µg/m³: sopra, il valore resta ma è segnato da controllare
# "NA" è la sigla della provincia di Napoli: pandas la leggerebbe come valore mancante
SENZA_NA = {"keep_default_na": False, "na_values": [""]}
FONTI_REGIONALI = {"ARPAV": "Veneto", "ARPAS": "Sardegna", "ARPAL": "Liguria"}


def pulisci(out):
    """Dati non validati: scarto i valori impossibili e segnalo quelli molto alti."""
    impossibili = (out["pm10"] < 0) | (out["pm10"] > PM10_MAX)
    if impossibili.any():
        print(f"  scartati {impossibili.sum()} valori giornalieri impossibili (<0 o >{PM10_MAX})")
    out = out[~impossibili].copy()
    out["da_controllare"] = out["pm10"] > PM10_SOSPETTO
    return out


def priorita(fonte):
    fonte = str(fonte)
    return 0 if fonte.startswith("EEA") else 1 if fonte == "ISPRA" else 2


def una_fonte_per_stazione(df):
    """Per ogni stazione e giorno si tiene una sola fonte: EEA (coerente con lo storico),
    poi ISPRA, poi le agenzie regionali. I punti di misura della stessa fonte restano tutti."""
    if df.empty:
        return df
    r = df["fonte"].map(priorita)
    migliore = r.groupby([df["codice_stazione"], df["data"]], dropna=False).transform("min")
    return df[r == migliore]


def elenco_file():
    corpo = {
        "countries": [PAESE],
        "cities": [],
        "pollutants": [INQUINANTE],
        "dataset": DATASET_E2A,
        "source": "API",
        "dateTimeStart": None,
        "dateTimeEnd": None,
        "aggregationType": None,
    }
    testo = http(f"{API}/ParquetFile/urls", corpo).decode("utf-8-sig")
    righe = [r.strip() for r in testo.splitlines()]
    return [r for r in righe if r.startswith("http")]


def scarica_parquet(url):
    return pd.read_parquet(io.BytesIO(http(url)))


def scarica_tutto(urls, workers=16):
    frames, errori = [], []
    with ThreadPoolExecutor(workers) as ex:
        futuri = {ex.submit(scarica_parquet, u): u for u in urls}
        for n, f in enumerate(as_completed(futuri), 1):
            try:
                frames.append(f.result())
            except Exception as e:
                errori.append((futuri[f], e))
            if n % 100 == 0 or n == len(urls):
                print(f"  scaricati {n}/{len(urls)}")
    if errori:
        print(f"  ATTENZIONE: {len(errori)} file non scaricati", file=sys.stderr)
        for u, e in errori[:10]:
            print(f"    {u}: {e}", file=sys.stderr)
    return pd.concat(frames, ignore_index=True)


def media_giornaliera(raw):
    df = raw.copy()
    df["valore"] = pd.to_numeric(df["Value"].astype(str), errors="coerce")
    df = df[(df["Validity"] > 0) & (df["valore"] > -9000)]
    df["data"] = df["Start"].dt.normalize()
    chiavi = ["Samplingpoint", "data"]

    giorn = df[df["AggType"] == "day"]
    giorn = (
        giorn.groupby(chiavi)
        .agg(pm10=("valore", "mean"), verifica=("Verification", "max"))
        .reset_index()
        .assign(fonte="EEA giornaliero", ore_valide=pd.NA)
    )

    orari = df[df["AggType"] == "hour"]
    orari = (
        orari.groupby(chiavi)
        .agg(pm10=("valore", "mean"), ore_valide=("valore", "size"),
             verifica=("Verification", "max"))
        .reset_index()
    )
    orari = orari[orari["ore_valide"] >= ORE_MINIME].assign(fonte="EEA media oraria")

    # Se un punto ha sia il dato giornaliero sia quello orario, vince il giornaliero
    out = pd.concat([giorn, orari], ignore_index=True)
    out = out.drop_duplicates(chiavi, keep="first")

    out = pulisci(out)

    sp =out["Samplingpoint"].str.removeprefix(f"{PAESE}/SPO.")
    out["codice_stazione"] = sp.str.split("_").str[0]
    out["punto_campionamento"] = out.pop("Samplingpoint")
    out["pm10"] = out["pm10"].round(1)
    out["verifica"] = out["verifica"].map({1: "verificato", 2: "preliminare", 3: "non verificato"})
    return out


def carica_metadati(cartella):
    cache = cartella / "metadati_stazioni.csv"
    try:
        print("Scarico le anagrafiche delle stazioni…")
        testo = http(METADATA_URL, timeout=300, tentativi=3).decode("utf-8-sig")
        if testo.lstrip().startswith("<"):
            raise RuntimeError("il server ha restituito una pagina HTML (servizio non disponibile)")
        meta = pd.read_csv(io.StringIO(testo), sep=None, engine="python")
        meta.to_csv(cache, index=False)
    except Exception as e:
        print(f"  anagrafiche non disponibili: {e}", file=sys.stderr)
        if not cache.exists():
            print("  nessuna copia locale: uso solo dati/stazioni_italia.csv", file=sys.stderr)
            return None
        print(f"  uso la copia locale {cache}", file=sys.stderr)
        meta = pd.read_csv(cache)
    return stazioni_da_metadati(meta)


def stazioni_da_metadati(meta):
    def col(*parole):
        for c in meta.columns:
            k = c.lower().replace(" ", "").replace("_", "")
            if all(p in k for p in parole):
                return c
        return None

    c_eoi = col("station", "eoi") or col("eoicode")
    if c_eoi is None:
        print("  colonna del codice stazione non trovata nei metadati", file=sys.stderr)
        return None
    mappa = {
        c_eoi: "codice_stazione",
        col("station", "name"): "nome_stazione",
        col("municipality") or col("city"): "comune",
        col("longitude"): "longitudine",
        col("latitude"): "latitudine",
        col("altitude"): "altitudine",
        col("station", "type"): "tipo_stazione",
        col("station", "area"): "tipo_zona",
        col("network"): "rete",
    }
    mappa = {k: v for k, v in mappa.items() if k is not None}
    paese = col("country")
    if paese:
        meta = meta[meta[paese].astype(str).str.upper().isin([PAESE, "ITALY"])]
    st = meta[list(mappa)].rename(columns=mappa)
    for c in ("tipo_stazione", "tipo_zona"):
        if c in st:  # gli URI del vocabolario EEA diventano solo l'ultima parte
            st[c] = st[c].astype(str).str.rsplit("/", n=1).str[-1]
    return st.drop_duplicates("codice_stazione")


def carica_anagrafica_locale():
    """Anagrafica costruita da costruisci_anagrafica.py (coordinate, comune, provincia, regione)."""
    f = QUI / "dati" / "stazioni_italia.csv"
    if not f.exists():
        print(f"  manca {f}: lancia prima costruisci_anagrafica.py", file=sys.stderr)
        return None
    return pd.read_csv(f, **SENZA_NA)


def unisci_anagrafiche(locale, eea):
    """Vince l'anagrafica locale; quella EEA, se c'è, aggiunge nomi e stazioni nuove."""
    if locale is None:
        return eea
    if eea is None:
        return locale
    eea = eea.drop(columns=[c for c in ("comune",) if c in eea])
    return (locale.set_index("codice_stazione")
            .combine_first(eea.set_index("codice_stazione"))
            .reset_index())


MESI = ["gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio",
        "agosto", "settembre", "ottobre", "novembre", "dicembre"]
TIPI = {"traffic": "di traffico", "background": "di fondo", "industrial": "industriale"}
ZONE = {"urban": "zona urbana", "suburban": "zona suburbana", "rural": "zona rurale",
        "rural-nearcity": "zona rurale", "rural-regional": "zona rurale", "rural-remote": "zona rurale"}
LIMITE_UE = 50


def giorno_it(d, anno=False):
    return f"{d.day} {MESI[d.month - 1]}" + (f" {d.year}" if anno else "")


def scrivi_mappa(tutto, giorno, stazioni):
    """Riempie mappa/modello.html con i dati del giorno e scrive mappa/pm10_mappa.html."""
    import html
    import proiezione

    cartella = QUI / "mappa"
    del_giorno = una_fonte_per_stazione(tutto[tutto["data"] == giorno])
    regionali = [f for f in FONTI_REGIONALI if f in set(del_giorno["fonte"])]
    g = (del_giorno
         .groupby("codice_stazione")
         .agg(pm10=("pm10", "mean"), dubbio=("da_controllare", "any"))
         .reset_index()
         .merge(stazioni, on="codice_stazione", how="left"))
    senza_posizione = int(g["latitudine"].isna().sum())
    g = g.dropna(subset=["latitudine", "longitudine"])
    g["v"] = g["pm10"].round().astype(int)

    punti = []
    for r in g.itertuples():
        x, y = proiezione.da_gradi(r.longitudine, r.latitudine)
        tipo = TIPI.get(str(getattr(r, "tipo_stazione", "")), "")
        zona = ZONE.get(str(getattr(r, "tipo_zona", "")), "")
        descr = ", ".join(p for p in [f"Stazione {tipo}" if tipo else "", zona] if p)
        punti.append({
            "x": round(x, 1), "y": round(y, 1), "v": int(r.v),
            "comune": r.comune if isinstance(r.comune, str) else r.codice_stazione,
            "prov": r.provincia if isinstance(getattr(r, "provincia", None), str) else "",
            "tipo": descr, "dubbio": bool(r.dubbio),
            "approx": str(getattr(r, "posizione", "")).startswith("centro"),
        })

    tot = len(g)
    sopra = int((g["v"] > LIMITE_UE).sum())
    gg = giorno_it(giorno)
    pessime = int((g["v"] > 100).sum())
    giudizio = "scarsa o pessima" if pessime else "scarsa"
    if sopra == 0:
        titolo = f"Il {gg} la qualità dell'aria è stata almeno accettabile in tutte le {tot} centraline"
    elif sopra == 1:
        titolo = f"Il {gg} la qualità dell'aria è stata {giudizio} in una centralina su {tot}"
    else:
        titolo = f"Il {gg} la qualità dell'aria è stata {giudizio} in {sopra} centraline su {tot}"
    sommario = ("Giudizio sulla qualità dell'aria in base alla media giornaliera delle polveri sottili PM10, "
                f"in microgrammi per metro cubo. Oltre {LIMITE_UE}, il limite fissato dall'Ue, la qualità è scarsa")
    top = g.sort_values("v", ascending=False).iloc[0]
    aria = (f"Mappa delle {tot} centraline italiane che hanno misurato il PM10 il {gg}: in {sopra} la qualità "
            f"dell'aria è stata scarsa o pessima, cioè oltre il limite di {LIMITE_UE} microgrammi per metro cubo. "
            f"Il valore più alto, {top.v}, è stato misurato a {top.comune}.")
    note = [
        "Dati provvisori, non ancora validati dalle agenzie regionali per l'ambiente. "
        "Dove una stazione ha più strumenti si mostra la media.",
        ("I giudizi seguono le soglie dell'indice di qualità dell'aria di ARPA Lombardia, qui applicate solo al PM10; "
         "la classe più alta, che ARPA chiama «molto scarsa», qui è «pessima»."),
        f"Il limite di {LIMITE_UE} microgrammi per metro cubo non va superato più di 35 volte in un anno.",
    ]
    tutte = stazioni["regione"].dropna().unique() if "regione" in stazioni else []
    mancanti = sorted({r.split("/")[0] for r in tutte} - {r.split("/")[0] for r in g["regione"].dropna()})
    if mancanti:
        elenco = mancanti[0] if len(mancanti) == 1 else ", ".join(mancanti[:-1]) + " e " + mancanti[-1]
        note.append(f"Non ci sono dati per {elenco}: alcune regioni pubblicano i dati con giorni di ritardo.")
    if regionali:
        regioni = [FONTI_REGIONALI[f] for f in regionali]
        elenco = regioni[0] if len(regioni) == 1 else ", ".join(regioni[:-1]) + " e " + regioni[-1]
        note.append(f"Per {elenco} i dati vengono dalle agenzie regionali per l'ambiente, "
                    "che non li trasmettono all'EEA ogni giorno.")
    if senza_posizione:
        n = senza_posizione
        note.append(f"Non {'compare' if n == 1 else 'compaiono'} {n} "
                    f"{'centralina' if n == 1 else 'centraline'} di cui non si conosce la posizione.")

    def js(o):
        return json.dumps(o, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")

    pagina = (cartella / "modello.html").read_text()
    sostituzioni = {
        "__TITOLO__": html.escape(titolo),
        "__SOMMARIO__": html.escape(sommario),
        "__ARIA__": html.escape(aria),
        "__NOTE__": "".join(f"<p>{html.escape(t)}</p>" for t in note),
        "__AGGIORNATO__": giorno_it(pd.Timestamp.now(), anno=True),
        "__FONTE__": html.escape(", ".join(["Agenzia europea dell'ambiente (EEA)"]
                                           + (["ISPRA"] if "ISPRA" in set(del_giorno["fonte"]) else [])
                                           + regionali)),
        "__LOGO__": (cartella / "logo-ilpost.datauri.txt").read_text().strip(),
        "__FONDO__": (cartella / "fondo_italia.json").read_text().strip(),
        "__DATI__": js({"giorno": f"{giorno:%Y-%m-%d}", "stazioni": punti}),
    }
    for k, v in sostituzioni.items():
        pagina = pagina.replace(k, v)
    out = cartella / "pm10_mappa.html"
    out.write_text(pagina)
    return out


def unisci_archivio(nuovi, file_archivio):
    chiavi = ["punto_campionamento", "data"]
    if file_archivio.exists():
        vecchi = pd.read_csv(file_archivio, parse_dates=["data"], **SENZA_NA)
        vecchi = vecchi[[c for c in nuovi.columns if c in vecchi.columns]]
        # etichette usate prima che arrivassero i dati regionali
        vecchi["fonte"] = vecchi["fonte"].replace({"giornaliero": "EEA giornaliero", "media oraria": "EEA media oraria"})
        tutti = pd.concat([nuovi, vecchi], ignore_index=True)
        tutti = tutti.drop_duplicates(chiavi, keep="first")
    else:
        tutti = nuovi
    return tutti.sort_values(["data", "codice_stazione", "punto_campionamento"])


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", default=Path(__file__).resolve().parent / "dati", type=Path)
    args = p.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    print("Chiedo all'EEA l'elenco dei file PM10 italiani…")
    urls = elenco_file()
    print(f"  {len(urls)} punti di campionamento")
    raw = scarica_tutto(urls)
    giorn = media_giornaliera(raw)

    stazioni = unisci_anagrafiche(carica_anagrafica_locale(), carica_metadati(args.out))
    if stazioni is not None:
        giorn = giorn.merge(stazioni, on="codice_stazione", how="left")
        senza = giorn.loc[giorn["latitudine"].isna(), "codice_stazione"].nunique() if "latitudine" in giorn else 0
        if senza:
            print(f"  {senza} stazioni senza coordinate nei metadati")

    print("Scarico da ISPRA i dati del giorno precedente…")
    try:
        isp = pulisci(fonte_ispra.dati_ispra())
        isp["pm10"] = isp["pm10"].round(1)
        isp["verifica"] = "non verificato"
        if stazioni is not None:
            isp = isp.merge(stazioni, on="codice_stazione", how="left")
        print(f"  {len(isp)} stazioni, giorno {isp['data'].max():%d/%m/%Y}" if len(isp) else "  nessun dato")
        giorn = una_fonte_per_stazione(pd.concat([giorn, isp], ignore_index=True))
    except Exception as e:
        print(f"  ISPRA non disponibile ({e})", file=sys.stderr)

    print("Scarico i dati delle agenzie regionali (ARPAV, ARPAS, ARPAL)…")
    reg = fonti_regionali.dati_regionali(stazioni)
    if len(reg):
        reg = pulisci(reg)
        reg["pm10"] = reg["pm10"].round(1)
        reg["verifica"] = reg["fonte"].map({"ARPAL": "prima validazione"}).fillna("non verificato")
        reg = reg.merge(stazioni, on="codice_stazione", how="left")
        giorn = una_fonte_per_stazione(pd.concat([giorn, reg], ignore_index=True))

    ordine = ["data", "codice_stazione", "nome_stazione", "comune", "provincia", "regione", "pm10",
              "da_controllare", "fonte", "ore_valide", "verifica", "tipo_stazione", "tipo_zona",
              "latitudine", "longitudine", "posizione", "altitudine", "rete", "punto_campionamento"]
    giorn = giorn[[c for c in ordine if c in giorn.columns]]

    archivio = args.out / "pm10_italia_giornaliero.csv"
    tutto = una_fonte_per_stazione(unisci_archivio(giorn, archivio))
    tutto.to_csv(archivio, index=False, date_format="%Y-%m-%d")

    # Ultimo giorno "completo": il più recente con almeno tre quarti dei punti di misura
    # di un giorno tipico degli ultimi dieci (oggi e ieri di solito sono ancora parziali)
    per_giorno = tutto.groupby("data").size()
    soglia = per_giorno.tail(10).median() * 0.75
    ultimo = per_giorno[per_giorno >= soglia].index.max()
    tutto[tutto["data"] == ultimo].to_csv(
        args.out / "pm10_italia_ultimo_giorno.csv", index=False, date_format="%Y-%m-%d")

    print(f"\nFatto. Archivio: {len(tutto)} righe, dal {tutto['data'].min():%d/%m/%Y} "
          f"al {tutto['data'].max():%d/%m/%Y}")
    print(f"Ultimo giorno completo: {ultimo:%d/%m/%Y}, "
          f"{(tutto['data'] == ultimo).sum()} punti di misura con un valore")
    print(f"File in {args.out}")

    if stazioni is not None and "latitudine" in stazioni:
        mappa = scrivi_mappa(tutto, ultimo, stazioni)
        print(f"Mappa: {mappa}")
    else:
        print("Mappa non aggiornata: mancano le coordinate delle stazioni", file=sys.stderr)


if __name__ == "__main__":
    main()
