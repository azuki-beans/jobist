import json
import sqlite3
from datetime import UTC, datetime
from types import SimpleNamespace as NS
from unittest.mock import MagicMock

import anthropic
import httpx2
import pytest

from jobist.config import Settings
from jobist.modelli import MODELLO_COLLAUDATO, Consumi, scegli_modello
from jobist.notify import _urls, componi_digest
from jobist.search import (
    Giro,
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
    titolo, corpo = componi_digest([Annuncio(url="https://x.it/?a=1&b=2", titolo="<Dev>")], "01/01")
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
