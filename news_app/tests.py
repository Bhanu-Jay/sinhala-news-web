import datetime
import json
import os
from types import SimpleNamespace
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from news_app.dto.news import NewsItem
from news_app.models import News
from news_app.services import summarizer, video_ingest
from news_app.services.news_query import get_home_news_items
from news_app.services.summarizer import VideoSummary


def make_item(n: int, minutes_ago: int) -> NewsItem:
    item = NewsItem()
    item.news_id = f'hiruvid_{n}'
    item.heading = f'heading {n}'
    item.content = f'transcript {n}'
    item.timestamp = timezone.now() - datetime.timedelta(minutes=minutes_ago)
    item.link_to_source = f'https://www.youtube.com/watch?v={n}'
    return item


class VideoIngestTests(TestCase):
    """Runs ingest with the spider, Claude, embeddings and Chroma stubbed out."""

    def run_ingest(self, items, summaries):
        calls = []

        def fake_summarize(heading, transcript, recent_stories):
            calls.append((heading, [news_id for news_id, _, _ in recent_stories]))
            result = summaries[heading]
            if isinstance(result, Exception):
                raise result
            return result

        chroma = mock.Mock()
        with mock.patch.object(video_ingest, 'get_chroma_db_collection', return_value=chroma), \
                mock.patch.object(video_ingest.HiruVideoSpider, 'load_latest_news_items', return_value=items), \
                mock.patch.object(video_ingest, 'summarize_and_categorize', side_effect=fake_summarize), \
                mock.patch.object(video_ingest, 'get_sbert_embedding', return_value=mock.Mock(tolist=lambda: [0.1])):
            saved = video_ingest.ingest_latest_videos()
        return saved, calls, chroma

    def test_saves_story_with_summary_transcript_and_embedding(self):
        saved, _, chroma = self.run_ingest(
            [make_item(0, 5)],
            {'heading 0': VideoSummary('summary 0', 'security', 'good', True, None)},
        )

        self.assertEqual(saved, 1)
        news = News.objects.get(news_id='hiruvid_0')
        self.assertEqual(news.abstract, 'summary 0')
        self.assertEqual(news.transcript, 'transcript 0')
        self.assertEqual(news.category, 'security')
        self.assertEqual(news.transcript_quality, 'good')
        chroma.add.assert_called_once()

    def test_duplicates_and_non_stories_are_saved_but_hidden(self):
        # The spider lists newest first; the oldest clip must win.
        items = [make_item(2, 1), make_item(1, 2), make_item(0, 3)]
        saved, calls, chroma = self.run_ingest(items, {
            'heading 0': VideoSummary('s0', 'security', 'good', True, None),
            'heading 1': VideoSummary('s1', 'security', 'partial', True, 'hiruvid_0'),
            'heading 2': VideoSummary('s2', 'local', 'good', False, None),
        })

        self.assertEqual(saved, 3)
        self.assertEqual(calls[0], ('heading 0', []))
        self.assertEqual(calls[1], ('heading 1', ['hiruvid_0']))
        self.assertEqual(News.objects.get(news_id='hiruvid_1').duplicate_of.news_id, 'hiruvid_0')
        self.assertFalse(News.objects.get(news_id='hiruvid_2').is_story)
        self.assertEqual(chroma.add.call_count, 1)
        self.assertEqual([n.news_id for n in get_home_news_items()], ['hiruvid_0'])

    def test_summarizer_failure_saves_nothing_so_next_run_retries(self):
        saved, _, chroma = self.run_ingest(
            [make_item(0, 5)],
            {'heading 0': RuntimeError('Connection error.')},
        )

        self.assertEqual(saved, 0)
        self.assertFalse(News.objects.filter(news_id='hiruvid_0').exists())
        chroma.add.assert_not_called()


class SummarizerTests(TestCase):
    """Checks the request built for Claude and how its JSON reply is parsed."""

    def summarize(self, reply: dict, recent_stories=None):
        response = SimpleNamespace(
            stop_reason='end_turn',
            content=[SimpleNamespace(type='text', text=json.dumps(reply))],
        )
        client = mock.Mock()
        client.beta.messages.create.return_value = response
        with mock.patch.object(summarizer, '_get_client', return_value=client):
            result = summarizer.summarize_and_categorize('title', 'transcript', recent_stories)
        return result, client.beta.messages.create.call_args.kwargs

    def test_duplicate_choices_are_limited_to_given_ids(self):
        recent = [('hiruvid_a', 'old heading', 'old summary')]
        result, request = self.summarize({
            'summary': ' සාරාංශය ', 'category': 'security', 'transcript_quality': 'good',
            'is_news_story': True, 'same_story_as': 'hiruvid_a',
        }, recent)

        schema = request['output_config']['format']['schema']
        self.assertEqual(schema['properties']['same_story_as']['enum'], ['hiruvid_a', 'none'])
        self.assertIn('[hiruvid_a] old heading', request['messages'][0]['content'])
        self.assertEqual(result, VideoSummary('සාරාංශය', 'security', 'good', True, 'hiruvid_a'))

    def test_none_means_no_duplicate(self):
        result, request = self.summarize({
            'summary': 's', 'category': 'local', 'transcript_quality': 'poor',
            'is_news_story': False, 'same_story_as': 'none',
        })

        self.assertEqual(request['output_config']['format']['schema']['properties']['same_story_as']['enum'], ['none'])
        self.assertIsNone(result.same_story_as)
        self.assertFalse(result.is_news_story)


class VideoTranscribeLinkTests(TestCase):
    """The summarizer page's link mode, with yt-dlp and Whisper stubbed out."""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()  # rate-limit counters

    def post_link(self, url):
        from django.urls import reverse
        return self.client.post(reverse('video_transcribe'), {'url': url})

    def test_link_is_downloaded_and_transcribed(self):
        from news_app import views
        info = {'title': 'පුවත් සිරස', 'webpage_url': 'https://www.youtube.com/watch?v=abc'}
        with mock.patch.object(views, 'download_audio', return_value=('audio.m4a', info)) as download, \
                mock.patch.object(views, 'transcribe_with_duration', return_value=('අ' * 300, 60.0)) as transcribe:
            res = self.post_link('https://youtu.be/abc')

        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data['title'], 'පුවත් සිරස')
        self.assertEqual(data['chars'], 300)
        self.assertTrue(data['enough_speech'])
        self.assertEqual(download.call_args.args[0], 'https://youtu.be/abc')
        self.assertEqual(download.call_args.args[2], views.VIDEO_TEST_MAX_LINK_SECONDS)
        transcribe.assert_called_once()
        self.assertEqual(transcribe.call_args.args, ('audio.m4a',))
        self.assertIn('cancel_event', transcribe.call_args.kwargs)

    def test_non_http_link_is_rejected_without_downloading(self):
        from news_app import views
        with mock.patch.object(views, 'download_audio') as download:
            res = self.post_link('file:///etc/passwd')
        self.assertEqual(res.status_code, 400)
        download.assert_not_called()

    def test_too_long_video_returns_the_reason(self):
        from news_app import views
        error = views.VideoTooLongError('The video is 45 min long; the limit is 20 min.')
        with mock.patch.object(views, 'download_audio', side_effect=error), \
                mock.patch.object(views, 'transcribe_with_duration') as transcribe:
            res = self.post_link('https://www.youtube.com/watch?v=long')
        self.assertEqual(res.status_code, 400)
        self.assertIn('45 min', res.json()['error'])
        transcribe.assert_not_called()


class VideoLanguageTests(TestCase):
    """The summarizer page's language choice, before Tamil is wired into the backend."""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()

    def test_page_offers_tamil_as_not_ready(self):
        from django.urls import reverse
        res = self.client.get(reverse('summarizer'))
        languages = {lang['code']: lang['ready'] for lang in res.context['languages']}
        self.assertEqual(languages, {'si': True, 'ta': False})
        self.assertContains(res, 'தமிழ்')

    def test_tamil_transcription_is_rejected_without_downloading(self):
        from django.urls import reverse
        from news_app import views
        with mock.patch.object(views, 'download_audio') as download:
            res = self.client.post(reverse('video_transcribe'), {'url': 'https://youtu.be/abc', 'language': 'ta'})
        self.assertEqual(res.status_code, 400)
        self.assertIn('Tamil', res.json()['error'])
        download.assert_not_called()

    def test_unknown_language_is_rejected_by_summarize(self):
        from django.urls import reverse
        from news_app import views
        with mock.patch.object(views, 'summarize_and_categorize') as summarize:
            res = self.client.post(reverse('video_summarize'), json.dumps({'heading': 'x', 'language': 'fr'}),
                                   content_type='application/json')
        self.assertEqual(res.status_code, 400)
        summarize.assert_not_called()

    def test_missing_language_defaults_to_sinhala(self):
        from django.urls import reverse
        from news_app import views
        result = summarizer.VideoSummary('සාරාංශය', 'local', 'good', True, None)
        with mock.patch.object(views, 'summarize_and_categorize', return_value=result):
            res = self.client.post(reverse('video_summarize'), json.dumps({'heading': 'x', 'transcript': 'y'}),
                                   content_type='application/json')
        self.assertEqual(res.status_code, 200)


class PublicSummarizerTests(TestCase):
    """The summarizer is the public landing page: no login, rate limited."""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()

    def test_landing_page_is_public_and_indexable(self):
        res = self.client.get('/')
        self.assertEqual(res.status_code, 200)
        self.assertTemplateUsed(res, 'news_app/summarizer.html')
        self.assertContains(res, '<link rel="canonical" href="http://testserver/"')
        self.assertContains(res, 'application/ld+json')

    def test_old_video_address_redirects_permanently(self):
        res = self.client.get('/video')
        self.assertEqual(res.status_code, 301)
        self.assertEqual(res['Location'], '/')

    def test_news_feed_still_needs_login(self):
        res = self.client.get('/news')
        self.assertEqual(res.status_code, 302)
        self.assertIn('/users/login_user', res['Location'])

    def test_robots_and_sitemap(self):
        robots = self.client.get('/robots.txt').content.decode()
        self.assertIn('Sitemap: http://testserver/sitemap.xml', robots)
        self.assertIn('Disallow: /admin/', robots)
        sitemap = self.client.get('/sitemap.xml')
        self.assertEqual(sitemap['Content-Type'], 'application/xml')
        self.assertIn('<loc>http://testserver/</loc>', sitemap.content.decode())

    def test_summarize_works_without_login(self):
        from django.urls import reverse
        from news_app import views
        result = summarizer.VideoSummary('සාරාංශය', 'local', 'good', True, None)
        with mock.patch.object(views, 'summarize_and_categorize', return_value=result):
            res = self.client.post(reverse('video_summarize'), json.dumps({'heading': 'x', 'transcript': 'y'}),
                                   content_type='application/json')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()['summary'], 'සාරාංශය')

    def test_summarize_rejects_oversized_transcript(self):
        from django.urls import reverse
        from news_app import views
        with mock.patch.object(views, 'summarize_and_categorize') as summarize:
            res = self.client.post(reverse('video_summarize'),
                                   json.dumps({'heading': 'x', 'transcript': 'අ' * (views.MAX_SUMMARY_TRANSCRIPT_CHARS + 1)}),
                                   content_type='application/json')
        self.assertEqual(res.status_code, 400)
        summarize.assert_not_called()

    def test_transcribe_is_rate_limited_per_ip(self):
        from django.urls import reverse
        from news_app import views
        limit = views.RATE_LIMITS['transcribe'][0]
        for _ in range(limit):
            res = self.client.post(reverse('video_transcribe'), {'url': 'not-a-link'})
            self.assertEqual(res.status_code, 400)
        res = self.client.post(reverse('video_transcribe'), {'url': 'not-a-link'})
        self.assertEqual(res.status_code, 429)
        # A different client is unaffected.
        res = self.client.post(reverse('video_transcribe'), {'url': 'not-a-link'}, REMOTE_ADDR='10.0.0.9')
        self.assertEqual(res.status_code, 400)

    def test_second_transcription_while_busy_gets_503(self):
        from django.urls import reverse
        from news_app import views
        self.assertTrue(views._transcribe_slot.acquire(blocking=False))
        try:
            with mock.patch.object(views, 'download_audio') as download:
                res = self.client.post(reverse('video_transcribe'), {'url': 'https://youtu.be/abc'})
        finally:
            views._transcribe_slot.release()
        self.assertEqual(res.status_code, 503)
        download.assert_not_called()


class TranscriberLoopStopTests(TestCase):
    """Whisper loops are cut off during decoding (they were most of the CPU time)."""

    def test_detects_short_and_long_repeating_units(self):
        from news_app.services.transcriber import _ends_in_loop
        self.assertTrue(_ends_in_loop([1, 2, 3] + [7] * 16))
        self.assertTrue(_ends_in_loop([1, 2] + [5, 6, 7, 8, 9] * 4))

    def test_normal_text_is_not_a_loop(self):
        from news_app.services.transcriber import _ends_in_loop
        self.assertFalse(_ends_in_loop(list(range(200))))
        self.assertFalse(_ends_in_loop([1, 2] + [5, 6, 7, 8, 9] * 3))
        self.assertFalse(_ends_in_loop([7] * 15))

    def test_criteria_flags_each_sequence_separately(self):
        import torch
        from news_app.services.transcriber import _loop_stopping_criteria
        ids = torch.tensor([list(range(100, 120)), [1, 2, 3, 4] + [9] * 16])
        self.assertEqual(_loop_stopping_criteria()(ids, None).tolist(), [False, True])


class FriendlyErrorTests(TestCase):
    """Visitors see plain messages; raw tool errors only go to the log."""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()

    def test_raw_download_errors_are_not_shown(self):
        from django.urls import reverse
        from news_app import views
        raw = RuntimeError("ERROR: [youtube] x: Failed to resolve 'www.youtube.com' ([Errno 11001] getaddrinfo failed)")
        with mock.patch.object(views, 'download_audio', side_effect=raw),                 mock.patch.object(views.logger, 'warning') as log_warning:
            res = self.client.post(reverse('video_transcribe'), {'url': 'https://youtu.be/x'})
        self.assertEqual(res.status_code, 502)
        self.assertNotIn('getaddrinfo', res.json()['error'])
        self.assertIn('public', res.json()['error'])
        # Bad links are common, so a warning in the log rather than an alert email.
        log_warning.assert_called_once()
        self.assertTrue(log_warning.call_args.kwargs.get('exc_info'))

    def test_known_download_errors_get_a_specific_message(self):
        from news_app import views
        self.assertIn('private', views._download_error_message(RuntimeError('ERROR: Private video. Sign in')))
        self.assertIn('unavailable', views._download_error_message(RuntimeError('ERROR: Video unavailable')))


class StopButtonTests(TestCase):
    """The page's Stop button: cancels the server job without errors or leaks."""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()

    def post(self, name, data):
        from django.urls import reverse
        return self.client.post(reverse(name), data)

    def test_cancel_rejects_bad_job_ids(self):
        self.assertEqual(self.post('video_cancel', {}).status_code, 400)
        self.assertEqual(self.post('video_cancel', {'job_id': '../../etc'}).status_code, 400)
        self.assertEqual(self.post('video_cancel', {'job_id': 'abc12345-ok'}).status_code, 200)

    def test_cancel_during_upload_skips_the_work(self):
        from news_app import views
        self.post('video_cancel', {'job_id': 'job-before-start'})
        with mock.patch.object(views, 'download_audio') as download:
            res = self.post('video_transcribe', {'url': 'https://youtu.be/abc', 'job_id': 'job-before-start'})
        self.assertEqual(res.status_code, 409)
        self.assertTrue(res.json()['cancelled'])
        download.assert_not_called()
        self.assertNotIn('job-before-start', views._cancel_events)

    def test_cancel_mid_transcription_frees_the_server(self):
        from news_app import views
        from news_app.services.transcriber import TranscriptionCancelled

        def stopped_midway(path, cancel_event=None):
            self.post('video_cancel', {'job_id': 'job-midway-1'})  # user presses Stop
            self.assertTrue(cancel_event.is_set())
            raise TranscriptionCancelled()

        with mock.patch.object(views, 'download_audio', return_value=('a.m4a', {})), \
                mock.patch.object(views, 'transcribe_with_duration', side_effect=stopped_midway), \
                mock.patch.object(views.logger, 'exception') as log_error:
            res = self.post('video_transcribe', {'url': 'https://youtu.be/abc', 'job_id': 'job-midway-1'})
        self.assertEqual(res.status_code, 409)
        log_error.assert_not_called()  # a stop is not an error
        self.assertNotIn('job-midway-1', views._cancel_events)

        # The one-at-a-time slot was released: the next video runs normally.
        with mock.patch.object(views, 'download_audio', return_value=('a.m4a', {})), \
                mock.patch.object(views, 'transcribe_with_duration', return_value=('අ' * 100, 30.0)):
            res = self.post('video_transcribe', {'url': 'https://youtu.be/next', 'job_id': 'job-next-1'})
        self.assertEqual(res.status_code, 200)

    def test_download_failure_after_cancel_is_reported_as_stopped(self):
        from news_app import views

        def wrapped_cancel(url, dest, limit, cancel_event=None):
            cancel_event.set()
            raise RuntimeError('ERROR: DownloadCancelled')  # how yt-dlp may wrap it

        with mock.patch.object(views, 'download_audio', side_effect=wrapped_cancel):
            res = self.post('video_transcribe', {'url': 'https://youtu.be/abc', 'job_id': 'job-dl-cancel'})
        self.assertEqual(res.status_code, 409)

    def test_decoding_aborts_once_cancelled(self):
        import threading
        import torch
        from news_app.services.transcriber import TranscriptionCancelled, _loop_stopping_criteria
        event = threading.Event()
        criteria = _loop_stopping_criteria(event)
        ids = torch.tensor([list(range(20))])
        self.assertEqual(criteria(ids, None).tolist(), [False])
        event.set()
        with self.assertRaises(TranscriptionCancelled):
            criteria(ids, None)


class ErrorPagesTests(TestCase):
    """Friendly 404/500 pages (tests run with DEBUG=False, like production)."""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()

    def test_404_page_is_friendly(self):
        res = self.client.get('/no-such-page')
        self.assertEqual(res.status_code, 404)
        self.assertContains(res, "This page doesn't exist.", status_code=404)
        self.assertContains(res, 'href="/"', status_code=404)
        self.assertContains(res, 'noindex', status_code=404)

    def test_500_page_is_friendly_and_alerts_once(self):
        from django.core import mail
        from django.test import override_settings
        from news_app import views
        self.client.raise_request_exception = False
        with override_settings(ADMINS=[('Admin', 'admin@example.com')]), \
                mock.patch.object(views, 'render', side_effect=RuntimeError('boom')):
            first = self.client.get('/privacy')
            second = self.client.get('/privacy')
        self.assertEqual(first.status_code, 500)
        self.assertContains(first, 'Something went wrong on our side.', status_code=500)
        self.assertNotContains(first, 'boom', status_code=500)
        # One alert email for the same error, not one per request.
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('boom', mail.outbox[0].body)
        self.assertEqual(second.status_code, 500)


class HealthCheckTests(TestCase):

    def test_healthy(self):
        with mock.patch.dict(os.environ, {'ANTHROPIC_API_KEY': 'test-key'}):
            res = self.client.get('/healthz')
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data['status'], 'ok')
        self.assertEqual(set(data['checks']), {'database', 'temp_writable', 'disk_space', 'summarizer_key'})
        self.assertNotIn('test-key', res.content.decode())
        self.assertIn('no-cache', res['Cache-Control'])

    def test_missing_key_fails_with_503(self):
        env = {k: v for k, v in os.environ.items() if k != 'ANTHROPIC_API_KEY'}
        with mock.patch.dict(os.environ, env, clear=True):
            res = self.client.get('/healthz')
        self.assertEqual(res.status_code, 503)
        self.assertEqual(res.json()['checks']['summarizer_key'], 'fail')

    def test_database_error_fails_without_leaking_details(self):
        from news_app import views
        with mock.patch.object(views.connection, 'cursor', side_effect=RuntimeError('db password wrong')), \
                mock.patch.dict(os.environ, {'ANTHROPIC_API_KEY': 'k'}):
            res = self.client.get('/healthz')
        self.assertEqual(res.status_code, 503)
        self.assertNotIn('password', res.content.decode())

    def test_head_requests_work_for_uptime_monitors(self):
        with mock.patch.dict(os.environ, {'ANTHROPIC_API_KEY': 'k'}):
            self.assertEqual(self.client.head('/healthz').status_code, 200)


class PrivacyPageTests(TestCase):

    def test_page_states_what_is_sent_where(self):
        res = self.client.get('/privacy')
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'Anthropic')
        self.assertContains(res, 'Google Fonts')
        self.assertContains(res, 'deleted after 30 days')
        self.assertNotContains(res, 'mailto:')  # no contact address configured

    def test_contact_shown_when_configured(self):
        from django.test import override_settings
        with override_settings(PRIVACY_CONTACT_EMAIL='privacy@example.com'):
            res = self.client.get('/privacy')
        self.assertContains(res, 'mailto:privacy@example.com')

    def test_linked_from_home_and_in_sitemap(self):
        self.assertContains(self.client.get('/'), 'href="/privacy"')
        self.assertIn('/privacy</loc>', self.client.get('/sitemap.xml').content.decode())
