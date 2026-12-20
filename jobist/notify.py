"""Invio del digest tramite Apprise: email, Telegram, Slack, ntfy, webhook, ...

La destinazione si configura con NOTIFY_URLS (uno o più URL Apprise), vedi
https://github.com/caronc/apprise/wiki
"""

import logging
import re
import tempfile
from html import escape, unescape
from pathlib import Path

import apprise

from jobist.store import Annuncio

logger = logging.getLogger(__name__)

MAX_IN_DETTAGLIO = 5  # oltre questo numero si passa all'allegato
PRIMI = 3  # annunci in dettaglio nel messaggio quando c'è l'allegato
MAX_CARATTERI = 3500  # il limite di Telegram è 4096


def _urls(notify_urls: str) -> list[str]:
    return [u for u in re.split(r"[\s,]+", notify_urls) if u]


def _voce(a: Annuncio) -> str:
    return (
        f'<li><a href="{escape(a.url)}"><strong>{escape(a.titolo)}</strong></a>'
        + (f" <em>({escape(a.fonte)})</em>" if a.fonte else "")
        + (f" {a.punteggio}/100" if a.punteggio is not None else "")
        + (f"<br>{escape(a.sommario)}" if a.sommario else "")
        + (f"<br>Da verificare: {escape(a.note)}" if a.note else "")
        + "</li>"
    )


def _voce_breve(a: Annuncio) -> str:
    voto = f" {a.punteggio}/100" if a.punteggio is not None else ""
    return f'<li><a href="{escape(a.url)}">{escape(a.titolo)}</a>{voto}</li>'


def _lunghezza(html: str) -> int:
    """Caratteri visibili, che è quello che Telegram conta."""
    return len(unescape(re.sub(r"<[^>]+>", "", html)))


def componi_digest(annunci: list[Annuncio], data: str) -> tuple[str, str, str | None]:
    """Restituisce (titolo, corpo HTML, pagina HTML da allegare oppure None).

    Con molti annunci il messaggio ha i primi in dettaglio e solo titolo e link degli altri:
    così resta leggibile, non supera i limiti dei canali e i link arrivano anche dove gli
    allegati non sono supportati.
    """
    titolo = f"Jobist: {len(annunci)} annunci ({data})"
    elenco = f"<ul>{''.join(map(_voce, annunci))}</ul>"
    corpo = f"<p>Annunci trovati:</p>{elenco}"
    if len(annunci) <= MAX_IN_DETTAGLIO and _lunghezza(corpo) <= MAX_CARATTERI:
        return titolo, corpo, None

    pagina = (
        '<!DOCTYPE html><html lang="it"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{escape(titolo)}</title><style>body{{font:16px/1.5 sans-serif;max-width:45rem;"
        "margin:2rem auto;padding:0 1rem}li{margin-bottom:1rem}</style></head>"
        f"<body><h1>{escape(titolo)}</h1>{elenco}</body></html>"
    )
    corpo = "<p>Dettagli completi nell'allegato.</p>"
    for i, a in enumerate(annunci):
        voce = _voce(a) if i < PRIMI else _voce_breve(a)
        if _lunghezza(corpo + voce) > MAX_CARATTERI:
            voce = _voce_breve(a)
        if _lunghezza(corpo + voce) > MAX_CARATTERI:
            corpo += f"<p>Altri {len(annunci) - i} solo nell'allegato.</p>"
            break
        corpo += f"<ul>{voce}</ul>"
    return titolo, corpo, pagina


def invia(
    notify_urls: str, titolo: str, corpo_html: str, allegato_html: str | None = None
) -> bool:
    """True se l'invio riesce su tutte le destinazioni configurate."""
    urls = _urls(notify_urls)
    if not urls:
        raise ValueError("NOTIFY_URLS è vuoto: configura almeno una destinazione Apprise")

    client = apprise.Apprise()
    for url in urls:
        if not client.add(url):
            # Non loggare l'URL: contiene credenziali.
            raise ValueError("Un URL in NOTIFY_URLS non è valido o il servizio non è supportato")
    messaggio = {"title": titolo, "body": corpo_html, "body_format": apprise.NotifyFormat.HTML}
    if not allegato_html:
        return bool(client.notify(**messaggio))
    with tempfile.TemporaryDirectory() as cartella:
        file = Path(cartella) / "annunci.html"
        file.write_text(allegato_html, encoding="utf-8")
        return bool(client.notify(**messaggio, attach=str(file)))
