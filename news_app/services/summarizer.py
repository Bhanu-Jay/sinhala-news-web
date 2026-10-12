import json
from typing import NamedTuple

import anthropic

from news_app.constants.class_label_mapper import ID_TO_LABEL

SUMMARIZER_MODEL = 'claude-opus-5-5'

CATEGORIES = list(ID_TO_LABEL.values())

SYSTEM_PROMPT = """You are a neutral news editor. You will be given a Sinhala news video's title and its transcript (produced by automatic speech recognition, so it may contain minor transcription noise or garbled words).

Write a short, factual summary of the story in Sinhala:
- 2-4 sentences.
- Preserve names, numbers, dates, and institutions exactly as given in the transcript -- never invent or guess a fact that isn't there.
- State allegations, claims, and disputed matters as allegations/claims, not as settled fact. Remove loaded or one-sided language.
- If a short stretch of the transcript is clearly ASR noise (garbled, repeated, or nonsensical), skip over it rather than guessing what it meant.
- Write the summary in Sinhala only -- no preamble, labels, or English.

Also assign the story exactly one category, based on what the story is about (use the title too, especially when the transcript is poor):
- governmental_activities: government, parliament, ministers, political parties, policy, budgets, elections
- business: economy, companies, markets, prices, trade, fuel/energy supply as an economic matter
- technology: science, IT, digital services, telecom
- sport: sports and athletes
- entertainment: film, music, TV, celebrities, arts
- international: events outside Sri Lanka
- public_safety_incidents: accidents, fires, disasters, drownings
- local: community/regional news, obituaries, human-interest stories that fit nowhere else
- health: health, disease, hospitals, medicine
- religion: religious events, clergy, temples, churches
- weather: weather, rain, floods forecasts, climate
- education: schools, universities, exams, teachers, students
- security: police, crime, courts, arrests, investigations, military
- transport: roads, railways, buses, aviation, traffic

Rate how usable the transcript itself was:
- good: the whole story can be followed, even if some words are misspelled or a few are garbled (normal for ASR).
- partial: whole passages are unreadable, so parts of the story are probably missing from the summary.
- poor: mostly garbled or nearly empty; the summary relies mainly on the title.

Say whether the video is a single news story (is_news_story). Set it to false for bulletin headline teasers or roundups that list several unrelated stories (titles like "STANDBY", "headlines"), programme promos, and adverts. Still write a summary for these.

You may also be given a list of stories already published from other clips, each with an id. If this video reports the same news event as one of them (the same incident, court hearing, announcement or statement, even from another angle or with extra detail), set same_story_as to that id. A later development on a different day (e.g. the next hearing in the same case) is a new story. If none match, or no list is given, set same_story_as to "none"."""

TRANSCRIPT_QUALITIES = ['good', 'partial', 'poor']

NO_MATCH = 'none'


class VideoSummary(NamedTuple):
    summary: str
    category: str
    transcript_quality: str
    is_news_story: bool
    same_story_as: str | None  # news_id of an already-saved story, or None


def _output_schema(candidate_ids: list[str]) -> dict:
    # Restricting same_story_as to the given ids stops the model inventing one.
    return {
        'type': 'object',
        'properties': {
            'summary': {'type': 'string'},
            'category': {'type': 'string', 'enum': CATEGORIES},
            'transcript_quality': {'type': 'string', 'enum': TRANSCRIPT_QUALITIES},
            'is_news_story': {'type': 'boolean'},
            'same_story_as': {'type': 'string', 'enum': candidate_ids + [NO_MATCH]},
        },
        'required': ['summary', 'category', 'transcript_quality', 'is_news_story', 'same_story_as'],
        'additionalProperties': False,
    }


def _format_recent_stories(recent_stories: list[tuple[str, str, str]]) -> str:
    lines = [f'[{news_id}] {heading}\n{summary}' for news_id, heading, summary in recent_stories]
    return 'Stories already published:\n\n' + '\n\n'.join(lines)


_client = None


def _get_client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        # Resolves credentials from ANTHROPIC_API_KEY (or another configured source).
        _client = anthropic.Anthropic()
    return _client


def summarize_and_categorize(
    heading: str,
    transcript: str,
    recent_stories: list[tuple[str, str, str]] | None = None,
) -> VideoSummary:
    """Summarises and categorises a transcribed news video.

    recent_stories: (news_id, heading, summary) of already-saved stories to
    check this video against for duplicates.
    """
    recent_stories = recent_stories or []
    content = f'Title: {heading}\n\nTranscript:\n{transcript}'
    if recent_stories:
        content = f'{_format_recent_stories(recent_stories)}\n\n---\n\n{content}'

    client = _get_client()
    try:
        # Thinking is always on for this model and counts toward max_tokens,
        # so leave headroom beyond the short summary itself.
        response = client.beta.messages.create(
            model=SUMMARIZER_MODEL,
            max_tokens=16000,
            output_config={
                'effort': 'medium',
                'format': {'type': 'json_schema', 'schema': _output_schema([r[0] for r in recent_stories])},
            },
            betas=['server-side-fallback-2026-07-01'],
            fallbacks='default',
            system=SYSTEM_PROMPT,
            messages=[{
                'role': 'user',
                'content': content,
            }],
        )
    except (anthropic.AuthenticationError, TypeError) as e:
        # TypeError: the SDK found no credentials at all; AuthenticationError: the key was rejected.
        raise RuntimeError(
            'Anthropic credentials missing or invalid. Create a key at console.anthropic.com '
            'and set ANTHROPIC_API_KEY before running the summarizer.'
        ) from e

    if response.stop_reason == 'refusal':
        raise RuntimeError(f'Summarizer declined the request: {response.stop_details}')
    if response.stop_reason == 'max_tokens':
        raise RuntimeError('Summarizer response was cut off before the JSON was complete.')

    text = next(block.text for block in response.content if block.type == 'text')
    result = json.loads(text)
    same_story_as = result['same_story_as']
    return VideoSummary(
        summary=result['summary'].strip(),
        category=result['category'],
        transcript_quality=result['transcript_quality'],
        is_news_story=result['is_news_story'],
        same_story_as=None if same_story_as == NO_MATCH else same_story_as,
    )
