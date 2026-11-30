import hashlib
import json
import math
import os
import re
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any

import edge_tts
from moviepy.editor import (
    AudioFileClip,
    ColorClip,
    CompositeAudioClip,
    CompositeVideoClip,
    ImageClip,
    TextClip,
    VideoFileClip,
    concatenate_videoclips,
)
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from impostazioni import CARTELLA, env

WIDTH = 1080
HEIGHT = 1920
FPS = 30
TARGET_DURATION = 42.0

STORICO_FILE = CARTELLA / "storico_video.json"
ULTIMO_SHORT_FILE = CARTELLA / "ultimo_short.json"
OUTPUT_DIR = CARTELLA / "output_shorts"
LATEST_SHORT_PATH = OUTPUT_DIR / "latest_short.mp4"

VOICE_EN = "en-US-AndrewNeural"
MID_POPUP_LINE = (
    "Hey you! Still watching without a like? Hit like and subscribe right now! "
    "...Sorry, back to the story."
)


def _find_font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf" if bold else "/System/Library/Fonts/Supplemental/Arial.ttf",
        "C:\\Windows\\Fonts\\arialbd.ttf" if bold else "C:\\Windows\\Fonts\\arial.ttf",
    ]
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                pass
    return ImageFont.load_default()


def carica_storico() -> list[dict[str, Any]]:
    if not STORICO_FILE.exists():
        return []
    try:
        data = json.loads(STORICO_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def salva_storico(storico: list[dict[str, Any]]) -> None:
    STORICO_FILE.parent.mkdir(parents=True, exist_ok=True)
    STORICO_FILE.write_text(json.dumps(storico, ensure_ascii=False, indent=2), encoding="utf-8")


def _chiama_llm_inglese(prompt: str, max_tokens: int = 900) -> str:
    groq_key = env.get("GROQ_API_KEY", "").strip()
    gemini_key = env.get("GEMINI_API_KEY", "").strip()

    if groq_key:
        try:
            body = json.dumps({
                "model": "openai/gpt-oss-120b",
                "messages": [
                    {"role": "system", "content": "You are a sharp historical storyteller for viral YouTube Shorts in English."},
                    {"role": "user", "content": prompt},
                ],
                "max_completion_tokens": max_tokens,
                "reasoning_effort": "low",
            }).encode("utf-8")
            req = urllib.request.Request(
                "https://api.groq.com/openai/v1/chat/completions",
                data=body,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {groq_key}",
                    "User-Agent": "jarvis-shorts",
                },
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            txt = re.sub(r"<think>.*?</think>", "", payload["choices"][0]["message"]["content"] or "", flags=re.S).strip()
            if txt:
                return txt
        except Exception as e:
            print("Shorts LLM Groq error:", str(e)[:120], flush=True)

    if gemini_key:
        try:
            modello = env.get("MODELLO_GEMINI", "gemini-3.5-flash")
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{modello}:generateContent"
            body = json.dumps({
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            }).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=body,
                headers={"Content-Type": "application/json", "x-goog-api-key": gemini_key},
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            parts = payload["candidates"][0]["content"].get("parts", [])
            txt = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
            if txt:
                return txt
        except Exception as e:
            print("Shorts LLM Gemini error:", str(e)[:120], flush=True)

    raise RuntimeError("Nessun motore LLM (GROQ_API_KEY o GEMINI_API_KEY) disponibile per generare la storia.")


def genera_storia_storica_assurda() -> dict[str, Any]:
    storico = carica_storico()
    usati = [f"- {item.get('title', '')}: {item.get('hook', '')}" for item in storico[-30:]]
    avoid_block = "\n".join(usati) if usati else "None yet."

    prompt = f"""
Create a brand-new, bizarre, true-ish or obscure-history micro-story for a 42-second vertical YouTube Short in English.
CRITICAL RULES:
1. NEVER use any years, decades, centuries, or specific dates anywhere in the script (no 1800s, no 1920, no AD/BC, no January, no dates at all).
2. The VERY FIRST sentence (the hook, spoken in the first ~2 seconds) MUST be an immediate shock/bizarre twist with NO dates.
3. Around the middle of the narration, insert this EXACT line verbatim:
"{MID_POPUP_LINE}"
4. Total spoken length should naturally be around 95-115 words so that at normal English speaking pace it lasts roughly 40-45 seconds.
5. Do NOT repeat any of these previously used stories:
{avoid_block}

Return ONLY valid JSON with keys:
- "title": catchy Short title under 65 chars (include #shorts #history)
- "description": 2-3 sentence description with #shorts #history
- "first_comment": engaging question or provocative remark for the first comment
- "hook": the first shocking sentence (no dates)
- "part1": text before MID_POPUP_LINE
- "mid_popup": exact string "{MID_POPUP_LINE}"
- "part2": text after MID_POPUP_LINE wrapping up the absurd twist
- "visual_prompts": list of 4 short visual keywords/scenes for background frames
""".strip()

    raw = _chiama_llm_inglese(prompt, max_tokens=1100)
    match = re.search(r"\{.*\}", raw, flags=re.S)
    if not match:
        raise ValueError("La risposta del modello non contiene JSON valido.")
    data = json.loads(match.group(0))

    hook = str(data.get("hook", "")).strip()
    part1 = str(data.get("part1", "")).strip()
    part2 = str(data.get("part2", "")).strip()
    mid_line = MID_POPUP_LINE

    # Rimuove eventuali date numeriche accidentali (es. 1789, 19th century)
    date_pattern = re.compile(r"\b(\d{1,4}s?|\d{1,2}(st|nd|rd|th)\s+century)\b", re.I)
    hook = date_pattern.sub("an absurd moment", hook)
    part1 = date_pattern.sub("that chaotic era", part1)
    part2 = date_pattern.sub("the final twist", part2)

    full_script = f"{hook} {part1} {mid_line} {part2}".strip()
    digest = hashlib.sha256(full_script.lower().encode("utf-8")).hexdigest()[:16]

    if any(item.get("hash") == digest for item in storico):
        digest = hashlib.sha256(f"{digest}-{time.time()}".encode("utf-8")).hexdigest()[:16]

    title = str(data.get("title", "The Most Ridiculous Royal Decree #shorts #history")).strip()
    if "#shorts" not in title.lower():
        title = f"{title} #shorts #history"

    return {
        "hash": digest,
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "title": title[:95],
        "description": str(data.get("description", "An absurd historical tale. #shorts #history")).strip(),
        "first_comment": str(data.get("first_comment", "Would you have survived this madness?")).strip(),
        "hook": hook,
        "part1": part1,
        "mid_popup": mid_line,
        "part2": part2,
        "full_script": full_script,
        "visual_prompts": data.get("visual_prompts") or ["royal court chaos", "ancient scroll mystery", "bizarre experiment", "dramatic twilight"],
    }


async def _sintetizza_edge_tts(testo: str, mp3_path: Path) -> list[dict[str, Any]]:
    communicate = edge_tts.Communicate(testo, VOICE_EN, rate="+0%")
    word_events: list[dict[str, Any]] = []
    mp3_path.parent.mkdir(parents=True, exist_ok=True)
    with open(mp3_path, "wb") as f_mp3:
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                f_mp3.write(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                start_s = chunk["offset"] / 10_000_000.0
                dur_s = chunk["duration"] / 10_000_000.0
                word_events.append({
                    "word": chunk["text"],
                    "start": start_s,
                    "end": start_s + dur_s,
                })
    return word_events


def _mp3_to_wav(mp3_path: Path, wav_path: Path) -> None:
    cmd = ["ffmpeg", "-y", "-i", str(mp3_path), "-ac", "1", "-ar", "24000", str(wav_path)]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _crea_sfondo_animato(idx: int, label: str) -> Image.Image:
    palettes = [
        ((8, 22, 52), (16, 78, 138), (0, 200, 255)),
        ((20, 14, 48), (74, 28, 110), (255, 115, 70)),
        ((10, 36, 44), (18, 102, 92), (80, 235, 190)),
        ((42, 16, 24), (118, 34, 44), (255, 185, 65)),
    ]
    c1, c2, accent = palettes[idx % len(palettes)]
    img = Image.new("RGB", (WIDTH, HEIGHT), c1)
    draw = ImageDraw.Draw(img)

    for y in range(HEIGHT):
        ratio = y / HEIGHT
        r = int(c1[0] * (1 - ratio) + c2[0] * ratio)
        g = int(c1[1] * (1 - ratio) + c2[1] * ratio)
        b = int(c1[2] * (1 - ratio) + c2[2] * ratio)
        draw.line([(0, y), (WIDTH, y)], fill=(r, g, b))

    # Bagliori geometrici d'atmosfera
    for i in range(6):
        cx = int((0.18 + 0.14 * i + 0.05 * idx) * WIDTH) % WIDTH
        cy = int((0.22 + 0.11 * i) * HEIGHT) % HEIGHT
        rad = 160 + (i * 35)
        draw.ellipse((cx - rad, cy - rad, cx + rad, cy + rad), outline=accent, width=3)

    img = img.filter(ImageFilter.GaussianBlur(radius=4))
    draw = ImageDraw.Draw(img)
    tag_font = _find_font(34, bold=True)
    draw.rounded_rectangle((70, 140, WIDTH - 70, 215), radius=24, fill=(5, 12, 26), outline=accent, width=3)
    draw.text((105, 158), f"ARCHIVES // {label.upper()[:38]}", fill=accent, font=tag_font)
    return img


def _crea_frame_specchio_rotto(base_img: Image.Image) -> Image.Image:
    """Applica un effetto freeze-frame con specchio incrinato e riflessi spostati + pop-up Like & Subscribe."""
    w, h = base_img.size
    frozen = base_img.filter(ImageFilter.GaussianBlur(radius=2)).copy()
    shattered = Image.new("RGB", (w, h), (6, 12, 24))

    # Frammenti a specchio con offset e specchiatura orizzontale alternata
    cols, rows = 3, 4
    cw, ch = w // cols, h // rows
    for r in range(rows):
        for c in range(cols):
            x0, y0 = c * cw, r * ch
            x1 = w if c == cols - 1 else (c + 1) * cw
            y1 = h if r == rows - 1 else (r + 1) * ch
            tile = frozen.crop((x0, y0, x1, y1))
            if (r + c) % 2 == 1:
                tile = tile.transpose(Image.FLIP_LEFT_RIGHT)
            dx = ((c - 1) * 18) if (r + c) % 2 == 0 else ((1 - c) * 18)
            dy = ((r - 1) * 14)
            shattered.paste(tile, (max(0, min(w - tile.width, x0 + dx)), max(0, min(h - tile.height, y0 + dy))))

    draw = ImageDraw.Draw(shattered)
    # Linee di frattura a raggiera dal centro
    center = (w // 2, h // 2 - 80)
    cracks = [
        (center, (80, 220)),
        (center, (w - 90, 260)),
        (center, (120, h - 240)),
        (center, (w - 110, h - 210)),
        ((80, 220), (w // 2 - 120, 520)),
        ((w - 90, 260), (w // 2 + 140, 610)),
        ((120, h - 240), (w // 2 - 90, h - 520)),
    ]
    for p_a, p_b in cracks:
        draw.line([p_a, p_b], fill=(255, 255, 255), width=7)
        draw.line([(p_a[0] + 4, p_a[1] + 4), (p_b[0] + 4, p_b[1] + 4)], fill=(0, 212, 255), width=3)

    # Pop-up grafico LIKE & SUBSCRIBE ben visibile in alto
    box = (75, 270, WIDTH - 75, 520)
    draw.rounded_rectangle(box, radius=36, fill=(10, 22, 48), outline=(0, 212, 255), width=6)
    draw.rounded_rectangle((115, 305, 435, 375), radius=18, fill=(225, 35, 35))

    badge_font = _find_font(34, bold=True)
    pop_font = _find_font(44, bold=True)
    sub_font = _find_font(30, bold=False)

    draw.text((142, 321), "SUBSCRIBE", fill=(255, 255, 255), font=badge_font)
    draw.rounded_rectangle((465, 305, 680, 375), radius=18, fill=(0, 168, 255))
    draw.text((515, 321), "LIKE", fill=(255, 255, 255), font=badge_font)

    draw.text((115, 395), "Still watching without a like?", fill=(255, 255, 255), font=pop_font)
    draw.text((115, 452), "Hit Like & Subscribe right now!", fill=(120, 235, 255), font=sub_font)
    return shattered


def _crea_immagine_sottotitolo(testo_breve: str) -> Image.Image:
    """Sottotitolo grande bianco con contorno nero netto (1-2 parole alla volta)."""
    img = Image.new("RGBA", (WIDTH, 320), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    font = _find_font(118, bold=True)
    testo = testo_breve.strip().upper()

    bbox = draw.textbbox((0, 0), testo, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    x = (WIDTH - tw) // 2
    y = (320 - th) // 2

    stroke = 9
    for ox in range(-stroke, stroke + 1):
        for oy in range(-stroke, stroke + 1):
            if ox == 0 and oy == 0:
                continue
            if ox * ox + oy * oy <= stroke * stroke:
                draw.text((x + ox, y + oy), testo, font=font, fill=(0, 0, 0, 255))

    draw.text((x, y), testo, font=font, fill=(255, 255, 255, 255))
    return img


def _raggruppa_parole_1_2(words: list[dict[str, Any]], total_dur: float) -> list[tuple[float, float, str]]:
    clean_words = []
    for w in words:
        tok = re.sub(r"[^\w'-]", "", w.get("word", "")).strip()
        if tok:
            clean_words.append({
                "text": tok,
                "start": max(0.0, float(w.get("start", 0.0))),
                "end": max(0.1, float(w.get("end", 0.2))),
            })

    if not clean_words:
        return [(0.0, total_dur, "HISTORY")]

    chunks: list[tuple[float, float, str]] = []
    i = 0
    while i < len(clean_words):
        w1 = clean_words[i]
        # Raggruppa 2 parole brevi se vicine, altrimenti 1 parola grande
        if i + 1 < len(clean_words):
            w2 = clean_words[i + 1]
            if len(w1["text"]) <= 6 and len(w2["text"]) <= 7 and (w2["start"] - w1["end"]) < 0.35:
                end_t = min(total_dur, max(w2["end"], w2["start"] + 0.28))
                chunks.append((w1["start"], max(w1["start"] + 0.22, end_t), f"{w1['text']} {w2['text']}"))
                i += 2
                continue
        end_t = min(total_dur, max(w1["end"], w1["start"] + 0.30))
        chunks.append((w1["start"], max(w1["start"] + 0.22, end_t), w1["text"]))
        i += 1
    return chunks


def crea_nuovo_short() -> dict[str, Any]:
    """Genera uno Short completo 1080x1920 (40-45s) e aggiorna storico_video.json e ultimo_short.json."""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    story = genera_storia_storica_assurda()

    with tempfile.TemporaryDirectory(prefix="jarvis_short_") as tmp_str:
        tmp_dir = Path(tmp_str)
        mp3_path = tmp_dir / "voice.mp3"
        wav_path = tmp_dir / "voice.wav"

        import asyncio
        words = asyncio.run(_sintetizza_edge_tts(story["full_script"], mp3_path))
        _mp3_to_wav(mp3_path, wav_path)

        audio_clip = AudioFileClip(str(wav_path))
        dur = float(audio_clip.duration)

        # Calcola finestra temporale della frase pop-up a metà video
        lower_script = story["full_script"].lower()
        popup_target = story["mid_popup"].lower()
        popup_start = dur * 0.45
        popup_end = min(dur - 1.0, popup_start + 5.5)

        if words:
            # Stima la posizione temporale di "Hey you!" nel flusso delle parole
            accum = ""
            found_start = None
            found_end = None
            for w in words:
                accum_prev = accum
                accum = (accum + " " + w["word"]).strip().lower()
                if found_start is None and "hey" in accum and "you" in accum and len(accum) >= len(lower_script.split("hey you!")[0]):
                    found_start = float(w["start"])
                if found_start is not None and ("sorry" in w["word"].lower() or "story" in w["word"].lower()):
                    found_end = float(w["end"]) + 0.35
                    break
            if found_start is not None:
                popup_start = max(2.5, found_start - 0.15)
                popup_end = max(popup_start + 3.2, found_end if found_end else popup_start + 5.0)

        # Sfondo animato + freeze-frame con specchio rotto sul pop-up centrale
        prompts = story["visual_prompts"]
        seg_len = dur / max(1, len(prompts))
        base_clips = []
        freeze_source_img = _crea_sfondo_animato(0, prompts[0])

        for idx, p in enumerate(prompts):
            s_t = idx * seg_len
            e_t = dur if idx == len(prompts) - 1 else (idx + 1) * seg_len
            if e_t <= s_t:
                continue
            pil_bg = _crea_sfondo_animato(idx, p)
            if idx == len(prompts) // 2:
                freeze_source_img = pil_bg.copy()
            bg_path = tmp_dir / f"bg_{idx}.png"
            pil_bg.save(bg_path)
            clip = (
                ImageClip(str(bg_path))
                .set_duration(e_t - s_t)
                .set_start(s_t)
                .resize(lambda t, base_t=s_t: 1.0 + 0.03 * ((base_t + t) / max(1.0, dur)))
            )
            base_clips.append(clip)

        shattered_img = _crea_frame_specchio_rotto(freeze_source_img)
        shattered_path = tmp_dir / "shattered_popup.png"
        shattered_img.save(shattered_path)

        freeze_clip = (
            ImageClip(str(shattered_path))
            .set_start(popup_start)
            .set_duration(max(1.5, popup_end - popup_start))
        )

        # Sottotitoli 1-2 parole alla volta, bianchi con contorno nero
        caption_chunks = _raggruppa_parole_1_2(words, dur)
        sub_clips = []
        for idx, (c_start, c_end, c_text) in enumerate(caption_chunks):
            if c_end <= c_start:
                continue
            sub_img = _crea_immagine_sottotitolo(c_text)
            sub_path = tmp_dir / f"sub_{idx}.png"
            sub_img.save(sub_path)
            pos_y = HEIGHT - 540 if (popup_start <= c_start <= popup_end) else HEIGHT - 450
            s_clip = (
                ImageClip(str(sub_path))
                .set_start(c_start)
                .set_duration(c_end - c_start)
                .set_position(("center", pos_y))
            )
            sub_clips.append(s_clip)

        final_video = CompositeVideoClip(
            base_clips + [freeze_clip] + sub_clips,
            size=(WIDTH, HEIGHT),
        ).set_audio(audio_clip).set_duration(dur)

        temp_out = tmp_dir / "out.mp4"
        final_video.write_videofile(
            str(temp_out),
            fps=FPS,
            codec="libx264",
            audio_codec="aac",
            bitrate="3500k",
            preset="ultrafast",
            threads=2,
            logger=None,
        )

        LATEST_SHORT_PATH.write_bytes(temp_out.read_bytes())
        audio_clip.close()
        final_video.close()

    storico = carica_storico()
    entry = {
        "hash": story["hash"],
        "created_at": story["created_at"],
        "title": story["title"],
        "hook": story["hook"],
        "duration": round(dur, 2),
        "video_path": str(LATEST_SHORT_PATH),
    }
    storico.append(entry)
    salva_storico(storico)

    metadata = {
        "status": "ready_for_confirmation",
        "created_at": story["created_at"],
        "title": story["title"],
        "description": story["description"],
        "first_comment": story["first_comment"],
        "hook": story["hook"],
        "script": story["full_script"],
        "duration": round(dur, 2),
        "video_url": "/short_preview",
        "video_path": str(LATEST_SHORT_PATH),
    }
    ULTIMO_SHORT_FILE.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    return metadata


def leggi_ultimo_short() -> dict[str, Any]:
    if not ULTIMO_SHORT_FILE.exists():
        return {}
    try:
        return json.loads(ULTIMO_SHORT_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}