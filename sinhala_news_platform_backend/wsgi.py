"""
WSGI config for sinhala_news_platform_backend project.

It exposes the WSGI callable as a module-level variable named ``application``.

For more information on this file, see
https://docs.djangoproject.com/en/5.0/howto/deployment/wsgi/
"""

import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'sinhala_news_platform_backend.settings')

application = get_wsgi_application()

# Load the speech model in the background as soon as the server starts, so
# the first visitor's video doesn't also wait for the model to load.
if os.environ.get('PRELOAD_ASR_MODEL', '1') == '1':
    import threading
    from news_app.services.transcriber import preload
    threading.Thread(target=preload, name='asr-preload', daemon=True).start()
