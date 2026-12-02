import json
import os
import re
import shutil
import tempfile
import threading
import time
from functools import wraps
from urllib.parse import urlparse

from django.conf import settings
from django.core.cache import cache
from django.shortcuts import render
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, JsonResponse
from django.urls import reverse
from django.views.decorators.cache import cache_control
from django.db import connection
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST, require_safe
import logging
from rest_framework.decorators import api_view
from rest_framework.response import Response
from rest_framework.request import Request

from news_app.dto.news import NewsItem
from news_app.models import News
from news_app.services.classifier import Classifier
from news_app.services.news_query import get_home_news_items
from news_app.services.summarizer import summarize_and_categorize
from news_app.services.transcriber import has_enough_speech, transcribe_with_duration
from news_app.services.video_spider import VideoTooLongError, download_audio
from recommendation.services.recommendation import get_recommended_articles
from sinhala_news_platform_backend.settings import MIN_TRANSCRIPT_CHARS_PER_SECOND

logger = logging.getLogger(__name__)

# Transcription runs on CPU, so this page is meant for short test clips.
VIDEO_TEST_MAX_UPLOAD_BYTES = 200 * 1024 * 1024
VIDEO_TEST_MAX_LINK_SECONDS = 20 * 60

# Languages offered on the /video page: code -> (English name, native name).
VIDEO_TEST_LANGUAGES = {
    'si': ('Sinhala', 'සිංහල'),
    'ta': ('Tamil', 'தமிழ்'),
}
# The transcriber and summarizer are still Sinhala-only; add 'ta' here once
# they take a language (Tamil ASR model + Tamil summary prompt).
VIDEO_TEST_READY_LANGUAGES = {'si'}

# The summarizer is public (no login), and every request costs CPU time
# (Whisper) and a paid Claude call, so requests are limited per client IP.
# (limit, window seconds) per endpoint.
RATE_LIMITS = {
    'transcribe': (6, 60 * 60),
    'summarize': (20, 60 * 60),
}
# The summarize endpoint takes text from the browser; cap it so it can't be
# used to push arbitrary long documents through Claude. A 20 min clip at the
# fastest measured speech rate (~9 chars/s) is about 11k characters.
MAX_SUMMARY_TRANSCRIPT_CHARS = 15000
MAX_SUMMARY_HEADING_CHARS = 300

# Whisper on CPU can only do one clip at a time usefully; a second concurrent
# job would just halve the speed of both. Extra requests get a "busy" reply.
_transcribe_slot = threading.BoundedSemaphore(1)


# Stop button: the page sends a random job id with each transcription and can
# POST it to video_cancel. The running request checks the event while
# downloading and on every decoded token, so the CPU is freed right away.
# In-process, like _transcribe_slot (one worker process).
_JOB_ID_RE = re.compile(r'^[A-Za-z0-9-]{8,64}$')
_CANCEL_TTL_SECONDS = 60 * 60
_cancel_events: dict[str, tuple[threading.Event, float]] = {}
_cancel_lock = threading.Lock()


def _cancel_event_for(job_id: str | None) -> threading.Event:
    """The job's cancel event. A cancel can arrive before the job starts
    (e.g. during the upload), so either side may create it."""
    if not job_id or not _JOB_ID_RE.match(job_id):
        return threading.Event()  # not cancellable, but harmless
    now = time.monotonic()
    with _cancel_lock:
        for key in [k for k, (_, t) in _cancel_events.items() if now - t > _CANCEL_TTL_SECONDS]:
            del _cancel_events[key]
        entry = _cancel_events.get(job_id)
        if entry is None:
            entry = _cancel_events[job_id] = (threading.Event(), now)
        return entry[0]


def _forget_job(job_id: str | None) -> None:
    with _cancel_lock:
        _cancel_events.pop(job_id or '', None)


# yt-dlp error text -> what a visitor is told. The raw message (which can
# include internal hostnames and network details) only goes to the log.
_DOWNLOAD_ERROR_HINTS = [
    (('private video', 'members-only', 'sign in to confirm your age'),
     "This video is private or age-restricted, so it can't be opened."),
    (('video unavailable', 'has been removed', 'not available'),
     'This video is unavailable. It may have been removed.'),
    (('unsupported url', 'no video formats', 'unable to extract'),
     "This link doesn't point to a video we can open. Try a YouTube or Facebook video link."),
    (('http error 404', 'not found'),
     'Nothing was found at this link. Check that it is correct.'),
]


def _download_error_message(error: Exception) -> str:
    text = str(error).lower()
    for needles, message in _DOWNLOAD_ERROR_HINTS:
        if any(n in text for n in needles):
            return message
    return "We couldn't download this video. Check that the link is public and try again."


def _cancelled_response() -> JsonResponse:
    return JsonResponse({'error': 'Stopped.', 'cancelled': True}, status=409)


def _client_ip(request) -> str:
    if getattr(settings, 'TRUST_X_FORWARDED_FOR', False):
        forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '')
        if forwarded:
            return forwarded.split(',')[0].strip()
    return request.META.get('REMOTE_ADDR', '')


def rate_limited(bucket: str):
    """Rejects the request with 429 once the client IP used up its quota."""
    limit, window = RATE_LIMITS[bucket]

    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            key = f'ratelimit:{bucket}:{_client_ip(request)}'
            cache.add(key, 0, window)
            try:
                count = cache.incr(key)
            except ValueError:  # expired between add() and incr()
                cache.set(key, 1, window)
                count = 1
            if count > limit:
                return JsonResponse({'error': 'You have reached the limit for now. '
                                              'Please try again in an hour.'}, status=429)
            return view(request, *args, **kwargs)
        return wrapper
    return decorator


@login_required(login_url='/users/login_user')
def home(request):
    
    # Currently logged user
    current_user = request.user

    todays_news_items = get_home_news_items()
    
    recommended_articles = get_recommended_articles(todays_news_items, logger, current_user)

    print(recommended_articles)

    render_context = {
        "news_item_list": recommended_articles,
        "extra_news_list": todays_news_items
    }

    return render(request, 'news_app/home.html', render_context)

@api_view(['POST'])
def classify_article(request: Request):

    print(request.data)

    news_document = request.data.get('news_document')
    model_type = request.data.get('model_type')

    classifer = Classifier()
    if model_type == 'light':
        predicted_label = classifer.xgb_classify(news_document)

    else: # 'heavy'
        news_item = NewsItem()
        news_item.content = news_document
        predicted_items = classifer.bert_classify([news_item])

        predicted_label = predicted_items[0].category

    return Response({
        'category': predicted_label
    })


def summarizer_page(request):
    """The public landing page: upload a clip or paste a link, get a summary."""
    return render(request, 'news_app/summarizer.html', {
        'canonical_url': request.build_absolute_uri(reverse('summarizer')),
        'max_upload_mb': VIDEO_TEST_MAX_UPLOAD_BYTES // (1024 * 1024),
        'max_link_minutes': VIDEO_TEST_MAX_LINK_SECONDS // 60,
        'languages': [
            {'code': code, 'name': name, 'native': native, 'ready': code in VIDEO_TEST_READY_LANGUAGES}
            for code, (name, native) in VIDEO_TEST_LANGUAGES.items()
        ],
    })


def _language_error(language: str) -> JsonResponse | None:
    """Error response for a language the page can't process yet, else None."""
    if language not in VIDEO_TEST_LANGUAGES:
        return JsonResponse({'error': f'Unknown language "{language}".'}, status=400)
    if language not in VIDEO_TEST_READY_LANGUAGES:
        name = VIDEO_TEST_LANGUAGES[language][0]
        return JsonResponse({'error': f'{name} videos are not supported yet: the transcriber '
                                      f'and summarizer only handle Sinhala so far.'}, status=400)
    return None


def _transcription_response(transcript: str, duration: float, started: float, **extra) -> JsonResponse:
    return JsonResponse({
        'transcript': transcript,
        'duration_s': round(duration, 1),
        'chars': len(transcript),
        'chars_per_second': round(len(transcript) / duration, 1) if duration else None,
        'enough_speech': has_enough_speech(transcript, duration),
        'min_chars_per_second': MIN_TRANSCRIPT_CHARS_PER_SECOND,
        'seconds': round(time.monotonic() - started, 1),
        **extra,
    })


def _transcribe_link(url: str, cancel: threading.Event) -> JsonResponse:
    if urlparse(url).scheme not in ('http', 'https'):
        return JsonResponse({'error': 'Enter a full http(s) link to the video.'}, status=400)

    started = time.monotonic()
    tmp_dir = tempfile.mkdtemp()
    try:
        try:
            audio_path, info = download_audio(url, tmp_dir, VIDEO_TEST_MAX_LINK_SECONDS, cancel_event=cancel)
        except (VideoTooLongError, ValueError) as e:
            return JsonResponse({'error': str(e)}, status=400)
        except Exception as e:
            if cancel.is_set():  # yt-dlp may wrap our DownloadCancelled
                return _cancelled_response()
            # Usually a bad/private link from the visitor, so a warning, not an
            # alert. If *every* download fails (e.g. YouTube blocking the
            # server), the warnings in the log show it.
            logger.warning('Download failed for %s', url, exc_info=True)
            return JsonResponse({'error': _download_error_message(e)}, status=502)
        download_seconds = time.monotonic() - started

        try:
            transcript, duration = transcribe_with_duration(audio_path, cancel_event=cancel)
        except Exception as e:
            if cancel.is_set():
                return _cancelled_response()
            logger.exception('Transcription failed for %s', url)
            return JsonResponse({'error': 'Something went wrong while listening to this video. '
                                          'Please try again or use another clip.'}, status=500)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    return _transcription_response(
        transcript, duration, started,
        title=info.get('title') or '',
        source_url=info.get('webpage_url') or url,
        download_seconds=round(download_seconds, 1),
    )


@require_POST
@rate_limited('transcribe')
def video_transcribe(request):
    """Transcribes either an uploaded file ('video') or a video link ('url')."""
    error = _language_error(request.POST.get('language') or 'si')
    if error:
        return error

    job_id = request.POST.get('job_id')
    cancel = _cancel_event_for(job_id)
    try:
        if cancel.is_set():  # stopped while the file was still uploading
            return _cancelled_response()
        if not _transcribe_slot.acquire(blocking=False):
            return JsonResponse({'error': 'Another video is being processed right now. '
                                          'Please try again in a minute or two.'}, status=503)
        try:
            url = (request.POST.get('url') or '').strip()
            if url:
                return _transcribe_link(url, cancel)
            return _transcribe_upload(request, cancel)
        finally:
            _transcribe_slot.release()
    finally:
        _forget_job(job_id)


@require_POST
def video_cancel(request):
    """Stop button (and closing the tab): cancels the job with this id."""
    job_id = request.POST.get('job_id')
    if not job_id or not _JOB_ID_RE.match(job_id):
        return JsonResponse({'error': 'Invalid job id.'}, status=400)
    _cancel_event_for(job_id).set()
    return JsonResponse({'cancelled': True})


def _transcribe_upload(request, cancel: threading.Event) -> JsonResponse:
    upload = request.FILES.get('video')
    if upload is None:
        return JsonResponse({'error': 'No file was uploaded and no link was given.'}, status=400)
    if upload.size > VIDEO_TEST_MAX_UPLOAD_BYTES:
        return JsonResponse({'error': 'This file is too large. Please trim the clip and try again.'}, status=400)

    suffix = os.path.splitext(upload.name)[1]
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        for chunk in upload.chunks():
            tmp.write(chunk)

    started = time.monotonic()
    try:
        transcript, duration = transcribe_with_duration(tmp.name, cancel_event=cancel)
    except Exception as e:
        if cancel.is_set():
            return _cancelled_response()
        logger.exception('Transcription failed for %s', upload.name)
        return JsonResponse({'error': "We couldn't read this file. Make sure it is a video or "
                                      'audio file that plays on your device.'}, status=500)
    finally:
        os.remove(tmp.name)

    return _transcription_response(transcript, duration, started)


@require_POST
@rate_limited('summarize')
def video_summarize(request):
    try:
        body = json.loads(request.body)
    except json.JSONDecodeError:
        return JsonResponse({'error': 'Invalid request body.'}, status=400)

    error = _language_error(body.get('language') or 'si')
    if error:
        return error

    heading = (body.get('heading') or '').strip()
    transcript = (body.get('transcript') or '').strip()
    if not heading and not transcript:
        return JsonResponse({'error': 'Nothing to summarise: no title and no transcript.'}, status=400)
    if len(transcript) > MAX_SUMMARY_TRANSCRIPT_CHARS or len(heading) > MAX_SUMMARY_HEADING_CHARS:
        return JsonResponse({'error': 'The transcript is too long to summarise.'}, status=400)

    started = time.monotonic()
    try:
        result = summarize_and_categorize(heading or '(no title given)', transcript)
    except Exception as e:
        logger.exception('Summarisation failed')
        return JsonResponse({'error': "We couldn't write the summary just now. "
                                      'Please try again in a moment.'}, status=502)

    return JsonResponse({
        'summary': result.summary,
        'category': result.category,
        'transcript_quality': result.transcript_quality,
        'is_news_story': result.is_news_story,
        'seconds': round(time.monotonic() - started, 1),
    })


PRIVACY_PAGE_UPDATED = '2026-12-02'


def privacy_page(request):
    import datetime
    return render(request, 'news_app/privacy.html', {
        'canonical_url': request.build_absolute_uri(reverse('privacy')),
        'updated': datetime.date.fromisoformat(PRIVACY_PAGE_UPDATED),
        'log_retention_days': settings.LOG_RETENTION_DAYS,
        'contact_email': settings.PRIVACY_CONTACT_EMAIL,
    })


# Free disk below this means uploads/downloads will start failing.
HEALTH_MIN_FREE_DISK_BYTES = 1024 ** 3


@require_safe
@never_cache
def healthz(request):
    """For an uptime monitor: 200 when the site can do its job, else 503.

    Cheap on purpose (no Anthropic/YouTube calls), so it can be polled every
    minute. Failure details go to the log, not into the public response.
    """
    checks = {}

    def check(name, fn):
        try:
            checks[name] = 'ok' if fn() else 'fail'
        except Exception:
            logger.exception('Health check %s raised', name)
            checks[name] = 'fail'

    def database():
        with connection.cursor() as cursor:
            cursor.execute('SELECT 1')
            return cursor.fetchone() == (1,)

    def temp_writable():
        with tempfile.NamedTemporaryFile() as f:
            f.write(b'ok')
        return True

    check('database', database)
    check('temp_writable', temp_writable)
    check('disk_space', lambda: shutil.disk_usage(tempfile.gettempdir()).free >= HEALTH_MIN_FREE_DISK_BYTES)
    check('summarizer_key', lambda: bool(os.environ.get('ANTHROPIC_API_KEY')))

    from news_app.services import transcriber
    healthy = all(v == 'ok' for v in checks.values())
    if not healthy:
        logger.error('Health check failed: %s', checks)
    return JsonResponse({
        'status': 'ok' if healthy else 'fail',
        'checks': checks,
        # Informational: the model loads in the background after a restart.
        'speech_model': 'loaded' if transcriber._asr_pipeline is not None else 'not loaded yet',
    }, status=200 if healthy else 503)


@require_GET
@cache_control(max_age=86400, public=True)
def robots_txt(request):
    lines = [
        'User-agent: *',
        'Allow: /$',
        'Disallow: /admin/',
        'Disallow: /users/',
        'Disallow: /news',
        'Disallow: /video/',
        'Disallow: /healthz',
        f"Sitemap: {request.build_absolute_uri(reverse('sitemap_xml'))}",
    ]
    return HttpResponse('\n'.join(lines) + '\n', content_type='text/plain')


@require_GET
@cache_control(max_age=86400, public=True)
def sitemap_xml(request):
    home = request.build_absolute_uri(reverse('summarizer'))
    privacy = request.build_absolute_uri(reverse('privacy'))
    xml = ('<?xml version="1.0" encoding="UTF-8"?>\n'
           '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
           f'  <url><loc>{home}</loc><changefreq>weekly</changefreq><priority>1.0</priority></url>\n'
           f'  <url><loc>{privacy}</loc><changefreq>yearly</changefreq><priority>0.3</priority></url>\n'
           '</urlset>\n')
    return HttpResponse(xml, content_type='application/xml')
