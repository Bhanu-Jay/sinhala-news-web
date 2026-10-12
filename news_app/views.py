import json
import os
import tempfile
import time

from django.shortcuts import render
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.views.decorators.http import require_POST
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
from recommendation.services.recommendation import get_recommended_articles
from sinhala_news_platform_backend.settings import MIN_TRANSCRIPT_CHARS_PER_SECOND

logger = logging.getLogger(__name__)

# Transcription runs on CPU, so this page is meant for short test clips.
VIDEO_TEST_MAX_UPLOAD_BYTES = 200 * 1024 * 1024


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


@login_required(login_url='/users/login_user')
def video_test(request):
    return render(request, 'news_app/video_test.html', {
        'max_upload_mb': VIDEO_TEST_MAX_UPLOAD_BYTES // (1024 * 1024),
    })


@login_required(login_url='/users/login_user')
@require_POST
def video_transcribe(request):
    upload = request.FILES.get('video')
    if upload is None:
        return JsonResponse({'error': 'No file was uploaded.'}, status=400)
    if upload.size > VIDEO_TEST_MAX_UPLOAD_BYTES:
        return JsonResponse({'error': 'File is too large for a test clip.'}, status=400)

    suffix = os.path.splitext(upload.name)[1]
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        for chunk in upload.chunks():
            tmp.write(chunk)

    started = time.monotonic()
    try:
        transcript, duration = transcribe_with_duration(tmp.name)
    except Exception as e:
        logger.exception('Transcription failed for %s', upload.name)
        return JsonResponse({'error': f'Could not transcribe this file: {e}'}, status=500)
    finally:
        os.remove(tmp.name)

    return JsonResponse({
        'transcript': transcript,
        'duration_s': round(duration, 1),
        'chars': len(transcript),
        'chars_per_second': round(len(transcript) / duration, 1) if duration else None,
        'enough_speech': has_enough_speech(transcript, duration),
        'min_chars_per_second': MIN_TRANSCRIPT_CHARS_PER_SECOND,
        'seconds': round(time.monotonic() - started, 1),
    })


@login_required(login_url='/users/login_user')
@require_POST
def video_summarize(request):
    try:
        body = json.loads(request.body)
    except json.JSONDecodeError:
        return JsonResponse({'error': 'Invalid request body.'}, status=400)

    heading = (body.get('heading') or '').strip()
    transcript = (body.get('transcript') or '').strip()
    if not heading and not transcript:
        return JsonResponse({'error': 'Nothing to summarise: no title and no transcript.'}, status=400)

    started = time.monotonic()
    try:
        result = summarize_and_categorize(heading or '(no title given)', transcript)
    except Exception as e:
        logger.exception('Summarisation failed')
        return JsonResponse({'error': f'Summarisation failed: {e}'}, status=502)

    return JsonResponse({
        'summary': result.summary,
        'category': result.category,
        'transcript_quality': result.transcript_quality,
        'is_news_story': result.is_news_story,
        'seconds': round(time.monotonic() - started, 1),
    })
