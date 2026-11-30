import datetime
import json
import urllib.request
from typing import Any
from zoneinfo import ZoneInfo

from impostazioni import env
from youtube_manager import leggi_ultimo_report

CALL_OPEN_PHRASE = "Salve Signore."
CALL_CLOSE_PHRASE = "Grazie Jarvis, chiudi pure"
CLOSE_TRIGGERS = ("grazie jarvis, chiudi pure", "grazie jarvis chiudi pure", "chiudi pure")


def _ora_locale() -> datetime.datetime:
    tz_name = env.get("TIMEZONE", "Europe/Rome")
    try:
        return datetime.datetime.now(ZoneInfo(tz_name))
    except Exception:
        return datetime.datetime.now()


def e_finestra_notifica_attiva(now: datetime.datetime | None = None) -> bool:
    """
    Ritorna True solo se:
    - Lunedi-Sabato (0..5): tra le 13:05 e le 22:30
    - Domenica (6): tra le 09:00 e le 22:30
    """
    dt = now or _ora_locale()
    weekday = dt.weekday()
    current_minutes = dt.hour * 60 + dt.minute
    end_minutes = 22 * 60 + 30  # 22:30

    if current_minutes > end_minutes:
        return False

    if weekday == 6:  # Domenica
        start_minutes = 9 * 60  # 09:00
        return start_minutes <= current_minutes <= end_minutes

    if 0 <= weekday <= 5:  # Lunedi - Sabato
        start_minutes = 13 * 60 + 5  # 13:05
        return start_minutes <= current_minutes <= end_minutes

    return False


def invia_notifica_chiamata_ntfy(
    messaggio: str,
    titolo: str = "Jarvis — Chiamata in arrivo",
    forza_fuori_orario: bool = False,
) -> dict[str, Any]:
    """Invia notifica push ad alta priorità con suoneria di chiamata su ntfy.sh nella finestra consentita."""
    if not forza_fuori_orario and not e_finestra_notifica_attiva():
        return {"sent": False, "reason": "outside_allowed_window"}

    topic = env.get("NTFY_TOPIC", "").strip()
    server = env.get("NTFY_SERVER", "https://ntfy.sh").rstrip("/")
    if not topic:
        return {"sent": False, "reason": "ntfy_topic_missing"}

    url = f"{server}/{urllib.parse.quote(topic)}" if hasattr(urllib, "parse") else f"{server}/{topic}"
    headers = {
        "Title": titolo,
        "Priority": "5",  # Massima priorità / suoneria di chiamata
        "Tags": "telephone_receiver,rotating_light,bell",
        "X-Call": "ring",
    }

    try:
        req = urllib.request.Request(
            url,
            data=messaggio.encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            status = resp.status
        return {"sent": 200 <= status < 300, "status": status}
    except Exception as e:
        return {"sent": False, "reason": str(e)[:150]}


def formatta_report_vocale_italiano(report: dict[str, Any] | None = None) -> str:
    rep = report if report is not None else leggi_ultimo_report()
    titolo = rep.get("title", "l'ultimo video")
    views = rep.get("views", 0)
    likes = rep.get("likes", 0)
    comments = rep.get("comments", 0)
    replies = rep.get("replies_sent", 0)
    return (
        f"Ecco l'ultimo report su {titolo}: "
        f"{views} visualizzazioni, {likes} mi piace e {comments} commenti, "
        f"con {replies} risposte già inviate."
    )


def gestisci_turno_chiamata(testo_utente: str) -> dict[str, Any]:
    """Gestisce un turno vocale/testuale durante la modalità chiamata."""
    clean = (testo_utente or "").strip()
    lower = clean.lower()

    if any(trigger in lower for trigger in CLOSE_TRIGGERS):
        return {
            "reply": CALL_CLOSE_PHRASE,
            "close_call": True,
            "report": leggi_ultimo_report(),
        }

    report = leggi_ultimo_report()
    report_speech = formatta_report_vocale_italiano(report)
    return {
        "reply": report_speech,
        "close_call": False,
        "report": report,
    }