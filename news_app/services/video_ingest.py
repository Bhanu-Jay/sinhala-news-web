import datetime

from django.utils import timezone

from news_app.dto.news import NewsItem
from news_app.models import News
from news_app.services.summarizer import summarize_and_categorize
from news_app.services.video_spider import HiruVideoSpider
from recommendation.services.vector_db_provider import get_chroma_db_collection
from recommendation.services.embebedding_provider import get_sbert_embedding
from sinhala_news_platform_backend.settings import VIDEO_DEDUP_WINDOW_HOURS

# Keeps the duplicate check's prompt short on busy news days.
MAX_DEDUP_CANDIDATES = 40


def _recent_stories(before: datetime.datetime) -> list[tuple[str, str, str]]:
    """Already-saved, visible video stories a new clip could be a repeat of."""
    since = min(before, timezone.now()) - datetime.timedelta(hours=VIDEO_DEDUP_WINDOW_HOURS)
    stories = (News.objects
               .exclude(transcript='')
               .filter(is_story=True, duplicate_of__isnull=True, date__gte=since)
               .order_by('-date')[:MAX_DEDUP_CANDIDATES])
    return [(n.news_id, n.heading, n.abstract) for n in stories]


def save_video_item(item: NewsItem, chroma_collection) -> bool:
    """Summarises one transcribed video and saves it. Returns True if a new
    row was saved. Raises if the summary call fails, so nothing is saved
    and the next run retries the video."""
    # The SinBERT classifier misfiles ASR transcripts, so the category
    # comes from the same call as the summary.
    result = summarize_and_categorize(item.heading, item.content, _recent_stories(item.timestamp))
    item.category = result.category

    duplicate_of = News.objects.filter(news_id=result.same_story_as).first() if result.same_story_as else None
    status = ('not a story' if not result.is_news_story
              else f'duplicate of {duplicate_of.news_id}' if duplicate_of
              else 'new story')
    print(f'Saving video news id: {item.news_id}, Category: {item.category}, '
          f'Transcript: {result.transcript_quality}, {status}')

    _, created = News.objects.get_or_create(
        news_id=item.news_id,
        defaults=dict(
            date=item.timestamp,
            heading=item.heading,
            category=item.category,
            link_to_source=item.link_to_source,
            abstract=result.summary,
            transcript=item.content,
            transcript_quality=result.transcript_quality,
            is_story=result.is_news_story,
            duplicate_of=duplicate_of,
        )
    )
    # Hidden items stay out of Chroma so recommendations never surface them.
    if not created or duplicate_of or not result.is_news_story:
        return created

    # Embed the summary, not the raw transcript: it carries the same story
    # without the ASR noise and sponsor reads.
    chroma_collection.add(
        ids=[item.news_id],
        embeddings=[get_sbert_embedding(f'{item.heading}\n{result.summary}').tolist()],
        metadatas=[{'timestamp': item.get_posix_timstamp()}]
    )
    return True


def ingest_latest_videos() -> int:
    """Transcribes, summarises and saves the channel's newest videos.

    Returns the number of videos saved (including hidden duplicates and
    non-stories, which are kept so later runs don't reprocess them).
    """
    chroma_collection = get_chroma_db_collection()
    saved = 0

    # Oldest first, so the first clip of a story becomes the one shown and
    # later clips are checked against it.
    items = sorted(HiruVideoSpider().load_latest_news_items(), key=lambda i: i.timestamp)
    for item in items:
        try:
            saved += save_video_item(item, chroma_collection)
        except Exception as e:
            print(f'Video ingest: summarizer failed for {item.news_id}: {e}')

    return saved
