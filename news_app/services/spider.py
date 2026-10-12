import datetime
import time
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
import requests
from django.utils.timezone import make_aware

from news_app.dto.news import NewsItem
from news_app.services.spider_common import get_last_known_date
from sinhala_news_platform_backend.settings import DERANA_NEWS_ID_PREFIX

SRI_LANKA_TZ = ZoneInfo('Asia/Colombo')


class Spider:

    def crawl_todays(self) -> list[NewsItem]:
        news_link_list = self.__load_news_list_of_page()

        news_list: list[NewsItem] = []

        for news_link in news_link_list:
            page_html_response = self.__load_page(news_link)
            page_details = self.__parse_news_page(page_html_response)
            page_details.link_to_source = news_link
            page_details.news_id = f"ader_{news_link.split('/')[-1]}"
            news_list.append(page_details)
        
        return news_list

    def __load_news_list_of_page(self, page_no):
        url = f"https://sinhala.adaderana.lk/sinhala-hot-news.php?pageno={page_no}"
        response = requests.get(url, headers={
            'User-Agent': 'PostmanRuntime/7.39.0',
            'Accept': '*/*',
            'Accept-Encoding': 'gzip, deflate, br',
            'Connection': 'keep-alive',
            'Accept': '*/*',
        })

        # div.news-story:nth-child(26) > div:nth-child(1) > h2:nth-child(1) > a:nth-child(1)
        soup = BeautifulSoup(response.content, 'html.parser')
        story_texts = soup.select('div.news-story > div.story-text')
        links: list[tuple] = []

        for story in story_texts:
            anchor = story.select('h2 > a')
            date_string = story.select('div.comments > span')[0].text[2:]
            date_obj = datetime.datetime.strptime(date_string, '%B %d, %Y %I:%M %p').astimezone()
            links.append((f'https://sinhala.adaderana.lk/{anchor[0]["href"]}', date_obj))
        
        return links

    def __load_page(self, url):
        headers = {
            'accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7',
            'accept-language': 'en-US,en;q=0.9',
            'cache-control': 'max-age=0',
            # 'cookie': '_gid=GA1.2.1653110678.1717174201; _fbp=fb.1.1717174203676.1725022162; PHPSESSID=14c8qmvalfes6911a5sj8oajv0; AWSALB=c7ZODjObrxvFaKgLeD2wBsr4K2uClNVyEqwGvdmZdj8kQJ7zSpT4whvz/w+PgJY5BTOuAhj1SLrzGCYl5+HcZPK27+toKcd0h6m6+5JrKdg47nuDg7bc2V9ABD8X; __gads=ID=2e58620b51e9efef:T=1717174204:RT=1717178666:S=ALNI_MYGlu4wBvTF3WHWnZY7qwxxyovT9Q; __gpi=UID=00000e38d29b357d:T=1717174204:RT=1717178666:S=ALNI_MYRcq40O-xAnClttF6eS1DxhZBubw; __eoi=ID=b0fd7d55940f9669:T=1717174204:RT=1717178666:S=AA-AfjYGfJuwN6W0Ap4ODBmTTjOR; _ga_NTDE7CCHZ8=GS1.1.1717178666.2.0.1717178666.60.0.0; _ga=GA1.1.1034007929.1717174201; _ga_D88CRC88HS=GS1.1.1717178666.2.0.1717178666.60.0.0; _ga_W9DVK73Q0S=GS1.1.1717178666.2.0.1717178666.60.0.0; cto_bundle=X56B1V9nYlhTcmRBUDhsR2ZzWlg5RlhIMmJuJTJCczk2aTZTclN1Q0tqa1hNcTY1cDQ2VEg1bDlXZUU0RWtUcFdud2VmZHg4JTJCbU95cjBmSmxJMHFFbjIyazJjY3BLQ2dNZFcyajZvVkduVSUyRmpoNEVBJTJGQWc1eTd2UlBmQzhwbzJJODlBamRDMndQT04wZUQxbThEZjU1MkJVYzNUZyUzRCUzRA',
            'priority': 'u=0, i',
            'sec-ch-ua': '"Microsoft Edge";v="125", "Chromium";v="125", "Not.A/Brand";v="24"',
            'sec-ch-ua-mobile': '?0',
            'sec-ch-ua-platform': '"Windows"',
            'sec-fetch-dest': 'document',
            'sec-fetch-mode': 'navigate',
            'sec-fetch-site': 'none',
            'sec-fetch-user': '?1',
            'upgrade-insecure-requests': '1',
            'user-agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36 Edg/125.0.0.0',
        }

        response = requests.get(url, headers=headers)

        return response

    def __parse_news_page(self, response: requests.models.Response) -> NewsItem:
        soup = BeautifulSoup(response.content, 'html.parser')

        heading_element = soup.select_one('h1.news-heading')
        content_element = soup.select_one('div.news-content')
        content_timestamp = soup.select_one('p.news-datestamp')

        lines = content_element.text.strip().split('\r\n')
        stripped_content = ' '.join([line for line in lines if line])

        news_item = NewsItem()
        news_item.heading = heading_element.text
        news_item.content = stripped_content
        naive_timestamp = datetime.datetime.strptime(content_timestamp.text.strip(), "%B %d, %Y  		%I:%M %p")
        news_item.timestamp = make_aware(naive_timestamp, timezone=SRI_LANKA_TZ)
        news_item.news_id = f'{DERANA_NEWS_ID_PREFIX}_{response.url.split("/")[-1]}'
        news_item.link_to_source = response.url

        return news_item
    
    # Safety cap so a very stale cursor (e.g. after the scraper being down
    # for a long time) can't turn a catch-up run into an unbounded crawl of
    # the site's entire history -- past this many pages we give up and pick
    # up the rest on the next scheduled run.
    MAX_PAGES_PER_RUN = 200

    def load_latest_news_items(self) -> list[NewsItem]:
        # Scoped to this source's own prefix -- with multiple news sources
        # now sharing the News table, the most recent item across ALL
        # sources is not a valid cursor for this one.
        last_news_datetime_in_db = get_last_known_date(DERANA_NEWS_ID_PREFIX)

        loaded_news_items: list[NewsItem] = []

        page_no = 1
        while page_no <= self.MAX_PAGES_PER_RUN:
            print(f"Reading the page: {page_no}")

            news_list = self.__load_news_list_of_page(page_no)
            if not news_list:
                break

            reached_cutoff = False

            for news_link, current_news_datetime in news_list:
                if current_news_datetime <= last_news_datetime_in_db:
                    reached_cutoff = True
                    break

                html_content = self.__load_page(news_link)
                parsed_content = self.__parse_news_page(html_content)
                time.sleep(1)

                loaded_news_items.append(parsed_content)

            if reached_cutoff:
                break

            page_no += 1

        return loaded_news_items
