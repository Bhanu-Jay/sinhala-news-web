# Sinhala News Platform — Video Summarization Pivot

## Aim of the project

Originally a Django app that scraped Sinhala text news articles (Ada Derana,
Hiru, NewsFirst), classified them by category, and recommended articles to
logged-in users via embeddings + a Chroma vector store.

**Current pivot:** take a Sinhala news **video** as input instead of a
scraped article, and produce:
1. An automatic transcript (ASR),
2. A category (reusing the existing classifier),
3. An **unbiased, neutral-language text summary** of the story.

## What's been covered

### 1. ASR feasibility (the biggest open risk, now resolved)
- Tested OpenAI Whisper at every size (small, medium, large-v3) on a real
  Hiru News broadcast clip. **All three produced incoherent, unusable
  Sinhala** — confirmed this wasn't a bug (audio decode was verified
  healthy: consistent waveform energy, exact duration match). Sinhala is
  very underrepresented in Whisper's training data.
- Tested community Sinhala-finetuned Whisper models instead.
  **`Lingalingeswaran/whisper-small-sinhala_v3`** (HuggingFace) produced
  coherent, substantively correct transcripts — validated across 4 real
  clips spanning political, corruption/court, and infrastructure-safety
  stories.
- Found and ruled out a "fix" for an occasional end-of-segment repetition
  loop: adding `repetition_penalty`/`no_repeat_ngram_size` made quality
  *worse* (introduced garbled Romanized text). Left decoding at defaults;
  the loop is now just trimmed via simple text post-processing
  (`transcriber.py`), since it only affects long dense court/legal segments
  and never corrupts the rest of a transcript.

Full details: project memory `project_video_summarization_pivot.md`.

### 2. Pipeline built
| File | Purpose |
|---|---|
| `news_app/services/transcriber.py` | ASR wrapper — lazy model load, ffmpeg PATH setup (no system ffmpeg; uses bundled `imageio-ffmpeg`), repetition-loop trimming |
| `news_app/services/video_spider.py` | `HiruVideoSpider` — lists the channel's recent videos, skips ones already in the DB, downloads + transcribes new ones into `NewsItem`s (drops into the existing `Classifier` unchanged) |
| `news_app/services/summarizer.py` | `summarize_neutral()` — calls Claude (`claude-opus-5-5`, effort `medium`, server-side refusal fallbacks enabled) to produce a 2–4 sentence neutral Sinhala summary: preserves facts/names/numbers exactly, reframes allegations as allegations, skips over ASR noise instead of guessing |
| `news_app/models.py` + migration `0006_news_transcript` | Added `News.transcript` field to store the full ASR transcript alongside the existing short `abstract` |
| `scripts/run_video_ingest.py` | Dry-run harness proving the full chain: video → transcript → category → neutral summary. Validated working end-to-end (minus the summarizer step, which is wired in but not yet run — needs an API key, see below) |

### 3. Bug fixed
- `news_app/apps.py` was starting the real production APScheduler job on
  **every** Django command (`migrate`, `makemigrations`, any script using
  `django.setup()`), not just `runserver`. This caused one unintended live
  scrape during testing (~40 legitimate articles got saved to `db.sqlite3`
  earlier than expected — harmless, but surprising). Fixed: scheduler now
  only starts under `runserver`.

### 4. Dependencies added
`requirements.txt` gained: `yt-dlp`, `imageio-ffmpeg`, `anthropic`.

### 5. Since the first draft of this file
- Summarizer now returns `(summary, category, transcript_quality)` in one
  Claude call (`summarize_and_categorize`). SinBERT misfiled every ASR
  transcript as `business`/`sport`, so video items take Claude's category.
- First end-to-end run (2026-10-06, 9 Hiru videos) done with a real API key.
  Clips with mostly music/B-roll are dropped by `has_enough_speech`.
- `/video` test page (upload a clip -> transcript -> summary) for manual checks.
  Also accepts a video link (2026-10-18): downloaded with yt-dlp via the
  shared `download_audio()` in `video_spider.py`, max 20 min, title fills the headline.
- **Production wiring (2026-10-12):** `news_app/services/video_ingest.py`
  saves video items (`abstract` = neutral summary, `transcript` = full ASR,
  Chroma embedding of heading + summary). It runs as a second scheduler job,
  side by side with the text spiders, **opt-in** via `ENABLE_VIDEO_INGEST=1`
  (every 30 min, `VIDEO_INGEST_INTERVAL_SECONDS`). Manual run:
  `python scripts/run_video_ingest.py --save` (no flag = dry run).

### 6. Public summarizer page (2026-12-02)
- `/` is now the public summarizer (no login): `news_app/templates/news_app/summarizer.html`
  + `static/summarizer.css` / `summarizer.js`. The old `/video` page redirects (301) to `/`.
  The personalised article feed moved to `/news` and still needs a login.
- SEO: title/description, canonical, Open Graph, JSON-LD (WebApplication + FAQPage),
  `/robots.txt`, `/sitemap.xml`.
- Abuse limits now that it's public (`views.py`): per-IP rate limits (6 transcriptions,
  20 summaries per hour), one transcription at a time (others get 503), transcript cap
  15k chars on the summarize endpoint.
- Settings read `DJANGO_SECRET_KEY`, `DJANGO_DEBUG`, `DJANGO_ALLOWED_HOSTS`,
  `DJANGO_CSRF_TRUSTED_ORIGINS`, `TRUST_X_FORWARDED_FOR` from the environment
  (defaults unchanged for local dev). Hosting itself not done yet.

### 7. Transcription speed (2026-12-02)
- Measured on real Hiru clips: transcription was ~all of the wait (download ~6 s,
  Claude summary ~5 s). Cause: Sinhala is ~1.8 Whisper tokens/char and Whisper
  often loops ("ත්ත්ත්...") until each 30 s window's 448-token cap; that looped
  text was trimmed afterwards anyway.
- Fix in `transcriber.py`: a StoppingCriteria ends a window as soon as it loops
  (text before the loop is unchanged), torch uses all cores, and `wsgi.py`
  preloads the model at startup (`PRELOAD_ASR_MODEL=0` to skip).
  121 s ad clip: 221 s -> 44 s; 44 s news clip: 37 s -> 28 s.
- Tried and rejected: batching chunks (no gain on CPU); faster-whisper/CTranslate2
  int8 (no faster, it loops the same way); VAD filter (fast but drops speech).

### 8. Stop button (2026-12-02)
- The page sends a random `job_id` with each transcription; `POST /video/cancel`
  sets that job's event. Download (yt-dlp progress hook) and decoding (checked
  every token in the StoppingCriteria) stop within ~0.1-2 s, temp files are
  removed and the one-at-a-time slot is freed. Closing the tab sends the same
  cancel (sendBeacon). Stopping during the summary keeps the transcript so it
  can be resumed. Cancelled jobs answer 409 `{cancelled: true}`, not an error.
- Visitors now see plain error messages; raw yt-dlp/model errors go to the log only.

### 9. Error pages, logging, uptime check, privacy (2026-12-02)
- `templates/404.html` / `500.html` on a shared `news_app/site_base.html` (no
  context/DB needed, so the 500 page renders even when things are broken).
- Logging (`settings.LOGGING`): console always; daily files in `DJANGO_LOG_DIR`
  kept `LOG_RETENTION_DAYS`; alert emails to `DJANGO_ADMIN_EMAILS` for errors,
  throttled to one per distinct error per 10 min (`news_app/logging_filters.py`).
  Download failures are warnings (usually bad links), not alerts.
- `/healthz` for an uptime monitor: 200/503 with database, temp dir, disk space,
  API key checks; no secrets or error text in the response.
- `/privacy`: plain-language page; linked under the tool and in the footer, in sitemap.
- `.env.example` lists every setting the server needs.

## What to do next

1. ~~First real `--save` run~~ -- done 2026-10-12: 9/10 videos saved (1 download
   timeout, retried next run), all in Chroma and on the home page. Summaries
   are grounded and hedge allegations; categories look right. Issues seen:
   - ~~Duplicate stories / non-story clips~~ -- fixed 2026-10-12: the
     summarizer call also returns `is_news_story` and `same_story_as` (checked
     against visible video stories from the last 72h). Flagged clips are saved
     (`is_story`, `duplicate_of`, `transcript_quality` on `News`) so they aren't
     reprocessed, but hidden from the feed and Chroma. After backfill: 9 clips
     -> 5 shown (3 Chamara clips -> 1, STANDBY teaser hidden).
   - Video ids moved to their own `hiruvid_` prefix: sharing `hiru_` moved
     the Hiru *text* spider's resume cursor.
   - Open: the first clip of a story is the one shown, even when a later
     clip has a better transcript. Poor-transcript items are still shown.
2. **Decide whether to retire the text spiders** once video items look good.
3. **Other video sources** -- only Hiru has a video spider; Derana/NewsFirst
   would need the same.
4. **ASR quality** -- long/noisy clips (parliament, ads over speech) still
   garble; cloud ASR with si-LK support is the upgrade path if it matters.
   Sponsor reads also leak into transcripts.
5. **Housekeeping** -- `recommendation/services/embebedding_provider.py.bak`
   is a committed backup file.
6. ~~Commit~~ -- committed 2026-10-13 on branch `video-summarization-pivot`
   (not merged to `main` or pushed). Tests: `python manage.py test news_app`.
