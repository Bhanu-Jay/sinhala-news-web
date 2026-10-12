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
        from transformers import pipeline
        _asr_pipeline = pipeline(
            'automatic-speech-recognition',
            model=SINHALA_ASR_MODEL_ID,
            chunk_length_s=30,
            stride_length_s=5,
        )
    return _asr_pipeline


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


def transcribe_with_duration(audio_path: str) -> tuple[str, float]:
    """Returns (Sinhala transcript, audio duration in seconds) for the given audio/video file."""
    from transformers.pipelines.audio_utils import ffmpeg_read
    with open(audio_path, 'rb') as f:
        audio = ffmpeg_read(f.read(), _SAMPLING_RATE)
    duration = len(audio) / _SAMPLING_RATE

    asr = _get_asr_pipeline()
    result = asr({'raw': audio, 'sampling_rate': _SAMPLING_RATE}, return_timestamps=True)
    return _trim_repetition_loops(result['text'].strip()), duration


def transcribe_audio(audio_path: str) -> str:
    """Returns the Sinhala transcript for the given audio/video file."""
    return transcribe_with_duration(audio_path)[0]


def has_enough_speech(transcript: str, duration_s: float) -> bool:
    """False for clips that are mostly music/B-roll, where Whisper emits only noise."""
    if not duration_s:
        return True
    return len(transcript) / duration_s >= MIN_TRANSCRIPT_CHARS_PER_SECOND
