"""Configurazione da variabili d'ambiente (e, in locale, dal file .env)."""

from functools import cache
from typing import Annotated

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

type CsvList = Annotated[list[str], NoDecode]


def _split_csv(value: object) -> object:
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    return value


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # --- Claude API ---------------------------------------------------------
    anthropic_api_key: SecretStr
    # "auto" = l'Opus più recente disponibile; oppure un ID preciso, es. claude-opus-5-5
    anthropic_model: str = "auto"
    # low | medium | high | xhigh | max (su Opus 5.5 il default dell'API è medium)
    anthropic_effort: str = "medium"

    # --- Criteri di ricerca (i campi vuoti vengono ignorati) ------------------
    job_search_query: str = ""  # profilo in testo libero, sempre incluso nel brief
    # Più gruppi di ruoli separati da ";": ogni gruppo ha il suo giro di ricerca.
    job_search_ruolo: str = ""
    # Gruppi di ruoli cercati a ogni esecuzione: il primo sempre, gli altri a rotazione
    # settimanale. 0 = tutti.
    job_search_giri: int = Field(0, ge=0)
    job_search_stack: str = ""
    job_search_seniority: str = ""
    job_search_modalita: str = ""
    job_search_localita: str = ""
    # Area ammessa per gli annunci full remote: scarta quelli riservati ad altre aree.
    # Stringa vuota = nessun vincolo.
    job_search_area_remoto: str = "Europa"
    job_search_ral_minima: str = ""
    job_search_lingue: str = ""  # lingue ammesse: scarta chi ne richiede altre
    job_search_aziende: str = ""  # tipo di aziende cercate: settori, dimensioni
    job_search_aziende_seguite: str = ""  # aziende da controllare a ogni esecuzione
    job_search_esclusioni: str = ""
    # Bacheche con API pubblica, es. lever:nome, ashby:nome, greenhouse:nome
    job_search_bacheche: CsvList = []
    # Tiene solo le posizioni la cui sede contiene uno di questi testi. Vuoto = tutte.
    job_search_bacheche_sedi: CsvList = []
    # Pagine carriere in HTML da leggere a ogni esecuzione
    job_search_pagine: CsvList = []
    job_search_giorni: int = Field(60, ge=1)
    job_search_max_risultati: int = Field(10, ge=1)
    job_search_punteggio_minimo: int = Field(50, ge=0, le=100)

    # --- Tool web_search e web_fetch (limiti per ogni giro) -------------------
    web_search_max_uses: int = Field(8, ge=1)
    web_fetch_max_uses: int = Field(3, ge=1)
    # Pagine che la verifica finale può aprire
    verifica_max_pagine: int = Field(10, ge=1)
    # Dollari per esecuzione: vicino alla soglia non partono altri giri. La verifica di quanto
    # già trovato si fa comunque, quindi il tetto può essere superato di poco.
    costo_massimo: float = Field(3.0, gt=0)
    web_search_allowed_domains: CsvList = []
    web_search_blocked_domains: CsvList = []
    web_search_country: str = "IT"
    web_search_city: str = ""
    web_search_region: str = ""
    timezone: str = "Europe/Rome"

    # --- Database -----------------------------------------------------------
    # File SQLite locale. Se JOBIST_DB_GCS_URI è valorizzato, viene scaricato dal
    # bucket all'avvio e ricaricato a fine esecuzione (Cloud Run Job).
    jobist_db_path: str = "jobist.sqlite3"
    jobist_db_gcs_uri: str = ""  # es. gs://mio-bucket/jobist.sqlite3

    # --- Notifiche (Apprise) --------------------------------------------------
    # Uno o più URL Apprise separati da spazio o virgola: https://github.com/caronc/apprise/wiki
    notify_urls: SecretStr = SecretStr("")

    _split = field_validator(
        "web_search_allowed_domains", "web_search_blocked_domains",
        "job_search_bacheche", "job_search_bacheche_sedi", "job_search_pagine", mode="before",
    )(_split_csv)

    @field_validator("anthropic_effort")
    @classmethod
    def _effort_valido(cls, value: str) -> str:
        if value not in {"low", "medium", "high", "xhigh", "max"}:
            raise ValueError("ANTHROPIC_EFFORT deve essere low, medium, high, xhigh o max")
        return value


@cache
def get_settings() -> Settings:
    return Settings()
