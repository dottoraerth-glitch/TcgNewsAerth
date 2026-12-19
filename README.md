# TCG Japan Radar

Ogni giorno cerca sul web nuovi prodotti TCG per il mercato giapponese e invia un recap su Telegram
(nome, nome giapponese, distribuzione, prezzo retail, foto, link alla fonte). Nessuna fonte da configurare.

## Setup (una tantum, tutto gratuito)
1. **Gemini API key**: https://aistudio.google.com/apikey (piano gratuito, senza carta).
2. **Bot Telegram**: scrivi a @BotFather, `/newbot`, copia il token. Scrivi un messaggio al bot,
   poi apri `https://api.telegram.org/bot<TOKEN>/getUpdates` e copia `chat.id`.
3. Crea un repository **GitHub** (pubblico: minuti Actions illimitati) e carica questa cartella.
4. Repo → Settings → Secrets and variables → Actions → aggiungi:
   `GEMINI_API_KEY`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`.
5. Actions → "TCG Japan Radar" → Run workflow per provarlo. Poi parte da solo ogni giorno.

## Scegliere i TCG
Modifica `tcgs.txt` (un nome in inglese per riga). Vuoto = cerca su qualsiasi TCG.

## Test locale
```powershell
$env:GEMINI_API_KEY="..."; $env:DRY_RUN="1"; python radar.py
```
`DRY_RUN=1` stampa i messaggi senza inviarli e senza salvare lo stato.

## Limiti noti
- I dati vengono dalla ricerca web del modello: prezzo e distribuzione possono mancare ("n/d").
  Le fonti non raggiungibili sono marcate "non verificata". Controlla sempre la fonte prima di agire.
- Le quote del piano gratuito Gemini (ricerca inclusa) possono cambiare: verificale su ai.google.dev.
  Se serve, cambia modello con la variabile `GEMINI_MODEL`.
- In modalita' autonoma il numero di ricerche e' fisso (3 al giorno); con un elenco e' 1 per TCG.
