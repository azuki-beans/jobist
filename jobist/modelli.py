"""Scelta del modello Claude e stima dei costi di un'esecuzione."""

import logging
import re
from dataclasses import dataclass, field

import anthropic

logger = logging.getLogger(__name__)

# Modello con cui il codice è stato provato: si usa se quello scelto in automatico non risponde.
MODELLO_COLLAUDATO = "claude-opus-5-5"
AUTO = "auto"
_OPUS = re.compile(r"^claude-opus-\d")

# Dollari per milione di token: (input, output, lettura cache). Listino di novembre 2026:
# https://platform.claude.com/docs/en/about-claude/pricing
_PREZZI = {
    "claude-opus-5-5": (4.00, 20.00, 0.20),
    "claude-fable-5-2": (8.00, 40.00, 0.20),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10),
}
_PREZZO_RICERCA = 10 / 1000
# Per i modelli non in listino si usa il prezzo più alto, così il tetto di spesa regge.
_PREZZO_IGNOTO = max(_PREZZI.values())
_SCRITTURA_CACHE = 1.25  # moltiplicatore sul prezzo di input


def scegli_modello(client: anthropic.Anthropic, richiesto: str) -> str:
    """Con "auto" restituisce l'Opus più recente disponibile, altrimenti il modello richiesto."""
    if richiesto != AUTO:
        return richiesto
    try:
        opus = [m for m in client.models.list() if _OPUS.match(m.id)]
    except anthropic.APIError as e:
        logger.warning("Elenco modelli non disponibile (%s): uso %s", e, MODELLO_COLLAUDATO)
        return MODELLO_COLLAUDATO
    return max(opus, key=lambda m: m.created_at).id if opus else MODELLO_COLLAUDATO


@dataclass
class Consumi:
    """Somma token e ricerche di tutte le chiamate di un'esecuzione."""

    input: int = 0
    output: int = 0
    cache_letti: int = 0
    cache_scritti: int = 0
    ricerche: int = 0
    costo: float = 0.0
    senza_prezzo: set[str] = field(default_factory=set)

    def aggiungi(self, modello: str, usage) -> None:
        letti = usage.cache_read_input_tokens or 0
        scritti = usage.cache_creation_input_tokens or 0
        ricerche = usage.server_tool_use.web_search_requests if usage.server_tool_use else 0
        self.input += usage.input_tokens
        self.output += usage.output_tokens
        self.cache_letti += letti
        self.cache_scritti += scritti
        self.ricerche += ricerche
        self.costo += ricerche * _PREZZO_RICERCA

        if modello not in _PREZZI:
            self.senza_prezzo.add(modello)
        p_input, p_output, p_cache = _PREZZI.get(modello, _PREZZO_IGNOTO)
        self.costo += (
            usage.input_tokens * p_input
            + scritti * p_input * _SCRITTURA_CACHE
            + letti * p_cache
            + usage.output_tokens * p_output
        ) / 1_000_000

    def __str__(self) -> str:
        testo = (
            f"input={self.input} output={self.output} cache_letti={self.cache_letti} "
            f"cache_scritti={self.cache_scritti} ricerche={self.ricerche} "
            f"costo_stimato=${self.costo:.2f}"
        )
        if self.senza_prezzo:
            testo += f" (per eccesso, prezzo ignoto per: {', '.join(sorted(self.senza_prezzo))})"
        return testo
