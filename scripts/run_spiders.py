import os
import sys
import django

# Ensure project root is on sys.path so Django settings can be imported
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'sinhala_news_platform_backend.settings')
django.setup()

from news_app.services.spider import Spider
from news_app.services.hiru_spider import HiruSpider
from news_app.services.newsfirst_spider import NewsFirstSpider
import requests

def run():
    spiders = [Spider(), HiruSpider(), NewsFirstSpider()]
    for s in spiders:
        name = type(s).__name__
        try:
            items = s.load_latest_news_items()
            print(f"{name}: parsed {len(items)} items")
            for i, it in enumerate(items[:3]):
                print(f"  {i+1}. id={getattr(it,'news_id',None)} heading={getattr(it,'heading',None)[:80]}")
        except Exception as e:
            print(f"{name}: ERROR: {e}")

    # Additional diagnostics: fetch listing pages and look for expected selectors
    try:
        r = requests.get('https://sinhala.adaderana.lk/sinhala-hot-news.php?pageno=1')
        text = r.text
        os.makedirs(os.path.join(PROJECT_ROOT, 'temp', 'debug_html'), exist_ok=True)
        with open(os.path.join(PROJECT_ROOT, 'temp', 'debug_html', 'adaderana_list.html'), 'w', encoding='utf-8') as f:
            f.write(text)
        print('Adaderana listing length:', len(text), 'saved to temp/debug_html/adaderana_list.html')
    except Exception as e:
        print('Adaderana fetch error:', e)

    try:
        r = requests.get('https://hirunews.lk/')
        text = r.text
        with open(os.path.join(PROJECT_ROOT, 'temp', 'debug_html', 'hiru_list.html'), 'w', encoding='utf-8') as f:
            f.write(text)
        print('Hiru listing length:', len(text), 'saved to temp/debug_html/hiru_list.html')
    except Exception as e:
        print('Hiru fetch error:', e)

    try:
        r = requests.get('https://sinhala.newsfirst.lk/latest-news')
        text = r.text
        with open(os.path.join(PROJECT_ROOT, 'temp', 'debug_html', 'newsfirst_list.html'), 'w', encoding='utf-8') as f:
            f.write(text)
        print('NewsFirst listing length:', len(text), "saved to temp/debug_html/newsfirst_list.html")
    except Exception as e:
        print('NewsFirst fetch error:', e)

if __name__ == '__main__':
    run()
