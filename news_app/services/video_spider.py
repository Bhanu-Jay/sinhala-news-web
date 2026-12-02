import datetime
import tempfile
import os

from django.utils.timezone import make_aware
from zoneinfo import ZoneInfo

from news_app.dto.news import NewsItem
from news_app.models import News
from news_app.services.transcriber import has_enough_speech, transcribe_audio
from sinhala_news_platform_backend.settings import (
    HIRU_NEWS_VIDEO_ID_PREFIX,
    HIRU_NEWS_VIDEO_CHANNEL_URL,
    VIDEO_INGEST_RECENT_COUNT,
)

SRI_LANKA_TZ = ZoneInfo('Asia/Colombo')


class VideoTooLongError(Exception):
    pass


class DownloadCancelled(Exception):
    pass


def download_audio(url: str, dest_dir: str, max_duration_s: int | None = None,
                   cancel_event=None) -> tuple[str, dict]:
    """Downloads the audio track of a single video (any site yt-dlp supports)
    into dest_dir. Returns (file path, yt-dlp info dict).

    cancel_event: optional threading.Event; once set, the download stops
    (raises DownloadCancelled, possibly wrapped by yt-dlp)."""
    import yt_dlp

    def check_cancel(_progress):
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelled()

    opts = {
        'format': 'bestaudio/best',
        'outtmpl': os.path.join(dest_dir, '%(id)s.%(ext)s'),
        'noplaylist': True,
        'quiet': True,
        'noprogress': True,
        'no_warnings': True,
        'progress_hooks': [check_cancel],
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
        if info.get('_type') == 'playlist':
            raise ValueError('That link is a playlist or channel, not a single video.')
        if info.get('is_live'):
            raise ValueError('Live streams are not supported.')
        duration = info.get('duration')
        if max_duration_s and duration and duration > max_duration_s:
            raise VideoTooLongError(
                f'The video is {duration / 60:.1f} min long; the limit is {max_duration_s / 60:g} min.')
        check_cancel(None)
        info = ydl.process_ie_result(info, download=True)
        return ydl.prepare_filename(info), info


class HiruVideoSpider:
    """Pulls the channel's most recent videos, transcribes any not already
    saved, and returns them as NewsItems (content = transcript) ready for
    the existing classifier/embedding pipeline."""

    def _list_recent_videos(self) -> list[dict]:
        import yt_dlp
        opts = {
            'extract_flat': True,
            'playlist_items': f'1-{VIDEO_INGEST_RECENT_COUNT}',
            'quiet': True,
            'no_warnings': True,
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(HIRU_NEWS_VIDEO_CHANNEL_URL, download=False)
        return info.get('entries') or []

    def load_latest_news_items(self) -> list[NewsItem]:
        news_items: list[NewsItem] = []

        for entry in self._list_recent_videos():
            video_id = entry.get('id')
            if not video_id:
                continue

            news_id = f'{HIRU_NEWS_VIDEO_ID_PREFIX}_{video_id}'
            if News.objects.filter(news_id=news_id).exists():
                continue

            with tempfile.TemporaryDirectory() as tmp_dir:
                try:
                    audio_path, info = download_audio(f'https://www.youtube.com/watch?v={video_id}', tmp_dir)
                    transcript = transcribe_audio(audio_path)
                except Exception as e:
                    print(f'HiruVideoSpider: failed to process video {video_id}: {e}')
                    continue

            duration = info.get('duration') or 0
            if not has_enough_speech(transcript, duration):
                print(f'HiruVideoSpider: skipping {video_id}, too little speech '
                      f'({len(transcript)} chars in {duration}s)')
                continue

            upload_ts = info.get('timestamp')  # epoch seconds, when YouTube exposes it
            upload_date = info.get('upload_date')  # 'YYYYMMDD' or None
            if upload_ts:
                timestamp = datetime.datetime.fromtimestamp(upload_ts, tz=SRI_LANKA_TZ)
            elif upload_date:
                naive = datetime.datetime.strptime(upload_date, '%Y%m%d')
                timestamp = make_aware(naive, timezone=SRI_LANKA_TZ)
            else:
                timestamp = datetime.datetime.now(tz=SRI_LANKA_TZ)

            news_item = NewsItem()
            news_item.news_id = news_id
            news_item.heading = info.get('title') or video_id
            news_item.content = transcript
            news_item.timestamp = timestamp
            news_item.link_to_source = f'https://www.youtube.com/watch?v={video_id}'
            news_items.append(news_item)

        return news_items
