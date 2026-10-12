import os
import sys
import django

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'sinhala_news_platform_backend.settings')
django.setup()

from news_app.services.video_spider import HiruVideoSpider
from news_app.services.summarizer import summarize_and_categorize


def run():
    if '--save' in sys.argv:
        from news_app.services.video_ingest import ingest_latest_videos
        print(f'Saved {ingest_latest_videos()} video(s) to the database.')
        return

    print('Listing + transcribing latest videos not already in the DB...')
    items = HiruVideoSpider().load_latest_news_items()
    print(f'Found {len(items)} new video(s) to process.\n')

    for item in items:
        # The SinBERT classifier misfiles ASR transcripts (and even clean video
        # titles), so the category comes from the same call as the summary.
        result = summarize_and_categorize(item.heading, item.content)
        summary, item.category, quality = result.summary, result.category, result.transcript_quality

        print('=' * 60)
        print(f'news_id:   {item.news_id}')
        print(f'heading:   {item.heading}')
        print(f'category:  {item.category}')
        print(f'quality:   {quality}')
        print(f'is story:  {result.is_news_story}')
        print(f'timestamp: {item.timestamp}')
        print(f'source:    {item.link_to_source}')
        print(f'transcript ({len(item.content)} chars):')
        print(item.content[:500])
        print('neutral summary:')
        print(summary)
        print()

    print('Dry run only -- nothing was saved to the database (pass --save to save).')


if __name__ == '__main__':
    run()
