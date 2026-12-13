# PM10 in Italia, centralina per centralina

Mappa aggiornata ogni giorno con la media giornaliera di PM10 misurata dalle centraline
italiane il giorno precedente: **https://easyinve.github.io/pm10-italia/**

## Fonti

Per ogni stazione e giorno si usa una sola fonte, in quest'ordine:

1. **EEA**, Agenzia europea dell'ambiente: dataset E2a "up-to-date", non validato, anno in corso.
2. **ISPRA**: servizio pubblico del cruscotto "Dati in tempo quasi reale", solo il giorno precedente.
3. **Agenzie regionali** per le regioni che non trasmettono ogni giorno:
   ARPAV (Veneto), ARPAS (Sardegna), ARPAL (Liguria, dai bollettini PDF).

Sono dati provvisori, non ancora validati. Le medie giornaliere oltre 1000 µg/m³ o negative
vengono scartate, quelle oltre 300 sono segnate come da controllare.

I giudizi sulla qualità dell'aria seguono le soglie dell'indice di ARPA Lombardia,
applicate al solo PM10: molto buona fino a 20, buona 21-35, accettabile 36-50,
scarsa 51-100 (oltre il limite giornaliero Ue), pessima oltre 100.

## Dati

Pubblicati insieme alla mappa:

- [ultimo giorno](https://easyinve.github.io/pm10-italia/dati/pm10_italia_ultimo_giorno.csv)
- [archivio giornaliero](https://easyinve.github.io/pm10-italia/dati/pm10_italia_giornaliero.csv.gz)
  dal 1° gennaio 2026, una riga per punto di misura e giorno

L'archivio è conservato anche come allegato della release
[`archivio`](https://github.com/Easyinve/pm10-italia/releases/tag/archivio): ISPRA e le agenzie
regionali danno solo gli ultimi giorni, quindi lo storico si costruisce un giorno alla volta.

## Come funziona

Il workflow [`aggiorna.yml`](.github/workflows/aggiorna.yml) gira due volte al giorno:

1. scarica l'archivio dalla release;
2. lancia `pm10_italia.py`, che aggiorna l'archivio e rigenera la mappa;
3. ricarica l'archivio nella release e pubblica mappa e CSV su GitHub Pages.

In locale:

```bash
pip install -r requirements.txt
python3 pm10_italia.py
```

`costruisci_anagrafica.py` ricostruisce `dati/stazioni_italia.csv` (coordinate, comune,
provincia e regione di ogni stazione). Si lancia a mano quando compaiono stazioni nuove:

```bash
pip install -r requirements-anagrafica.txt
python3 costruisci_anagrafica.py
```
