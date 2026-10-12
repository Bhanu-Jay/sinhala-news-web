import os
import sys

from django.apps import AppConfig


class NewsAppConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'news_app'

    def ready(self) -> None:
        # AppConfig.ready() runs for every management command (migrate,
        # makemigrations, shell, one-off scripts via django.setup()), not
        # just the live server -- only start the background scraper job
        # when actually serving.
        if 'runserver' not in sys.argv:
            return
        # Lets the dev server run without the scraper competing for CPU,
        # e.g. while testing transcription on the /video page.
        if os.environ.get('DISABLE_NEWS_SCHEDULER') == '1':
            print('News scheduler disabled (DISABLE_NEWS_SCHEDULER=1)')
            return

        from news_app.scheduler import scheduler
        print('Starting schedulers ---')
        scheduler.start()
