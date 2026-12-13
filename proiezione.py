"""Proiezione comune a fondo della mappa e stazioni (Mercatore trasversa centrata sull'Italia)."""

from pyproj import Transformer

PROJ = "+proj=tmerc +lat_0=42 +lon_0=12.5 +k=1 +x_0=0 +y_0=0 +ellps=WGS84 +units=m +no_defs"
_T = Transformer.from_crs("EPSG:4326", PROJ, always_xy=True)

# Riquadro dell'Italia (da Aosta a Lampedusa, dal confine francese a Otranto)
_LON = (6.55, 18.6)
_LAT = (35.45, 47.15)
_bordo = [(lo, la) for lo in (_LON[0] + i * (_LON[1] - _LON[0]) / 20 for i in range(21))
          for la in (_LAT[0] + j * (_LAT[1] - _LAT[0]) / 20 for j in range(21))]
_xs, _ys = zip(*(_T.transform(lo, la) for lo, la in _bordo))
_X0, _X1, _Y0, _Y1 = min(_xs), max(_xs), min(_ys), max(_ys)

LARGHEZZA = 1000
_SCALA = LARGHEZZA / (_X1 - _X0)
ALTEZZA = round((_Y1 - _Y0) * _SCALA)


def da_metri(x, y):
    """Da metri proiettati a unità del viewBox (y verso il basso)."""
    return (x - _X0) * _SCALA, (_Y1 - y) * _SCALA


def da_gradi(lon, lat):
    return da_metri(*_T.transform(lon, lat))
