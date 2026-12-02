import os
import re
import shutil

import imageio_ffmpeg

from sinhala_news_platform_backend.settings import (
    MIN_TRANSCRIPT_CHARS_PER_SECOND,
    SINHALA_ASR_MODEL_ID,
)

# transformers' ffmpeg_read() shells out to a literal "ffmpeg"/"ffmpeg.exe" on
# PATH; there's no system ffmpeg install here, so point PATH at the static
# binary imageio-ffmpeg already ships and ensures it's named correctly.
def _ensure_ffmpeg_on_path():
    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    ffmpeg_dir = os.path.dirname(ffmpeg_exe)
    if ffmpeg_dir not in os.environ.get('PATH', ''):
        os.environ['PATH'] = ffmpeg_dir + os.pathsep + os.environ.get('PATH', '')
    ffmpeg_link = os.path.join(ffmpeg_dir, 'ffmpeg.exe' if os.name == 'nt' else 'ffmpeg')
    if not os.path.exists(ffmpeg_link):
        shutil.copy(ffmpeg_exe, ffmpeg_link)


_ensure_ffmpeg_on_path()

# Loaded lazily (and only once) since constructing the pipeline pulls the
# model into memory -- callers that never transcribe shouldn't pay for it.
_asr_pipeline = None


def _get_asr_pipeline():
    global _asr_pipeline
    if _asr_pipeline is None:
        import torch
        from transformers import pipeline
        # torch defaults to half the cores; decoding is the bottleneck here.
        torch.set_num_threads(os.cpu_count() or 4)
        _asr_pipeline = pipeline(
            'automatic-speech-recognition',
            model=SINHALA_ASR_MODEL_ID,
            framework='pt',
            chunk_length_s=30,
            stride_length_s=5,
        )
    return _asr_pipeline


def preload():
    """Loads the model now so the first visitor doesn't wait for it."""
    _get_asr_pipeline()


# Whisper decodes Sinhala at ~1.8 tokens per character and, on music, ads or
# noisy passages, often falls into a loop ("ත්ත්ත්...", "! ! ! ...") that runs
# until the window's 448-token limit. Measured on real Hiru clips, those loops
# took most of the transcription time, and the looped text is thrown away by
# _trim_repetition_loops anyway. Stopping the window as soon as a loop shows
# up leaves everything before it unchanged (greedy decoding) and skips the rest.
_LOOP_MAX_PERIOD = 12   # tokens in the repeating unit
_LOOP_MIN_TOKENS = 16   # repeated run must cover at least this many tokens
_LOOP_MIN_REPEATS = 4


def _ends_in_loop(ids: list[int]) -> bool:
    for period in range(1, _LOOP_MAX_PERIOD + 1):
        repeats = max(_LOOP_MIN_REPEATS, -(-_LOOP_MIN_TOKENS // period))
        span = period * repeats
        if len(ids) < span:
            continue
        tail = ids[-span:]
        unit = tail[-period:]
        if all(tail[i] == unit[i % period] for i in range(span)):
            return True
    return False


class TranscriptionCancelled(Exception):
    """The caller set the cancel event; raised from inside decoding."""


def _loop_stopping_criteria(cancel_event=None):
    import torch
    from transformers import StoppingCriteria, StoppingCriteriaList

    class StopOnLoop(StoppingCriteria):
        def __call__(self, input_ids, scores, **kwargs):
            # Checked once per generated token, so a cancel takes effect
            # within a fraction of a second instead of after the whole clip.
            if cancel_event is not None and cancel_event.is_set():
                raise TranscriptionCancelled()
            return torch.tensor([_ends_in_loop(row[-(_LOOP_MAX_PERIOD * _LOOP_MIN_TOKENS):].tolist())
                                 for row in input_ids], dtype=torch.bool, device=input_ids.device)

    return StoppingCriteriaList([StopOnLoop()])



# Whisper occasionally gets stuck looping a short phrase near the end of a
# long, dense segment (seen on real news audio, mainly court/legal-proceeding
# passages) instead of stopping. Fixing it via generation params
# (repetition_penalty / no_repeat_ngram_size) was tried and made overall
# transcription quality worse, so this collapses each loop to a single copy
# instead. Loops also appear mid-transcript on long clips, so truncating at
# the first one threw away the (often fine) text after it.
_REPEATED_RUN_RE = re.compile(r'(.{1,6}?)\1{4,}')


def _trim_repetition_loops(text: str) -> str:
    return _REPEATED_RUN_RE.sub(r'\1', text).strip()


_SAMPLING_RATE = 16000


def transcribe_with_duration(audio_path: str, cancel_event=None) -> tuple[str, float]:
    """Returns (Sinhala transcript, audio duration in seconds) for the given audio/video file.

    cancel_event: optional threading.Event; once set, raises TranscriptionCancelled.
    """
    from transformers.pipelines.audio_utils import ffmpeg_read
    with open(audio_path, 'rb') as f:
        audio = ffmpeg_read(f.read(), _SAMPLING_RATE)
    duration = len(audio) / _SAMPLING_RATE
    if cancel_event is not None and cancel_event.is_set():
        raise TranscriptionCancelled()

    asr = _get_asr_pipeline()
    result = asr({'raw': audio, 'sampling_rate': _SAMPLING_RATE}, return_timestamps=True,
                 generate_kwargs={'stopping_criteria': _loop_stopping_criteria(cancel_event)})
    return _trim_repetition_loops(result['text'].strip()), duration


def transcribe_audio(audio_path: str) -> str:
    """Returns the Sinhala transcript for the given audio/video file."""
    return transcribe_with_duration(audio_path)[0]


def has_enough_speech(transcript: str, duration_s: float) -> bool:
    """False for clips that are mostly music/B-roll, where Whisper emits only noise."""
    if not duration_s:
        return True
    return len(transcript) / duration_s >= MIN_TRANSCRIPT_CHARS_PER_SECOND
