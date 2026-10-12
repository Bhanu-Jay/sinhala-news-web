import datetime
import json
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
