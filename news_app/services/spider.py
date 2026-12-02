import datetime
import re
import time

from bs4 import BeautifulSoup
import requests
from django.utils import timezone

from news_app.dto.news import NewsItem
from news_app.services.spider_common import get_last_known_date
from sinhala_news_platform_backend.settings import DERANA_NEWS_ID_PREFIX

BASE_URL = 'https://sinhala.adaderana.lk'
LISTING_URL = f'{BASE_URL}/categories/hot-news'
ARTICLE_PATH_RE = re.compile(r'^(?:https://sinhala\.adaderana\.lk)?/news/(\d+)')

HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
    'Accept-Language': 'en-US,en;q=0.9',
}


class Spider:
    """Scrapes sinhala.adaderana.lk.

    The site was redesigned in late 2026: the old sinhala-hot-news.php
    listing is now blocked (CloudFront 403). Hot news lives at
    /categories/hot-news (paged as /page/N), each entry links to
    /news/<id> and carries a <time datetime="..."> ISO timestamp.
    """

    # Safety cap so a very stale cursor can't turn a catch-up run into an
    # unbounded crawl of the site's history -- the rest is picked up (or
    # skipped, see MAX_CATCH_UP) on later runs.
    MAX_PAGES_PER_RUN = 20

    # Never go further back than this, even if the last saved item is older.
    # Older news isn't shown on the home page anyway, and fetching months of
    # articles one per second would block the scheduler for hours.
    MAX_CATCH_UP = datetime.timedelta(days=3)

    def _listing_url(self, page_no: int) -> str:
        return LISTING_URL if page_no == 1 else f'{LISTING_URL}/page/{page_no}'

    def _load_news_list_of_page(self, page_no: int) -> list[tuple[str, datetime.datetime]]:
        """Returns (article_url, published_at) pairs, newest first."""
        response = requests.get(self._listing_url(page_no), headers=HEADERS, timeout=30)
        response.raise_for_status()
        soup = BeautifulSoup(response.content, 'html.parser')

        links: list[tuple[str, datetime.datetime]] = []
        seen_ids = set()
        for anchor in soup.find_all('a', href=True):
            match = ARTICLE_PATH_RE.match(anchor['href'])
            if not match or match.group(1) in seen_ids:
                continue
            time_element = anchor.parent.find('time', datetime=True)
            if time_element is None:
                continue
            seen_ids.add(match.group(1))
            published_at = datetime.datetime.fromisoformat(time_element['datetime'])
            links.append((f'{BASE_URL}/news/{match.group(1)}', published_at))

        return links

    def _parse_news_page(self, url: str, published_at: datetime.datetime) -> NewsItem:
        response = requests.get(url, headers=HEADERS, timeout=30)
        response.raise_for_status()
        soup = BeautifulSoup(response.content, 'html.parser')

        # The article page has no <h1>; og:title holds the headline.
        title_meta = soup.find('meta', property='og:title')
        content_element = soup.select_one('div.ck-content')
        if title_meta is None or content_element is None:
            raise ValueError('page layout not recognised (no og:title or div.ck-content)')

        paragraphs = [p.get_text(' ', strip=True) for p in content_element.find_all('p')]
        content = ' '.join(p for p in paragraphs if p) or content_element.get_text(' ', strip=True)

        news_item = NewsItem()
        news_item.heading = title_meta['content'].strip()
        news_item.content = content
        news_item.timestamp = published_at
        news_item.news_id = f'{DERANA_NEWS_ID_PREFIX}_{ARTICLE_PATH_RE.match(url).group(1)}'
        news_item.link_to_source = url

        return news_item

    def load_latest_news_items(self) -> list[NewsItem]:
        # Scoped to this source's own prefix -- with multiple news sources
        # sharing the News table, the most recent item across ALL sources
        # is not a valid cursor for this one.
        cutoff = max(get_last_known_date(DERANA_NEWS_ID_PREFIX),
                     timezone.now() - self.MAX_CATCH_UP)

        loaded_news_items: list[NewsItem] = []

        for page_no in range(1, self.MAX_PAGES_PER_RUN + 1):
            print(f"Ada Derana: reading listing page {page_no}")

            news_list = self._load_news_list_of_page(page_no)
            if not news_list:
                break

            # Skip (rather than stop at) old items, in case the listing ever
            # pins an older story above newer ones; stop paging after this one.
            reached_cutoff = False
            for news_link, published_at in news_list:
                if published_at <= cutoff:
                    reached_cutoff = True
                    continue

                try:
                    loaded_news_items.append(self._parse_news_page(news_link, published_at))
                except Exception as e:
                    print(f"Ada Derana: failed to parse {news_link}: {e}")
                time.sleep(1)

            if reached_cutoff:
                break

        return loaded_news_items
