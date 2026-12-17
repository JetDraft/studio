"""Queue requests for Runpod speech endpoints."""
import base64
import re
from uuid import NAMESPACE_URL, UUID, uuid5

import httpx

from .inference import provider_for
from .model_catalog import provider_connection
from .runpod_video import REMOTE_ID
from .store import now
from .voice_catalog import (EMOTIONS, ESPEECH_REFERENCE_ROLE, RUNPOD_CHATTERBOX_MODEL, RUNPOD_ESPEECH_MODEL,
                            RUNPOD_MINIMAX_MODEL, RUNPOD_QWEN_MODEL, RUNPOD_SPEECH_MODELS,
                            SPEECH_LANGUAGES, VOICES)


MAX_INLINE_AUDIO_BYTES = 16 * 1024 * 1024


def qwen_speech_input(text, voice, language, emotion, character):
    if language not in SPEECH_LANGUAGES[RUNPOD_QWEN_MODEL]:
        raise ValueError(f'Qwen3 VoiceDesign не поддерживает язык «{language}».')
    preset_words = voice.partition('_')[2].replace('_', ' ')
    character_type = re.sub(r'(?<=[a-z])(?=[A-Z])', ' ', preset_words).strip()
    description = f'Play a {character_type.lower()} character with clear, natural diction.' if character_type else (
        'Speak in a natural character voice with clear diction.')
    if emotion and emotion != 'neutral':
        description += f' Deliver the line with a {emotion} tone.'
    seed = uuid5(NAMESPACE_URL, f'{language}/{character or voice}').int & 0x7fff_ffff
    return dict(text=text, language=VOICES[language][0], voice_description=description,
                output_format='mp3', quality_preset='expressive', seed=seed)


def recording_file(media, owner, reply, check):
    audio = reply['audio']
    if not {'inlineMp3', 'inlineWav'} & audio.keys():
        return media.download(owner, audio['url'], 'audio', check)
    inline_key, suffix = ('inlineWav', '.wav') if 'inlineWav' in audio else ('inlineMp3', '.mp3')
    encoded = audio[inline_key]
    if len(encoded) > 4 * ((MAX_INLINE_AUDIO_BYTES + 2) // 3):
        raise ValueError('Запись речи Runpod превышает 16 МБ.')
    try:
        data = base64.b64decode(encoded, validate=True)
    except ValueError as error:
        raise ValueError('Runpod вернул повреждённую запись речи.') from error
    if not data or len(data) > MAX_INLINE_AUDIO_BYTES:
        raise ValueError('Некорректный размер записи речи Runpod.')
    check()
    path = media.temporary(suffix)
    try:
        path.write_bytes(data)
    except OSError:
        path.unlink(missing_ok=True)
        raise
    return path


def speech_step(engine, row, context, step, model, text, voice, language, emotion, speed, *, character='', description=''):
    body = dict(prompt=text)
    if model == RUNPOD_MINIMAX_MODEL:
        body.update(voice_id=voice, language_boost=VOICES[language][0],
                    emotion=emotion if emotion in EMOTIONS else 'neutral', speed=speed)
    elif model == RUNPOD_QWEN_MODEL:
        body = qwen_speech_input(text, voice, language, emotion, character)
        if description:
            body.update(voice_description=description, seed=UUID(row['id']).int & 0x7fff_ffff)
    elif model == RUNPOD_CHATTERBOX_MODEL and language != 'en':
        raise ValueError('Chatterbox Turbo на Runpod поддерживает английский язык.')
    return audio_step(engine, row, context, step, model, body)


def audio_step(engine, row, context, step, model, body):
    state = context.state()
    profile = state.get('stepProfile')
    settings = engine.vault.read(row['owner'])
    connection = provider_for(settings, profile)
    if not connection or connection['adapter'] != 'runpod':
        raise ValueError('Подключите модель речи Runpod в настройках студии.')
    endpoint = profile['endpoint']
    headers = {'Authorization': 'Bearer ' + connection['key']}

    step_id = str(uuid5(UUID(row['id']), step))
    remote = state.get('providerTaskId')
    reply = None
    if remote:
        if state.get('stepRequestId') != step_id or state.get('provider') != 'runpod' or not REMOTE_ID.fullmatch(remote):
            raise ValueError('Сохранённый запрос Runpod относится к другой реплике.')
    else:
        context.patch(dict(provider='runpod', stepRequestId=step_id))
        try:
            reply = engine.paid(dict(row, id=step_id), context, 'POST', endpoint + '/run',
                                headers=headers, json={'input': body}, timeout=30)
        except RuntimeError as error:
            source = connection.get('credentialProviderId')
            if model not in (RUNPOD_QWEN_MODEL, RUNPOD_ESPEECH_MODEL) or getattr(error, 'provider_status', 0) != 403 or not source:
                raise
            # Try the other shared credential only after a confirmed rejection.
            speech_provider = RUNPOD_SPEECH_MODELS[RUNPOD_MINIMAX_MODEL]
            alternate_id = 'runpod' if source == speech_provider else speech_provider
            alternate = provider_connection(settings['_studio'], profile['providerId'], alternate_id)
            if not alternate or alternate.get('credentialProviderId') != alternate_id:
                raise
            context.check()
            profile = dict(profile, credentialProviderId=alternate_id)
            role = ('voice-sample' if state['kind'] == 'voice-sample' else
                    ESPEECH_REFERENCE_ROLE if model == RUNPOD_ESPEECH_MODEL else 'speech')
            profiles = {**(state.get('inferenceProfiles') or {}), role: profile}
            context.patch(dict(stepProfile=profile, inferenceProfiles=profiles, submissionAttempted=False))
            headers = {'Authorization': 'Bearer ' + alternate['key']}
            reply = engine.paid(dict(row, id=step_id), context, 'POST', endpoint + '/run',
                                headers=headers, json={'input': body}, timeout=30)
        remote = reply.get('id') if isinstance(reply, dict) else None
        if not isinstance(remote, str) or not REMOTE_ID.fullmatch(remote):
            raise ValueError('Runpod не подтвердил ID озвучки. Исходный запрос сохранён.')
        context.patch(dict(providerTaskId=remote, submissionState='accepted', phase='processing',
                           providerState=reply.get('status'), providerCheckedAt=now()))

    failures = 0
    while True:
        context.check()
        try:
            if reply is None:
                reply = engine.request('GET', f'{endpoint}/status/{remote}', headers=headers, timeout=20).json()
        except (httpx.TransportError, RuntimeError) as error:
            if isinstance(error, RuntimeError) and getattr(error, 'provider_status', 0) not in (429, 500, 502, 503, 504):
                raise
            failures += 1
            if failures >= 4:
                raise RuntimeError('Нет связи с Runpod. Получение озвучки можно продолжить по сохранённому ID.') from error
            context.patch(dict(phase='waiting', error='Повторяем опрос сохранённой задачи Runpod.'))
            context.sleep(2 * failures)
            continue
        failures = 0
        status = reply.get('status')
        context.patch(dict(providerState=status, providerCheckedAt=now(), phase='processing', error=None))
        if status == 'COMPLETED':
            context.patch(dict(submissionState='completed'))
            result = reply.get('output') or {}
            if isinstance(result, dict):
                if model in (RUNPOD_QWEN_MODEL, RUNPOD_ESPEECH_MODEL):
                    inline = result.get('audio_base64')
                    output_format, inline_key = ('wav', 'inlineWav') if model == RUNPOD_ESPEECH_MODEL else ('mp3', 'inlineMp3')
                    if isinstance(inline, str) and inline and result.get('output_format') == output_format:
                        return {'audio': {inline_key: inline}}
                else:
                    url = result.get('result') or result.get('audio_url')
                    if isinstance(url, str) and url.startswith('https://'):
                        return {'audio': {'url': url}}
        if status not in ('IN_QUEUE', 'IN_PROGRESS'):
            context.patch(dict(providerTerminalError=True))
            error = reply.get('error')
            detail = re.sub(r'https?://\S+|(?i:Bearer)\s+\S+', '…', ' '.join(error.split()))[:360] if isinstance(error, str) else ''
            message = f'Runpod завершил озвучку без аудиофайла. Статус {status or "неизвестен"}.'
            raise ValueError(message + (' ' + detail if detail else ''))
        reply = None
        context.sleep(2)
