import json
import os
import urllib.request
from pathlib import Path
from typing import Any

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

from impostazioni import CARTELLA, env

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.force-ssl",
]

CLIENT_SECRET_FILE = CARTELLA / "client_secret.json"
TOKEN_FILE = CARTELLA / "youtube_token.json"
ULTIMO_REPORT_FILE = CARTELLA / "ultimo_report.json"


def _get_youtube_service():
    if not CLIENT_SECRET_FILE.exists():
        raise FileNotFoundError(f"File {CLIENT_SECRET_FILE} non trovato. Carica client_secret.json.")

    creds = None
    if TOKEN_FILE.exists():
        creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if os.environ.get("RENDER") == "true" or os.environ.get("HEADLESS") == "true":
                raise RuntimeError(
                    "Token OAuth YouTube assente o scaduto in ambiente headless/Render. "
                    "Genera youtube_token.json in locale e caricalo."
                )
            flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT_SECRET_FILE), SCOPES)
            creds = flow.run_local_server(port=0)
        TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")

    return build("youtube", "v3", credentials=creds)


def _genera_risposta_commento_inglese(comment_text: str, video_title: str) -> str:
    groq_key = env.get("GROQ_API_KEY", "").strip()
    gemini_key = env.get("GEMINI_API_KEY", "").strip()
    prompt = (
        f"You are replying in English to a viewer comment on a historical YouTube Short titled '{video_title}'. "
        f"Viewer comment: \"{comment_text}\". "
        "Write a witty, concise, engaging reply in English (max 2 sentences). No hashtags."
    )

    if groq_key:
        try:
            body = json.dumps({
                "model": "openai/gpt-oss-20b",
                "messages": [{"role": "user", "content": prompt}],
                "max_completion_tokens": 140,
                "reasoning_effort": "low",
            }).encode("utf-8")
            req = urllib.request.Request(
                "https://api.groq.com/openai/v1/chat/completions",
                data=body,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {groq_key}",
                    "User-Agent": "jarvis-yt",
                },
            )
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            txt = (data["choices"][0]["message"]["content"] or "").strip()
            if txt:
                return txt
        except Exception:
            pass

    if gemini_key:
        try:
            modello = env.get("MODELLO_GEMINI", "gemini-3.5-flash")
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{modello}:generateContent"
            body = json.dumps({"contents": [{"role": "user", "parts": [{"text": prompt}]}]}).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=body,
                headers={"Content-Type": "application/json", "x-goog-api-key": gemini_key},
            )
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            parts = data["candidates"][0]["content"].get("parts", [])
            txt = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
            if txt:
                return txt
        except Exception:
            pass

    return "History never fails to surprise! Thanks for watching and sharing your thoughts."


def _inserisci_primo_commento(youtube, video_id: str, comment_text: str) -> str | None:
    if not comment_text.strip():
        return None
    body = {
        "snippet": {
            "videoId": video_id,
            "topLevelComment": {
                "snippet": {
                    "textOriginal": comment_text.strip(),
                }
            },
        }
    }
    res = youtube.commentThreads().insert(part="snippet", body=body).execute()
    return res.get("id")


def rispondi_ai_commenti(youtube, video_id: str, video_title: str, max_replies: int = 10) -> int:
    """Risponde in inglese ai commenti recenti del video evitando doppie risposte."""
    replied = 0
    threads = youtube.commentThreads().list(
        part="snippet,replies",
        videoId=video_id,
        maxResults=25,
        textFormat="plainText",
    ).execute()

    channel_id = None
    try:
        ch = youtube.channels().list(part="id", mine=True).execute()
        items = ch.get("items", [])
        if items:
            channel_id = items[0]["id"]
    except Exception:
        channel_id = None

    for item in threads.get("items", []):
        if replied >= max_replies:
            break
        thread_id = item["id"]
        top_snip = item["snippet"]["topLevelComment"]["snippet"]
        author_ch_id = (top_snip.get("authorChannelId") or {}).get("value")
        if channel_id and author_ch_id == channel_id:
            continue

        already_replied = False
        for rep in (item.get("replies") or {}).get("comments", []):
            rep_ch_id = (rep.get("snippet", {}).get("authorChannelId") or {}).get("value")
            if channel_id and rep_ch_id == channel_id:
                already_replied = True
                break
        if already_replied:
            continue

        comment_text = top_snip.get("textDisplay", "").strip()
        if not comment_text:
            continue

        reply_text = _genera_risposta_commento_inglese(comment_text, video_title)
        youtube.comments().insert(
            part="snippet",
            body={
                "snippet": {
                    "parentId": thread_id,
                    "textOriginal": reply_text,
                }
            },
        ).execute()
        replied += 1

    return replied


def aggiorna_report_statistiche(video_id: str | None = None) -> dict[str, Any]:
    """Recupera statistiche da YouTube e le salva in ultimo_report.json."""
    youtube = _get_youtube_service()
    prev_report = leggi_ultimo_report()

    target_id = video_id or prev_report.get("video_id")
    views = 0
    likes = 0
    comments_count = 0
    title = prev_report.get("title", "YouTube Short")
    replies_sent = prev_report.get("replies_sent", 0)

    if target_id:
        vid_res = youtube.videos().list(part="snippet,statistics", id=target_id).execute()
        items = vid_res.get("items", [])
        if items:
            title = items[0]["snippet"].get("title", title)
            stats = items[0].get("statistics", {})
            views = int(stats.get("viewCount", 0))
            likes = int(stats.get("likeCount", 0))
            comments_count = int(stats.get("commentCount", 0))
        replies_sent = rispondi_ai_commenti(youtube, target_id, title)

    report = {
        "video_id": target_id,
        "video_url": f"https://youtube.com/shorts/{target_id}" if target_id else "",
        "title": title,
        "views": views,
        "likes": likes,
        "comments": comments_count,
        "replies_sent": replies_sent,
        "updated_at": __import__("time").strftime("%Y-%m-%d %H:%M:%S"),
    }
    ULTIMO_REPORT_FILE.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def pubblica_short_confermato(short_meta: dict[str, Any]) -> dict[str, Any]:
    """Carica il video su YouTube solo dopo conferma esplicita ('confermo' o 'bene')."""
    video_path = Path(short_meta.get("video_path", ""))
    if not video_path.exists():
        raise FileNotFoundError(f"File video non trovato: {video_path}")

    youtube = _get_youtube_service()

    title = short_meta.get("title", "Bizarre History #shorts #history")
    if "#shorts" not in title.lower():
        title = f"{title} #shorts"
    if "#history" not in title.lower():
        title = f"{title} #history"
    title = title[:100]

    description = short_meta.get("description", "Bizarre history story. #shorts #history")
    if "#shorts" not in description.lower():
        description += "\n#shorts #history"

    body = {
        "snippet": {
            "title": title,
            "description": description,
            "tags": ["shorts", "history", "weird history", "storytime"],
            "categoryId": "27",  # Education
        },
        "status": {
            "privacyStatus": "public",
            "selfDeclaredMadeForKids": False,
        },
    }

    media = MediaFileUpload(str(video_path), mimetype="video/mp4", resumable=True)
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)

    response = None
    while response is None:
        _, response = request.next_chunk()

    video_id = response["id"]
    first_comment = short_meta.get("first_comment", "")
    comment_id = None
    if first_comment:
        try:
            comment_id = _inserisci_primo_commento(youtube, video_id, first_comment)
        except Exception as e:
            print("Errore inserimento primo commento:", str(e)[:120], flush=True)

    report = {
        "video_id": video_id,
        "video_url": f"https://youtube.com/shorts/{video_id}",
        "title": title,
        "views": 0,
        "likes": 0,
        "comments": 1 if comment_id else 0,
        "replies_sent": 0,
        "first_comment_id": comment_id,
        "published_at": __import__("time").strftime("%Y-%m-%d %H:%M:%S"),
    }
    ULTIMO_REPORT_FILE.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def leggi_ultimo_report() -> dict[str, Any]:
    if not ULTIMO_REPORT_FILE.exists():
        return {
            "title": "Nessun video pubblicato",
            "views": 0,
            "likes": 0,
            "comments": 0,
            "replies_sent": 0,
            "video_url": "",
        }
    try:
        return json.loads(ULTIMO_REPORT_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {
            "title": "Nessun video pubblicato",
            "views": 0,
            "likes": 0,
            "comments": 0,
            "replies_sent": 0,
            "video_url": "",
        }