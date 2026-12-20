import json
import sqlite3
import urllib.error
from datetime import UTC, date, datetime
from types import SimpleNamespace as NS
from unittest.mock import MagicMock

import anthropic
import httpx2
import pytest

from jobist import bacheche
from jobist.config import Settings
from jobist.modelli import MODELLO_COLLAUDATO, Consumi, scegli_modello
from jobist.notify import _lunghezza, _urls, componi_digest, invia
from jobist.search import (
    Giro,
    _a_rotazione,
    _esegui,
    _prompt,
    cerca_annunci,
    costruisci_brief,
    giri_di_ricerca,
    web_search_tool,
)
from jobist.store import Annuncio, Archivio

GIRO = Giro("prova", "cerca tutto.")


@pytest.fixture
def settings(monkeypatch) -> Settings:
    for var in ("JOB_SEARCH_QUERY", "JOB_SEARCH_RUOLO", "JOB_SEARCH_STACK"):
        monkeypatch.delenv(var, raising=False)
    return Settings(_env_file=None, anthropic_api_key="sk-test")


@pytest.fixture
def archivio() -> Archivio:
    return Archivio(sqlite3.connect(":memory:"))


def test_dedup_e_invio(archivio):
    a = Annuncio(url="https://x.it/1", titolo="Dev")
    assert archivio.aggiungi([a, Annuncio(url="https://x.it/2", titolo="Ops")]) == 2
    assert archivio.aggiungi([a]) == 0  # già visto

    da_inviare = archivio.da_inviare()
    assert [x.url for x in da_inviare] == ["https://x.it/1", "https://x.it/2"]
    archivio.segna_inviati(da_inviare)
    assert archivio.da_inviare() == []
    assert set(archivio.url_recenti()) == {"https://x.it/1", "https://x.it/2"}


def test_brief_profilo_e_criteri(settings):
    settings.job_search_area_remoto = ""
    assert costruisci_brief(settings) == ""
    settings.job_search_query = "Python remoto"
    assert costruisci_brief(settings) == "- Profilo: Python remoto"
    settings.job_search_ruolo = "Backend"
    assert costruisci_brief(settings) == "- Profilo: Python remoto\n- Ruolo: Backend"


def test_area_remoto_nel_prompt(settings):
    assert settings.job_search_area_remoto == "Europa"  # default
    assert "Area ammessa per il full remote: Europa" in costruisci_brief(settings)
    assert "Full remote solo se aperto a chi risiede in Europa" in _prompt(settings, "x", [], GIRO)
    settings.job_search_area_remoto = ""
    assert "Full remote" not in _prompt(settings, "- Ruolo: Dev", [], GIRO)


def test_domini_csv_e_precedenza(monkeypatch):
    monkeypatch.setenv("WEB_SEARCH_ALLOWED_DOMAINS", "linkedin.com, indeed.it")
    monkeypatch.setenv("WEB_SEARCH_BLOCKED_DOMAINS", "spam.com")
    s = Settings(_env_file=None, anthropic_api_key="sk-test")
    tool = web_search_tool(s)
    assert tool["allowed_domains"] == ["linkedin.com", "indeed.it"]
    assert "blocked_domains" not in tool
    assert tool["user_location"]["country"] == "IT"


def test_digest_escape_html():
    titolo, corpo, allegato = componi_digest(
        [Annuncio(url="https://x.it/?a=1&b=2", titolo="<Dev>")], "01/01")
    assert allegato is None
    assert titolo == "Jobist: 1 annunci (01/01)"
    assert "&lt;Dev&gt;" in corpo and "a=1&amp;b=2" in corpo


def test_notify_urls_multipli():
    assert _urls("mailto://a, tgram://b  ntfy://c\n") == ["mailto://a", "tgram://b", "ntfy://c"]


def test_regole_opzionali(settings):
    base = _prompt(settings, "x", [], GIRO)
    assert "RAL" not in base.split("Regole:")[1].split("- Ogni risultato")[0]
    assert "Lingue ammesse" not in base
    assert "eccezioni scritte nei criteri prevalgono" in base
    settings.job_search_ral_minima = "50.000 €"
    settings.job_search_lingue = "italiano, inglese"
    prompt = _prompt(settings, "x", [], GIRO)
    assert "RAL non indicata" in prompt
    assert "Lingue ammesse: italiano, inglese" in prompt


def _usage(**kw):
    base = {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": None,
            "cache_creation_input_tokens": None, "server_tool_use": None}
    return NS(**(base | kw))


def _risposta(stop_reason, testo, container=None):
    return NS(stop_reason=stop_reason, content=[NS(type="text", text=testo)],
              model="claude-opus-5-5", usage=_usage(), container=container,
              stop_details=None, _request_id="req_x")


def test_pause_turn_conserva_tutte_le_risposte(settings):
    risposte = [_risposta("pause_turn", "uno", NS(id="c1")), _risposta("pause_turn", "due"),
                _risposta("end_turn", "tre")]
    client = MagicMock()
    client.beta.messages.create.side_effect = risposte
    assert _esegui(client, settings, "claude-opus-5-5", Consumi(), "p", []) == "uno\ndue\ntre"
    ultima = client.beta.messages.create.call_args.kwargs
    assert [m["role"] for m in ultima["messages"]] == ["user", "assistant", "assistant"]
    assert ultima["messages"][1]["content"] is risposte[0].content
    assert ultima["container"] == "c1"


def test_scelta_modello():
    client = MagicMock()
    client.models.list.return_value = [
        NS(id="claude-opus-5-5", created_at=datetime(2026, 9, 1, tzinfo=UTC)),
        NS(id="claude-opus-6", created_at=datetime(2027, 2, 1, tzinfo=UTC)),
        NS(id="claude-fable-9", created_at=datetime(2027, 3, 1, tzinfo=UTC)),
    ]
    assert scegli_modello(client, "auto") == "claude-opus-6"
    assert scegli_modello(client, "claude-sonnet-5-5") == "claude-sonnet-5-5"
    client.models.list.side_effect = anthropic.APIConnectionError(
        request=httpx2.Request("GET", "https://x.it"))
    assert scegli_modello(client, "auto") == MODELLO_COLLAUDATO


def test_modello_nuovo_non_compatibile(settings, monkeypatch):
    errore = anthropic.BadRequestError(
        "no", response=httpx2.Response(400, request=httpx2.Request("POST", "https://x.it")),
        body=None)
    client = MagicMock()
    client.models.list.return_value = [
        NS(id="claude-opus-6", created_at=datetime(2027, 2, 1, tzinfo=UTC))]
    client.beta.messages.create.side_effect = [
        errore, _risposta("end_turn", "giro"), _risposta("end_turn", "verifica"),
        _risposta("end_turn", '{"annunci": [], "scartati": []}')]
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: client)
    assert cerca_annunci(settings) == []
    modelli = [c.kwargs["model"] for c in client.beta.messages.create.call_args_list]
    assert modelli == ["claude-opus-6"] + [MODELLO_COLLAUDATO] * 3


def test_consumi():
    c = Consumi()
    c.aggiungi("claude-opus-5-5", _usage(input_tokens=1_000_000, output_tokens=100_000,
                                         server_tool_use=NS(web_search_requests=10)))
    assert c.costo == pytest.approx(4 + 2 + 0.10)
    c.aggiungi("claude-opus-6", _usage(input_tokens=1_000_000))
    assert c.costo == pytest.approx(6.10 + 8)  # modello ignoto: prezzo più alto del listino
    assert "prezzo ignoto per: claude-opus-6" in str(c)


def test_giri_di_ricerca(settings):
    assert [g.nome for g in giri_di_ricerca(settings)] == ["profilo"]
    settings.job_search_ruolo = "Architect; Product Owner;"
    settings.job_search_aziende_seguite = "Acme"
    giri = giri_di_ricerca(settings)
    assert [g.nome for g in giri] == ["aziende seguite", "Architect", "Product Owner"]
    assert "Acme" in giri[0].obiettivo


def test_tetto_di_spesa_e_punteggio(settings, monkeypatch):
    settings.anthropic_model = "claude-opus-5-5"
    settings.job_search_ruolo = "A; B; C"
    settings.costo_massimo = 5
    caro = _risposta("end_turn", "trovato")
    caro.usage = _usage(input_tokens=1_000_000)  # 4 $: oltre il 75% del tetto
    dati = {"scartati": [], "annunci": [
        {"url": f"https://x.it/{p}", "titolo": "T", "fonte": "F", "sommario": "S",
         "punteggio": p, "note": ""} for p in (60, 30, 90)]}
    client = MagicMock()
    client.beta.messages.create.side_effect = [
        caro, _risposta("end_turn", "verifica"), _risposta("end_turn", json.dumps(dati))]
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: client)
    assert [a.punteggio for a in cerca_annunci(settings)] == [90, 60]
    assert client.beta.messages.create.call_count == 3  # un solo giro, verifica, estrazione


def test_archivio_esistente_viene_aggiornato():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE annunci (id INTEGER PRIMARY KEY, url TEXT NOT NULL UNIQUE, "
                 "titolo TEXT NOT NULL, fonte TEXT NOT NULL DEFAULT '', sommario TEXT NOT NULL "
                 "DEFAULT '', trovato_il TEXT NOT NULL, inviato_il TEXT)")
    conn.execute("INSERT INTO annunci (url, titolo, trovato_il) "
                 "VALUES ('https://x.it/0', 'V', '1')")
    archivio = Archivio(conn)
    archivio.aggiungi([Annuncio(url="https://x.it/1", titolo="N", punteggio=80, note="RAL")])
    assert [(a.titolo, a.punteggio) for a in archivio.da_inviare()] == [("N", 80), ("V", None)]


def test_rotazione_settimanale():
    ruoli = ["A", "B", "C"]
    assert _a_rotazione(ruoli, 0, date(2026, 12, 21)) == ruoli
    lunedi, domenica = date(2026, 12, 21), date(2026, 12, 27)
    prima, dopo = _a_rotazione(ruoli, 2, lunedi), _a_rotazione(ruoli, 2, date(2026, 12, 28))
    assert prima == _a_rotazione(ruoli, 2, domenica)  # stessa settimana
    assert prima[0] == dopo[0] == "A"
    assert {prima[1], dopo[1]} == {"B", "C"}


def test_aziende_seguite_senza_giro_se_lette_direttamente(settings):
    settings.job_search_aziende_seguite = "Acme"
    settings.job_search_bacheche = ["lever:acme"]
    assert [g.nome for g in giri_di_ricerca(settings)] == ["profilo"]


def test_bacheche_filtri_ed_errori(monkeypatch):
    dati = {"jobs": [
        {"title": t, "jobUrl": f"https://jobs.ashbyhq.com/acme/{t}", "location": sede,
         "publishedAt": f"{giorno}T10:00:00.000+00:00"}
        for t, sede, giorno in [("ok", "Milan", "2026-12-10"), ("visto", "Milan", "2026-12-10"),
                                ("vecchio", "Milan", "2026-01-10"),
                                ("lontano", "Tokyo", "2026-12-10")]
    ]}

    def finto(url):
        if "acme" in url:
            return dati
        raise urllib.error.URLError("giù")

    monkeypatch.setattr(bacheche, "_json", finto)
    trovate = bacheche.leggi_bacheche(
        ["ashby:acme", "lever:rotta", "sconosciuta:x"], ["milan"], date(2026, 11, 1),
        {"https://jobs.ashbyhq.com/acme/visto"})
    assert [p.titolo for p in trovate] == ["ok"]


def test_html_in_testo():
    html = ("<nav>menu</nav><h1>Ruoli</h1><script>x()</script><a href='/lavoro/1'>Dev</a>"
            "<a href='https://eur02.safelinks.protection.outlook.com/?url=https%3A%2F%2Fx.it%2F2'>"
            "Ops</a>")
    testo = bacheche.html_in_testo(html, "https://acme.it/carriere")
    assert testo == "Ruoli\nDev [https://acme.it/lavoro/1] Ops [https://x.it/2]"


def test_ancora_aperto(monkeypatch):
    def scarica(url):
        if url.endswith("/chiuso"):
            raise urllib.error.HTTPError(url, 404, "no", None, None)
        if url.endswith("/guasto"):
            raise urllib.error.HTTPError(url, 503, "no", None, None)
        return b"{}"

    monkeypatch.setattr(bacheche, "_scarica", scarica)
    assert bacheche.ancora_aperto("https://jobs.lever.co/acme/aperto") is True
    assert bacheche.ancora_aperto("https://jobs.lever.co/acme/chiuso") is False
    assert bacheche.ancora_aperto("https://jobs.lever.co/acme/guasto") is None
    assert bacheche.ancora_aperto("https://altro.it/1") is None


def test_letture_dirette_ed_esclusione_dei_chiusi(settings, monkeypatch):
    settings.anthropic_model = "claude-opus-5-5"
    settings.job_search_bacheche = ["lever:acme"]
    posizioni = [bacheche.Posizione("acme", t, f"https://jobs.lever.co/acme/{t}", "Milan",
                                    descrizione=f"testo {t}") for t in ("a", "b")]
    monkeypatch.setattr("jobist.search.leggi_bacheche", lambda *a: posizioni)
    monkeypatch.setattr("jobist.search.ancora_aperto", lambda url: not url.endswith("/x"))
    dati = {"scartati": [], "annunci": [
        {"url": f"https://jobs.lever.co/acme/{i}", "titolo": i, "fonte": "F", "sommario": "S",
         "punteggio": 80, "note": ""} for i in ("b", "x")]}
    client = MagicMock()
    client.beta.messages.create.side_effect = [
        _risposta("end_turn", '{"numeri": [1, 99]}'), _risposta("end_turn", "giro web"),
        _risposta("end_turn", "verifica"), _risposta("end_turn", json.dumps(dati))]
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: client)
    assert [a.titolo for a in cerca_annunci(settings)] == ["b"]
    _, _, verifica, finale = [
        c.kwargs["messages"][0]["content"] for c in client.beta.messages.create.call_args_list]
    assert "giro web" in verifica and "testo b" not in verifica  # le schede si leggono una volta
    assert "testo b" in finale and "testo a" not in finale
    assert finale.endswith("verifica")


def test_pagine_carriere(settings, monkeypatch):
    settings.anthropic_model = "claude-opus-5-5"
    settings.job_search_pagine = ["https://acme.it/lavoro"]
    monkeypatch.setattr("jobist.search.leggi_pagine", lambda urls: "pagina lunghissima")
    estratte = {"posizioni": [
        {"titolo": t, "azienda": "Acme", "url": f"https://acme.it/{t}", "dettagli": "Trento"}
        for t in ("nuova", "vista")]}
    client = MagicMock()
    client.beta.messages.create.side_effect = [
        _risposta("end_turn", json.dumps(estratte)), _risposta("end_turn", ""),
        _risposta("end_turn", '{"annunci": [], "scartati": []}')]
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: client)
    assert cerca_annunci(settings, ["https://acme.it/vista"]) == []
    finale = client.beta.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "https://acme.it/nuova" in finale
    assert "https://acme.it/vista" not in finale and "lunghissima" not in finale


def _molti(n, testo="s"):
    return [Annuncio(url=f"https://x.it/{i}", titolo=f"Ruolo {i}", sommario=testo, punteggio=90)
            for i in range(n)]


def test_digest_lungo_con_allegato():
    _, corpo, allegato = componi_digest(_molti(8, "dettaglio"), "01/01")
    assert corpo.count("dettaglio") == 3 and corpo.count("<li>") == 8
    assert allegato.count("dettaglio") == 8
    # Pochi annunci ma lunghissimi, oppure tantissimi: il messaggio resta nei limiti.
    for annunci in (_molti(2, "x" * 3000), _molti(500, "x" * 400)):
        _, corpo, allegato = componi_digest(annunci, "01/01")
        assert _lunghezza(corpo) < 4000 and allegato


def test_invio_telegram_con_allegato(monkeypatch):
    titolo, corpo, allegato = componi_digest(_molti(8), "01/01")
    chiamate = []

    def post(url, **kw):
        chiamate.append((url.rsplit("/", 1)[-1], kw))
        return NS(status_code=200, content=b'{"ok": true, "result": {}}', text="{}")

    monkeypatch.setattr("requests.post", post)
    url = "tgram://123456789:abcdefghijklmnopqrstuvwxyzABCDEFGHI/12345"
    assert invia(url, titolo, corpo, allegato)
    metodi = [m for m, _ in chiamate]
    assert "sendDocument" in metodi and metodi.count("sendMessage") <= 1
