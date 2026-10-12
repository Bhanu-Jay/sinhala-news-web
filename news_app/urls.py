from django.urls import path
from . import views

urlpatterns = [
    path('', views.home, name='home'),
    path('classify', views.classify_article, name='classify_article'),
    path('video', views.video_test, name='video_test'),
    path('video/transcribe', views.video_transcribe, name='video_transcribe'),
    path('video/summarize', views.video_summarize, name='video_summarize'),
]
