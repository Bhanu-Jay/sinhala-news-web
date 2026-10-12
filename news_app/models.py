from django.db import models

# Create your models here.
class News(models.Model):
    news_id = models.CharField(max_length=50, unique=True)
    date = models.DateTimeField()
    heading = models.TextField()
    category = models.CharField(max_length=50)
    link_to_source = models.TextField()
    abstract = models.TextField()
    transcript = models.TextField(blank=True, default='')
    # Video items only: Claude's rating of the ASR transcript (good/partial/poor).
    transcript_quality = models.CharField(max_length=10, blank=True, default='')
    # False for clips that aren't a single news report (e.g. bulletin teasers).
    is_story = models.BooleanField(default=True)
    # Set when this item reports a story already saved from another clip.
    duplicate_of = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='duplicates')
