"""Build a bounded Runpod request from the studio's assigned Russian voice."""

import base64
import re

from .media import ffmpeg, inspect
from .studio import ref
from .voice_catalog import ESPEECH_REFERENCE_MAX_SECONDS, ESPEECH_TEXT_LIMIT


def plain_text(text):
    return re.sub(r'\+(?=[аеёиоуыэюя])', '', text.replace('\u0301', ''), flags=re.IGNORECASE)


def has_reference(profile, language):
    sample = profile.get('sample') or {}
    return bool(language == profile.get('language') == 'ru' and sample.get('url', '').startswith('srv:')
                and sample.get('text', '').strip())


def duration_fits(seconds):
    return 1 <= seconds <= ESPEECH_REFERENCE_MAX_SECONDS


def reference_fits(media, owner, sample):
    material = ref(sample['url'])
    info = media.record(owner, material['assetId']).get('metadata', {})
    if 'durationMs' not in info:
        info = inspect(media.path(owner, material))
    return duration_fits(info.get('durationMs', 0) / 1000)


def input_body(media, owner, context, sample, text):
    state = context.state()
    if state.get('providerTaskId') or state.get('submissionAttempted'):
        return None
    if not 0 < len(text) <= ESPEECH_TEXT_LIMIT:
        raise ValueError(f'Для E-Speech разделите реплику на части до {ESPEECH_TEXT_LIMIT} символов.')
    if not reference_fits(media, owner, sample):
        raise ValueError(f'Для E-Speech выберите запись от 1 до {ESPEECH_REFERENCE_MAX_SECONDS} секунд.')
    recorded = media.path(owner, ref(sample['url']))
    wave = media.temporary('.wav')
    try:
        ffmpeg(['-i', recorded, '-map', '0:a:0', '-vn', '-ac', '1', '-ar', '24000', '-c:a', 'pcm_s16le', wave], check=context.check)
        encoded = base64.b64encode(wave.read_bytes()).decode('ascii')
    finally:
        wave.unlink(missing_ok=True)
    return dict(text=text, reference_text=sample['text'].strip(), reference_audio_base64=encoded)
