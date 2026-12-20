"""Annunci letti direttamente dalle aziende, senza passare da Claude.

- Bacheche con API pubblica: Lever, Ashby e Greenhouse (JOB_SEARCH_BACHECHE).
- Pagine carriere in HTML statico, ridotte a testo e link (JOB_SEARCH_PAGINE).
"""

import json
import logging
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, date, datetime
from html import unescape
from html.parser import HTMLParser
from urllib.parse import parse_qs, urljoin, urlsplit

logger = logging.getLogger(__name__)

_TIMEOUT = 20
_MAX_BYTE = 30_000_000
_MAX_TESTO_PAGINA = 40_000
_MAX_DESCRIZIONE = 5_000


@dataclass(frozen=True, slots=True)
class Posizione:
    """Un annuncio aperto, come pubblicato dall'azienda."""

    azienda: str
    titolo: str
    url: str
    sede: str = ""
    data: date | None = None
    retribuzione: str = ""
    descrizione: str = ""


def _scarica(url: str) -> bytes:
    if not url.startswith(("https://", "http://")):
        raise ValueError(f"URL non valido: {url!r}")
    richiesta = urllib.request.Request(url, headers={"User-Agent": "jobist"})
    with urllib.request.urlopen(richiesta, timeout=_TIMEOUT) as risposta:
        return risposta.read(_MAX_BYTE)


def _json(url: str):
    return json.loads(_scarica(url))


class _Testo(HTMLParser):
    """Riduce una pagina a testo, con l'indirizzo accanto a ogni link."""

    _SALTA = {"script", "style", "noscript", "svg", "nav", "header", "footer"}
    _A_CAPO = {"p", "div", "li", "br", "tr", "h1", "h2", "h3", "h4", "section", "article"}

    def __init__(self, base: str) -> None:
        super().__init__()
        self.base, self.parti, self._salta, self._href = base, [], 0, ""

    def handle_starttag(self, tag, attrs):
        if tag in self._SALTA:
            self._salta += 1
        elif tag in self._A_CAPO:
            self.parti.append("\n")
        elif tag == "a":
            self._href = _link(self.base, dict(attrs).get("href") or "")

    def handle_endtag(self, tag):
        if tag in self._SALTA:
            self._salta = max(0, self._salta - 1)
        elif tag == "a":
            if self._href and not self._salta:
                self.parti.append(f" [{self._href}] ")
            self._href = ""
        elif tag in self._A_CAPO:
            self.parti.append("\n")

    def handle_data(self, data):
        if not self._salta:
            self.parti.append(data)


def _link(base: str, href: str) -> str:
    """Indirizzo assoluto; toglie l'involucro "safelinks" che Outlook aggiunge ai link."""
    if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
        return ""
    url = urljoin(base, href.strip())
    parti = urlsplit(url)
    if (parti.hostname or "").endswith("safelinks.protection.outlook.com"):
        url = parse_qs(parti.query).get("url", [""])[0]
    return url


def html_in_testo(html: str, base: str = "") -> str:
    parser = _Testo(base)
    parser.feed(html)
    righe = (re.sub(r"[^\S\n]+", " ", r).strip() for r in "".join(parser.parti).split("\n"))
    return "\n".join(r for r in righe if r)


def _lever(nome: str) -> list[Posizione]:
    posizioni = []
    for j in _json(f"https://api.lever.co/v0/postings/{nome}?mode=json"):
        cat = j.get("categories") or {}
        sedi = cat.get("allLocations") or [cat.get("location") or ""]
        ral = j.get("salaryRange") or {}
        testo = [j.get("descriptionPlain") or ""]
        testo += [f"{x.get('text', '')}\n{html_in_testo(x.get('content', ''))}"
                  for x in j.get("lists") or []]
        posizioni.append(Posizione(
            azienda=nome,
            titolo=j["text"],
            url=j["hostedUrl"],
            sede=f"{', '.join(sedi)} ({j.get('workplaceType') or 'modalità non indicata'})",
            data=datetime.fromtimestamp(j["createdAt"] / 1000, UTC).date(),
            retribuzione=f"{ral['min']}-{ral['max']} {ral['currency']}" if ral else "",
            descrizione="\n".join(testo),
        ))
    return posizioni


def _ashby(nome: str) -> list[Posizione]:
    dati = _json(f"https://api.ashbyhq.com/posting-api/job-board/{nome}?includeCompensation=true")
    posizioni = []
    for j in dati["jobs"]:
        sedi = [j.get("location") or ""]
        sedi += [x.get("location") or "" for x in j.get("secondaryLocations") or []]
        if j.get("isRemote"):
            sedi.append("(remote)")
        posizioni.append(Posizione(
            azienda=nome,
            titolo=j["title"],
            url=j["jobUrl"],
            sede=", ".join(filter(None, sedi)),
            data=_data(j.get("publishedAt")),
            retribuzione=(j.get("compensation") or {}).get("compensationTierSummary") or "",
            descrizione=j.get("descriptionPlain") or "",
        ))
    return posizioni


def _greenhouse(nome: str) -> list[Posizione]:
    dati = _json(f"https://boards-api.greenhouse.io/v1/boards/{nome}/jobs?content=true")
    return [
        Posizione(
            azienda=j.get("company_name") or nome,
            titolo=j["title"],
            url=j["absolute_url"],
            sede=(j.get("location") or {}).get("name") or "",
            data=_data(j.get("first_published") or j.get("updated_at")),
            descrizione=html_in_testo(unescape(j.get("content") or "")),
        )
        for j in dati["jobs"]
    ]


def _data(valore: str | None) -> date | None:
    return datetime.fromisoformat(valore).date() if valore else None


_LETTORI: dict[str, Callable[[str], list[Posizione]]] = {
    "lever": _lever, "ashby": _ashby, "greenhouse": _greenhouse,
}


def _leggi_bacheca(voce: str) -> list[Posizione]:
    tipo, _, nome = voce.partition(":")
    try:
        if tipo not in _LETTORI or not re.fullmatch(r"[\w.-]+", nome):
            raise ValueError("formato atteso lever:nome, ashby:nome o greenhouse:nome")
        posizioni = _LETTORI[tipo](nome)
    except Exception as e:  # una bacheca rotta non deve fermare le altre
        logger.warning("Bacheca %s non letta: %s", voce, e)
        return []
    logger.info("Bacheca %s: %d posizioni aperte", voce, len(posizioni))
    return posizioni


def leggi_bacheche(
    voci: list[str], sedi: list[str], dal: date, gia_visti: set[str]
) -> list[Posizione]:
    """Posizioni aperte e nuove, con una sede che contiene uno dei testi in `sedi`."""
    with ThreadPoolExecutor(6) as ex:
        tutte = [p for gruppo in ex.map(_leggi_bacheca, voci) for p in gruppo]
    return [
        p for p in tutte
        if p.url not in gia_visti
        and (p.data is None or p.data >= dal)
        and (not sedi or any(x.lower() in p.sede.lower() for x in sedi))
    ]


def _leggi_pagina(url: str) -> str:
    try:
        testo = html_in_testo(_scarica(url).decode("utf-8", "replace"), url)
    except Exception as e:
        logger.warning("Pagina %s non letta: %s", url, e)
        return ""
    if len(testo) > _MAX_TESTO_PAGINA:
        logger.warning("Pagina %s troncata a %d caratteri", url, _MAX_TESTO_PAGINA)
    return f"### Pagina {url}\n\n{testo[:_MAX_TESTO_PAGINA]}"


def leggi_pagine(urls: list[str]) -> str:
    with ThreadPoolExecutor(6) as ex:
        return "\n\n".join(filter(None, ex.map(_leggi_pagina, urls)))


def scheda(p: Posizione) -> str:
    return (
        f"### {p.titolo} ({p.azienda})\nURL: {p.url}\nSede: {p.sede}\n"
        f"Data: {p.data or 'non indicata'}\nRAL: {p.retribuzione or 'non indicata'}\n\n"
        f"{p.descrizione[:_MAX_DESCRIZIONE]}"
    )


_URL_LEVER = re.compile(r"^https://jobs\.lever\.co/([\w.-]+)/([\w-]+)")
_URL_ASHBY = re.compile(r"^https://jobs\.ashbyhq\.com/([\w.-]+)/([\w-]+)")
_URL_GREENHOUSE = re.compile(
    r"^https://(?:job-)?boards\.greenhouse\.io/([\w.-]+)/jobs/(\d+)"
)


def ancora_aperto(url: str) -> bool | None:
    """Chiede all'API della bacheca se l'annuncio esiste ancora. None = non si può sapere."""
    try:
        if m := _URL_LEVER.match(url):
            _scarica(f"https://api.lever.co/v0/postings/{m[1]}/{m[2]}")
        elif m := _URL_ASHBY.match(url):
            dati = _json(f"https://api.ashbyhq.com/posting-api/job-board/{m[1]}")
            return any(j["id"] == m[2] for j in dati["jobs"])
        elif m := _URL_GREENHOUSE.match(url):
            _scarica(f"https://boards-api.greenhouse.io/v1/boards/{m[1]}/jobs/{m[2]}")
        else:
            return None
    except urllib.error.HTTPError as e:
        return False if e.code == 404 else None
    except Exception:
        return None
    return True
