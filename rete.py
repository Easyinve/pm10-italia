"""Download con tentativi ripetuti, comune a tutti gli script."""

import json
import ssl
import sys
import time
import urllib.error
import urllib.request

USER_AGENT = "pm10-italia/1.0"

try:  # il Python di python.org su Mac non trova da solo i certificati SSL
    import certifi
    SSL_CTX = ssl.create_default_context(cafile=certifi.where())
except ImportError:
    SSL_CTX = ssl.create_default_context()


class NonTrovato(Exception):
    """Risposta 404: non ha senso riprovare."""


def http(url, data=None, timeout=120, tentativi=4):
    headers = {"User-Agent": USER_AGENT}
    if data is not None:
        data = json.dumps(data).encode()
        headers["Content-Type"] = "application/json"
    for i in range(tentativi):
        try:
            req = urllib.request.Request(url, data=data, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise NonTrovato(url) from e
            errore = e
        except Exception as e:
            errore = e
        if i == tentativi - 1:
            raise errore
        attesa = 2 ** (i + 1)
        print(f"  errore su {url[:80]}… ({errore}), riprovo tra {attesa}s", file=sys.stderr)
        time.sleep(attesa)


def http_json(url, **kw):
    return json.loads(http(url, **kw))
