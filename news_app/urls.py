from django.urls import path
from django.views.generic import RedirectView

from . import views

urlpatterns = [
    # Public landing page: search results lead straight to the upload tool.
    path('', views.summarizer_page, name='summarizer'),
    # The personalised article feed needs a login (recommendations are per user).
    path('news', views.home, name='home'),
    path('classify', views.classify_article, name='classify_article'),
    # Old address of the summarizer page.
    path('video', RedirectView.as_view(pattern_name='summarizer', permanent=True)),
    path('video/transcribe', views.video_transcribe, name='video_transcribe'),
    path('video/summarize', views.video_summarize, name='video_summarize'),
    path('video/cancel', views.video_cancel, name='video_cancel'),
    path('privacy', views.privacy_page, name='privacy'),
    path('healthz', views.healthz, name='healthz'),
    path('robots.txt', views.robots_txt, name='robots_txt'),
    path('sitemap.xml', views.sitemap_xml, name='sitemap_xml'),
]
