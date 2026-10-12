import datetime
from zoneinfo import ZoneInfo

from django.utils import timezone

from news_app.models import News

SRI_LANKA_TZ = ZoneInfo('Asia/Colombo')
RECENT_NEWS_HOURS = 36


def get_sri_lanka_today() -> datetime.date:
    return timezone.now().astimezone(SRI_LANKA_TZ).date()


def get_today_start_end() -> tuple[datetime.datetime, datetime.datetime]:
    today = get_sri_lanka_today()
    start = timezone.make_aware(
        datetime.datetime.combine(today, datetime.time.min),
        SRI_LANKA_TZ,
    )
    end = timezone.make_aware(
        datetime.datetime.combine(today, datetime.time.max),
        SRI_LANKA_TZ,
    )
    return start, end


def _visible_news():
    # Hides video clips flagged as non-stories or repeats of another clip.
    return News.objects.filter(is_story=True, duplicate_of__isnull=True)


def get_home_news_items():
    """Return news for the home page.

    Uses today's calendar date in Asia/Colombo. Falls back to the last
    RECENT_NEWS_HOURS when the day boundary or stale timestamps would
    otherwise leave the page empty.
    """
    start, end = get_today_start_end()
    items = _visible_news().filter(date__gte=start, date__lte=end).order_by('-date')
    if items.exists():
        return items

    cutoff = timezone.now() - datetime.timedelta(hours=RECENT_NEWS_HOURS)
    return _visible_news().filter(date__gte=cutoff).order_by('-date')
