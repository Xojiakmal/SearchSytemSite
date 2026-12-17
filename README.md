# SearchingSystem — veb-sayt (AI agent)

Foydalanuvchi oddiy so'z bilan nima kerakligini yozadi — masalan, *«oshxona kranini almashtirish, faqat
eski kranni yechib yangisini o'rnatish qismini kesib ber»*. **AI agent** o'zi qidiradi, videolarni
ko'rib chiqadi, subtitrlardan kerakli lahzani topadi, kesishni navbatga qo'yadi va natijani ko'rsatadi.
Yuklash/kesish og'ir ishlarini `../bot` backend'i (Celery + yt-dlp + FFmpeg) bajaradi.

Batafsil reja va arxitektura: [PLAN.md](PLAN.md).

```
Brauzer ─► website (FastAPI :8080) ── AI agent (tool use) ─────────┐
             │  SSE: agent qadamlari jonli                         │ asboblar
             └─ /api/clips, /files/… (proksi) ──────────────► bot API (:8000)
                                                               Celery + Redis → yt-dlp + FFmpeg
                                                               PostgreSQL + SQLite katalog
```

## Sahifalar

| Bo'lim | Nima qiladi |
|---|---|
| **🤖 AI agent** (`/`) | Erkin so'rov → agent jarayoni jonli (qidiruv, subtitr o'qish, kesish), kesilgan fayllar pleyer bilan, tavsiya etilgan videolar va oraliqlar (✂️ bilan bir bosishda kesish), topilgan barcha videolar, suhbatni davom ettirish |
| Rejimlar | **⚡ Topib, kesib ber** — agent o'zi kesadi; **🔎 Faqat top** — agent faqat topadi va oraliqlarni taklif qiladi |
| **✂️ Kesish** | Havola + `1:20-2:35, 5:00-5:30` → tayyor MP4 (bo'sh qoldirilsa — to'liq video) |
| **📁 Fayllarim** | Shu brauzerdan yaratilgan barcha kesimlar, jonli holat, yuklab olish (fayllar 24 soat saqlanadi) |
| **📊 Monitoring** (`/monitor`) | Agentlar statistikasi (soni, xatolar, o'rtacha vaqt, tokenlar), CPU/RAM/disk, bot holati, navbatlar, worker'lar, proksilar, bot hodisalari |

## AI agent

Agent bitta AI xizmatiga bog'lanmagan — **OpenAI-mos API**ni qo'llaydigan istalgan xizmat bilan ishlaydi.
`.env` da 3 qator: `LLM_BASE_URL`, `LLM_API_KEY`, `AGENT_MODEL`.

| Xizmat | `LLM_BASE_URL` | `AGENT_MODEL` (misol) | Izoh |
|---|---|---|---|
| Google Gemini | `https://generativelanguage.googleapis.com/v1beta/openai/` | `gemini-2.5-flash` | bepul limit bor |
| OpenAI | *(bo'sh)* | `gpt-4.1-mini` | |
| DeepSeek | `https://api.deepseek.com` | `deepseek-chat` | arzon |
| OpenRouter | `https://openrouter.ai/api/v1` | `qwen/qwen3-235b-a22b` | yuzlab model bitta kalit bilan |
| Groq | `https://api.groq.com/openai/v1` | `llama-3.3-70b-versatile` | juda tez |
| Ollama (lokal) | `http://localhost:11434/v1` | `qwen3:14b` | bepul, internetsiz, kalit kerak emas |
| Claude | `AGENT_PROVIDER=anthropic` | `claude-opus-5-5` | + Claude'ning internet qidiruvi, refusal fallback |

Model **asboblarni (function calling / tool use)** qo'llashi shart. Kichik modellar (≤8B) ishlaydi,
lekin videolarni tanlash va oraliqni aniqlash sifati pastroq — 14B+ yoki bulutdagi model tavsiya etiladi.

**Ollama uchun:** standart kontekst (4096 token) agentga yetmaydi — subtitrlar kesilib qoladi. Serverni
`OLLAMA_CONTEXT_LENGTH=16384 ollama serve` bilan ishga tushiring. GPU'siz kompyuterda model har qadamda
bir necha daqiqa o'ylaydi — bunday holda bulutdagi xizmat (masalan, Gemini'ning bepul limiti) amaliyroq.

* Asboblar: `search_videos` (9 til × YouTube/Bilibili/Dailymotion/PeerTube), `get_video_details`
  (davomiylik, boblar, tavsif), `get_transcript` (vaqt belgilari bilan subtitr), `create_clip`, `report_results`.
* Xatolar o'zbekcha: noto'g'ri kalit, model topilmadi, kvota tugadi, model asboblarni qo'llamaydi,
  lokal server ishlamayapti va h.k.
* Cheklovlar: qadamlar (`AGENT_MAX_TURNS`), kesimlar soni va uzunligi, bir vaqtdagi agentlar
  (`AGENT_CONCURRENCY`, qolganlari navbatda), IP bo'yicha soatlik limit, umumiy vaqt (`AGENT_TIMEOUT_SECONDS`).
* Har bir sessiya va qadam bazada saqlanadi — sahifani yangilasangiz ham jarayon qaytadan ko'rinadi.

## Ishga tushirish

### 1. Bot (backend)

`../bot/.env` ga sayt uchun xizmat kaliti qo'shing (sayt o'z foydalanuvchilarini o'zi cheklaydi,
shuning uchun bot'ning daqiqalik limiti unga qo'llanmaydi):

```bash
SERVICE_API_KEYS=<uzun tasodifiy kalit>      # openssl rand -hex 24
```

```bash
cd ../bot && docker compose up -d --build
```

### 2. Sayt — Docker

```bash
cp .env.example .env
#   BOT_API_KEY      = bot'dagi SERVICE_API_KEYS kaliti
#   BOT_ADMIN_TOKEN  = bot'dagi ADMIN_TOKEN (monitoring uchun)
#   ADMIN_TOKEN      = /monitor sahifasi tokeni
#   LLM_BASE_URL / LLM_API_KEY / AGENT_MODEL = AI xizmati (pastdagi jadval)
docker compose up -d --build
```

Sayt: `http://localhost:8080` · Monitoring: `http://localhost:8080/monitor` · API: `http://localhost:8080/docs`

Sayt konteyneri bot'ning `searchingsystem_default` tarmog'iga ulanadi va unga `http://api:8000` orqali murojaat qiladi.

### 2. Sayt — lokal (Docker'siz)

```bash
uv sync
cp .env.example .env        # BOT_API_URL=http://localhost:8000
uv run uvicorn web.main:app --port 8080
```

Kalit/model ko'rsatilmasa ham sayt ishlayveradi: «Kesish» va «Fayllarim» bo'limlari ochiq,
agent esa nima yetishmayotganini aniq aytadi (monitoringda ham ko'rinadi).

## API (asosiylari)

| Endpoint | Vazifasi |
|---|---|
| `POST /api/agent/runs` | Agentni ishga tushirish: `{"prompt": "...", "mode": "auto"\|"find", "languages": [...], "platforms": [...], "max_results": 3, "clip_length": "~1 daqiqa"}` |
| `GET /api/agent/runs/{id}/events` | Server-Sent Events: qadamlar jonli (`step`), oxirida `end` |
| `GET /api/agent/runs/{id}`, `/steps` | Sessiya holati, natijalar, tokenlar / barcha qadamlar |
| `POST /api/agent/runs/{id}/messages` | Suhbatni davom ettirish |
| `POST /api/agent/runs/{id}/cancel` | To'xtatish |
| `POST /api/clips`, `POST /api/downloads` | Kesish / to'liq yuklash (bot'ga) |
| `GET /api/jobs?ids=a,b` | Vazifalar holati |
| `GET /files/{token}` | Tayyor fayl (Range — pleyerda oldinga/orqaga o'tish) |
| `GET /health`, `GET /metrics` | Holat (sayt + bot + AI xizmati), Prometheus metrikalari |
| `GET /api/admin/overview` | Monitoring ma'lumotlari (`Authorization: Bearer <ADMIN_TOKEN>`) |

## Loglar

`data/logs/` ichida:

* `web.log` — barcha jarayonlar (HTTP so'rovlar, agentlar), `web.errors.log` — faqat xatolar;
* `agent.jsonl` — agentning har bir qadami JSON qatorida: model chaqiruvi (vaqt, tokenlar, `request_id`),
  asbob chaqiruvi (natija, davomiylik, xato), sessiya yakuni.

Yuklash va kesish loglari bot'da: `../bot/data/logs/` va bot'ning `events` jadvali (monitoringda ko'rinadi).

## Testlar

```bash
uv run pytest        # soxta bot va soxta AI xizmatlari bilan, internet talab qilinmaydi
```

## Tuzilma

```
web/
  main.py            FastAPI: sahifalar, agent API + SSE, bot'ga proksi, monitoring
  agent/runner.py    agent tsikli (provayderdan mustaqil), cheklovlar, sessiya holati
  agent/llm.py       AI provayderlari: OpenAI-mos (Gemini, DeepSeek, Ollama, ...) va Claude
  agent/tools.py     asboblar sxemasi va bajaruvchi kod
  agent/prompts.py   tizim prompti
  bot_client.py      bot REST API klienti
  db.py              agent sessiyalari va qadamlari (SQLite yoki PostgreSQL)
  monitoring.py      tizim resurslari, Prometheus, rate limiter
  logging_setup.py   aylanuvchi log fayllar
  static/            index.html, app.js, styles.css, monitor.html
tests/               pytest
```
