#!/usr/bin/env python3
"""TCG Japan Radar: ricerca giornaliera di nuovi prodotti TCG sul mercato giapponese.

Usa Gemini (con Google Search grounding) per scoprire i prodotti, verifica le pagine
sorgente, estrae la foto (og:image) e invia il recap su Telegram.
Dipendenze: solo `requests`.
"""
import datetime as dt
import hashlib
import html
import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import urljoin

import requests

ROOT = Path(__file__).parent
TCG_FILE = ROOT / "tcgs.txt"
STATE_FILE = ROOT / "state" / "seen.json"

GEMINI_KEY = os.environ.get("GEMINI_API_KEY", "")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "").strip()  # vuoto = scelta automatica
TG_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TG_CHAT = os.environ.get("TELEGRAM_CHAT_ID", "")
DAYS_AHEAD = int(os.environ.get("DAYS_AHEAD", "30"))  # finestra di uscita futura
NOTIFY_EMPTY = os.environ.get("NOTIFY_EMPTY", "1") == "1"
DRY_RUN = os.environ.get("DRY_RUN", "0") == "1"  # stampa invece di inviare

UA = {"User-Agent": "Mozilla/5.0 (compatible; tcg-jp-radar/1.0)"}

SCHEMA_HINT = """Rispondi SOLO con un array JSON (nessun testo fuori dal JSON). Ogni elemento:
{
  "tcg": "nome del TCG in inglese",
  "name_en": "nome prodotto in inglese o romanizzato, null se ignoto",
  "name_jp": "nome prodotto in giapponese, esattamente come sulla fonte",
  "product_type": "booster box | starter/structure deck | promo | collection | accessorio | altro",
  "release_date": "YYYY-MM-DD, oppure testo parziale (es. 2027-01) se la data esatta non e' nota",
  "distribution": "come viene distribuito (negozi al dettaglio, solo online, lotteria, evento, allegato a rivista, convenience store, ecc.), null se ignoto",
  "retail_price_jpy": "prezzo al dettaglio in yen come scritto sulla fonte (specifica se tasse incluse), null se non indicato",
  "source_url": "URL della pagina ufficiale o piu' affidabile che descrive il prodotto"
}
Regole: usa solo informazioni trovate con la ricerca; se un dato non e' reperibile metti null,
NON inventare mai nomi, date, prezzi o URL. Preferisci fonti ufficiali (editori, siti ufficiali del gioco).
Se non trovi nulla, rispondi []."""


def today_jst() -> dt.date:
    return (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=9)).date()


def read_tcgs() -> list[str]:
    if not TCG_FILE.exists():
        return []
    out = []
    for line in TCG_FILE.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            out.append(line)
    return out


def build_prompts(tcgs: list[str]) -> list[str]:
    t = today_jst()
    end = t + dt.timedelta(days=DAYS_AHEAD)
    window = (
        f"Oggi e' {t.isoformat()} (Giappone). Cerca prodotti per il MERCATO GIAPPONESE "
        f"annunciati, appena usciti o in uscita tra {(t - dt.timedelta(days=2)).isoformat()} e {end.isoformat()}. "
        "Includi box, starter/structure deck, promo, collezioni, campagne e prodotti speciali. "
        "Cerca anche in giapponese (es. 新商品, 発売日, 予約) e sui siti ufficiali giapponesi."
    )
    if tcgs:
        return [f"{window}\nTCG da coprire: {name}.\n{SCHEMA_HINT}" for name in tcgs]
    # Modalita' autonoma: nessun TCG indicato, il modello deve scoprirli da solo.
    angles = [
        "Copri qualsiasi trading card game esistente (anche meno noti) e scopri da solo quali hanno novita' in questo periodo. Concentrati su nuovi box e set.",
        "Copri qualsiasi trading card game: concentrati su promo, campagne, collezioni speciali, starter/structure deck e prodotti legati a eventi o negozi.",
        "Copri i TCG minori o di nicchia (franchise anime/manga/giochi, giochi di carte indipendenti) con novita' in Giappone in questo periodo.",
    ]
    return [f"{window}\n{a}\n{SCHEMA_HINT}" for a in angles]


_model_cache: dict[str, str] = {}


def pick_model() -> str:
    """Modello da usare: GEMINI_MODEL se impostato, altrimenti il Flash piu' recente
    disponibile per la chiave (preferendo le versioni stabili, escludendo lite/image/tts/live)."""
    if GEMINI_MODEL:
        return GEMINI_MODEL
    if "m" in _model_cache:
        return _model_cache["m"]
    r = requests.get(
        "https://generativelanguage.googleapis.com/v1beta/models",
        params={"pageSize": 200},
        headers={"x-goog-api-key": GEMINI_KEY},
        timeout=30,
    )
    if not r.ok:
        raise RuntimeError(f"Elenco modelli non disponibile: HTTP {r.status_code} {r.text[:200]}")
    cands = []
    for m in r.json().get("models", []):
        name = m.get("name", "").removeprefix("models/")
        if "generateContent" not in m.get("supportedGenerationMethods", []):
            continue
        if "flash" not in name or re.search(r"lite|image|tts|live|audio|embed|robotics|computer", name):
            continue
        ver = re.search(r"gemini-(\d+(?:\.\d+)?)", name)
        stable = not re.search(r"preview|exp|latest", name)
        cands.append((float(ver.group(1)) if ver else 0.0, stable, name))
    if not cands:
        raise RuntimeError("Nessun modello Flash disponibile per questa chiave")
    cands.sort(reverse=True)
    best = next((c for c in cands if c[1]), cands[0])
    _model_cache["m"] = best[2]
    print(f"Modello scelto automaticamente: {best[2]}")
    return best[2]


def call_gemini(prompt: str) -> str:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{pick_model()}:generateContent"
    body = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "tools": [{"google_search": {}}],
        "generationConfig": {"temperature": 0.1},
    }
    last = None
    for attempt in range(4):
        try:
            r = requests.post(
                url, json=body, headers={"x-goog-api-key": GEMINI_KEY}, timeout=180
            )
            if r.status_code in (429, 500, 502, 503, 504):
                last = f"HTTP {r.status_code}: {r.text[:200]}"
                time.sleep(15 * (attempt + 1))
                continue
            if 400 <= r.status_code < 500:  # errore definitivo: inutile riprovare
                raise RuntimeError(f"Gemini HTTP {r.status_code}: {r.text[:300]}")
            r.raise_for_status()
            data = r.json()
            parts = data["candidates"][0]["content"]["parts"]
            return "".join(p.get("text", "") for p in parts)
        except (requests.RequestException, KeyError, IndexError) as e:
            last = repr(e)
            time.sleep(10 * (attempt + 1))
    raise RuntimeError(f"Gemini non raggiungibile: {last}")


def parse_json_array(text: str) -> list[dict]:
    text = text.strip()
    text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.M).strip()
    start, end = text.find("["), text.rfind("]")
    if start == -1 or end == -1:
        return []
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return []
    return [d for d in data if isinstance(d, dict) and (d.get("name_jp") or d.get("name_en"))]


OG_IMG = re.compile(
    r'<meta[^>]+(?:property|name)=["\'](?:og:image|twitter:image)["\'][^>]*content=["\']([^"\']+)["\']'
    r'|<meta[^>]+content=["\']([^"\']+)["\'][^>]*(?:property|name)=["\'](?:og:image|twitter:image)["\']',
    re.I,
)


def verify_and_get_image(url: str | None) -> tuple[bool, str | None]:
    """Ritorna (pagina raggiungibile, url immagine o None)."""
    if not url or not url.startswith("http"):
        return False, None
    try:
        r = requests.get(url, headers=UA, timeout=20)
        if r.status_code >= 400:
            return False, None
        m = OG_IMG.search(r.text[:300000])
        if not m:
            return True, None
        img = urljoin(r.url, html.unescape(m.group(1) or m.group(2)))
        return True, img
    except requests.RequestException:
        return False, None


def key_of(p: dict) -> str:
    raw = "|".join(
        str(p.get(k) or "").strip().lower() for k in ("tcg", "name_jp", "name_en", "release_date")
    )
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    cutoff = (today_jst() - dt.timedelta(days=180)).isoformat()
    state = {k: v for k, v in state.items() if v >= cutoff}  # pulizia vecchi
    STATE_FILE.write_text(json.dumps(state, indent=0), encoding="utf-8")


def e(v) -> str:
    return html.escape(str(v)) if v not in (None, "") else "n/d"


def caption(p: dict, verified: bool) -> str:
    lines = [
        f"<b>{e(p.get('name_en') or p.get('name_jp'))}</b>",
        f"🇯🇵 {e(p.get('name_jp'))}",
        f"🎴 TCG: {e(p.get('tcg'))} · {e(p.get('product_type'))}",
        f"📅 Uscita: {e(p.get('release_date'))}",
        f"🏬 Distribuzione: {e(p.get('distribution'))}",
        f"💴 Prezzo retail: {e(p.get('retail_price_jpy'))}",
    ]
    url = p.get("source_url")
    if url:
        lines.append(f'🔗 <a href="{html.escape(url)}">Fonte</a>' + ("" if verified else " (non verificata)"))
    return "\n".join(lines)[:1024]


def tg(method: str, **payload) -> bool:
    if DRY_RUN:
        print(f"[DRY] {method}: {json.dumps(payload, ensure_ascii=False)[:400]}")
        return True
    r = requests.post(
        f"https://api.telegram.org/bot{TG_TOKEN}/{method}",
        json={"chat_id": TG_CHAT, "parse_mode": "HTML", **payload},
        timeout=30,
    )
    if not r.ok:
        print(f"Telegram {method} fallito: {r.status_code} {r.text[:200]}", file=sys.stderr)
    return r.ok


def send_product(p: dict, img: str | None, verified: bool) -> None:
    cap = caption(p, verified)
    if img and tg("sendPhoto", photo=img, caption=cap):
        return
    tg("sendMessage", text=cap, disable_web_page_preview=False)


def main() -> int:
    if not GEMINI_KEY:
        print("GEMINI_API_KEY mancante", file=sys.stderr)
        return 1
    if not DRY_RUN and not (TG_TOKEN and TG_CHAT):
        print("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID mancanti", file=sys.stderr)
        return 1

    tcgs = read_tcgs()
    prompts = build_prompts(tcgs)
    print(f"Modalita': {'elenco (' + ', '.join(tcgs) + ')' if tcgs else 'autonoma (tutti i TCG)'}")

    found: dict[str, dict] = {}
    errors = 0
    for pr in prompts:
        try:
            for p in parse_json_array(call_gemini(pr)):
                found.setdefault(key_of(p), p)
        except RuntimeError as ex:
            errors += 1
            print(ex, file=sys.stderr)
        time.sleep(5)  # rispetta i rate limit del piano gratuito

    state = load_state()
    new = {k: p for k, p in found.items() if k not in state}
    print(f"Trovati {len(found)} prodotti, nuovi {len(new)}")

    if new:
        tg("sendMessage", text=f"📦 <b>TCG Giappone</b> – {today_jst().isoformat()}: {len(new)} novità")
        for k, p in new.items():
            ok, img = verify_and_get_image(p.get("source_url"))
            send_product(p, img, ok)
            state[k] = today_jst().isoformat()
            time.sleep(1.2)  # limite Telegram ~1 msg/s per chat
    elif NOTIFY_EMPTY:
        msg = "Nessuna novità oggi." if not errors else "Nessuna novità, ma alcune ricerche sono fallite (vedi log)."
        tg("sendMessage", text=f"📦 TCG Giappone – {today_jst().isoformat()}: {msg}")

    if not DRY_RUN:
        save_state(state)
    return 1 if errors == len(prompts) else 0


if __name__ == "__main__":
    sys.exit(main())
