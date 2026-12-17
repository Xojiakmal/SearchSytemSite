# Reja: SearchingSystem veb-sayti + AI agent

## 0. Mavjud holat

`../bot` — tayyor backend: FastAPI (`:8000`), Celery + Redis (`search`, `media` navbatlari),
PostgreSQL (metama'lumot), SQLite (yo'nalishlar katalogi), yt-dlp (proksi/User-Agent rotatsiyasi)
va FFmpeg (aniq kesish), loglar, `/health`, `/metrics`, admin panel. Telegram bot ham shu yerda.

Bot'da yo'q narsa: **AI agent** — foydalanuvchi oddiy tilda nima kerakligini yozadi
("kranni almashtirish qanday qilinadi — faqat almashtirish jarayonini kesib ber"), agent esa
o'zi qidiradi, videolarni ko'rib chiqadi, subtitrlardan kerakli lahzani topadi va kesishni
navbatga qo'yadi. Shu sababli veb-sayt alohida xizmat bo'ladi va bot'ning REST API'sidan foydalanadi.

## 1. Arxitektura

```
Brauzer ──► website (FastAPI, :8080)
              ├─ static: index.html / app.js / styles.css   (sayt: Agent, Kesish, Fayllarim, Monitoring)
              ├─ /api/agent/*   AI agent: istalgan OpenAI-mos model yoki Claude (tool use), SSE orqali jonli qadamlar
              ├─ /api/clips, /api/jobs, /api/catalog ...  → bot API'ga proksi (kalit serverda qoladi)
              ├─ /files/{token}  → bot'dan stream (yuklab olish havolasi sayt domenida)
              └─ /health, /metrics, /api/admin/*  monitoring
                       │
                       ▼ httpx
            bot API (:8000) ── Celery + Redis ── worker-search / worker-media (yt-dlp + FFmpeg)
                       │
              PostgreSQL + SQLite katalog
```

Agent sessiyalari va qadamlari saytning o'z bazasida (`WEB_DATABASE_URL`, standart SQLite;
Docker'da bot'ning PostgreSQL'iga ulash mumkin).

## 2. AI agent (provayder tanlanadi: Gemini, OpenAI, DeepSeek, OpenRouter, Groq, Ollama yoki Claude)

Agent tsikli: Messages API, qo'lda yozilgan tsikl (har bir qadam bazaga yoziladi va brauzerga
SSE orqali jonli uzatiladi). Adaptive thinking, `effort` sozlanadi, refusal uchun server-side
`fallbacks: "default"`.

Asboblar (tools):

| Asbob | Vazifasi | Qayerda bajariladi |
|---|---|---|
| `search_videos` | Ko'p tilli, ko'p platformali qidiruv (9 til × YouTube/Bilibili/Dailymotion/PeerTube), saralangan natijalar | bot `POST /api/search` + kutish |
| `get_video_details` | Sarlavha, davomiylik, tavsif, boblar (chapters), mavjud subtitrlar | bot `GET /api/videos/info` (yangi) |
| `get_transcript` | Vaqt belgilari bilan subtitr matni — kerakli lahzani aniq topish uchun | bot `GET /api/videos/transcript` (yangi) |
| `create_clip` | Topilgan oraliqni kesishni navbatga qo'yish | bot `POST /api/clips` |
| `report_results` | Yakuniy ro'yxat: videolar, oraliqlar, sabablari | sayt (UI uchun tuzilgan natija) |
| `web_search` (server tool) | Platformalardan tashqari keng qidiruv (ixtiyoriy) | Anthropic |

Rejimlar: **find** (faqat topish va oraliqlarni taklif qilish) va **auto** (topish + avtomatik kesish).
Cheklovlar: maksimal qadamlar soni, maksimal kesimlar soni, bir vaqtda ishlaydigan agentlar soni
(`AGENT_CONCURRENCY`), foydalanuvchi bo'yicha limit.

## 3. Bot'ga qo'shimchalar (faqat qo'shiladi, mavjud kod o'zgarmaydi)

* `app/core/video_probe.py` — `video_details(url)` va `video_transcript(url, lang)`:
  yt-dlp orqali (mavjud proksi/UA rotatsiyasi bilan), Redis keshi, subtitrlarni (json3/vtt)
  vaqt belgilari bilan bo'laklarga yig'ish.
* `GET /api/videos/info`, `GET /api/videos/transcript` endpointlari + testlar.

## 4. Funksional talablar → yechim

| Talab | Yechim |
|---|---|
| So'rovni qabul qilish | Agent sahifasi (erkin matn) va "Kesish" sahifasi (havola + `1:20-2:35, 5:00-5:30`) |
| Tekshirish | Saytda: URL/vaqt formati oldindan; bot'da: SSRF, davomiylik, chegaralar. Xatolar o'zbekcha |
| Yuklash va kesish | Bot (Celery + yt-dlp + FFmpeg) |
| Yetkazib berish | Kartochkada jonli progress, brauzer ichida ko'rish, "Yuklab olish" havolasi, "Fayllarim" ro'yxati |

## 5. Nofunksional talablar

* **Konkurentlik:** async FastAPI + httpx; agentlar `asyncio` semafori bilan; og'ir ish bot'ning Celery navbatlarida.
* **Bloklashga qarshi:** barcha yt-dlp so'rovlari bot orqali — proksi rotatsiyasi, User-Agent almashtirish, qayta urinishlar.
* **Xatolar:** bot ishlamasa, havola noto'g'ri, video yopiq, AI kaliti yo'q/limit — har biri uchun aniq xabar.
* **Xavfsizlik:** bot API kaliti faqat serverda; admin token; agent rate limit; HTML escaping.

## 6. Loglash va monitoring

* `data/logs/web.log`, `web.errors.log`, `agent.jsonl` (har bir agent qadami: asbob, davomiylik, tokenlar, xato).
* `/health` (sayt + bot + AI xizmati sozlanganmi), `/metrics` (Prometheus), `/monitor` sahifasi:
  agentlar statistikasi (soni, muvaffaqiyat, o'rtacha vaqt, tokenlar), CPU/RAM/disk, bot holati,
  navbatlar va worker'lar (bot admin API'sidan).

## 7. Bosqichlar

1. Bot: `video_probe` + 2 endpoint + testlar.
2. Sayt skeleti: config, loglash, baza, bot klienti, xatolar.
3. Agent: asboblar, tsikl, SSE, cheklovlar.
4. Frontend: Agent, Kesish, Fayllarim, Monitoring sahifalari.
5. Monitoring/health/metrics.
6. Testlar (bot va AI xizmatlari soxta klientlar bilan), Docker (`docker-compose.yml` bot tarmog'iga ulanadi), README.
7. Jonli tekshiruv: bot + sayt ishga tushirib, haqiqiy qidiruv/kesish.
