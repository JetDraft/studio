import asyncio
import base64
import json
import math
import re
from datetime import UTC, datetime
from pathlib import Path

import httpx
from fastapi import HTTPException
from PIL import Image

from .inference import provider_for
from .media import film_filter, film_size, inspect
from .model_catalog import ACE_STEP, MIRELO_MODEL, RUNPOD_ENDPOINT, balance_groups, balance_row, connection_ready
from . import runpod_image, runpod_video
from .store import INVALID_VIDEO_RESULT, SHORT_VIDEO_RESULT, now, stopped_runware_task, uid
from .studio import ref, with_opening_frame
from .video_models import (AUDIO_RATES, BY_ID, FAL_EDIT_PREFIX, LTX_AUDIO_FPS, LTX_AUDIO_MODEL, RUNPOD_H3_TEMPLATES, VIDEO_MODELS,
                           fal_edit_reference, model_audio_contract, selection_limit, video_model_choices, video_model_for_resolution)
from .voice_catalog import (ELEVEN_SPEECH_MODEL, EMOTIVE_SPEECH_MODELS, RUNPOD_SPEECH_MODELS, RUNWARE_SPEECH_MODEL, SPEECH_LANGUAGES,
                            SPEECH_MODELS, speech_provider)

VIDU = 'https://api.vidu.com'
VIDU_SUBMIT_TIMEOUT = 90
RUNWARE = 'https://api.runware.ai/v1'
FAL_QUEUE = 'https://queue.fal.run/'
IMAGE_MODELS = {'gpt-image-2': 'GPT Image 2', 'gpt-image-2.5-sunburst': 'GPT Image 2.5 Sunburst'}


def remote_cancel_target(job):
    identifier = job.get('providerTaskId')
    if not isinstance(identifier, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,160}', identifier):
        return
    if job.get('provider') == 'vidu':
        return 'POST', f'{VIDU}/ent/v2/tasks/{identifier}/cancel', 'viduKey', 'Token '
    if job.get('provider') == 'runpod':
        endpoint = (job.get('stepProfile') or job.get('modelProfile') or {}).get('endpoint', '')
        if RUNPOD_ENDPOINT.fullmatch(endpoint):
            return 'POST', f'{endpoint}/cancel/{identifier}', 'runpodKey', 'Bearer '
    if job.get('provider') == 'fal':
        path = job.get('falResponsePath')
        if not path:
            model = job.get('modelProfile', {}).get('nativeId') or job.get('request', {}).get('model', '')
            if isinstance(model, str):
                path = '/' + '/'.join(model.split('/')[:2]) + '/requests/' + identifier
        if isinstance(path, str) and re.fullmatch(r'/[A-Za-z0-9_-]+/[A-Za-z0-9_-]+/requests/' + re.escape(identifier), path):
            return 'PUT', FAL_QUEUE + path.lstrip('/') + '/cancel', 'falKey', 'Key '



AMBIENCE_MODEL = 'elevenlabs/sound-effects/v3'
AMBIENCE_PROMPT_LIMIT = 450
MUSIC_MODEL = 'elevenlabs/music/v2.5'
AUDIO_LIMITS_MS = {MIRELO_MODEL: (1000, 10000), AMBIENCE_MODEL: (500, 30000),
                   MUSIC_MODEL: (3000, 600000), ACE_STEP: (10000, 240000)}


def builtin_registry(settings, runtime=None):
    runtime = runtime or {}
    videos = []
    for model in VIDEO_MODELS:
        provider = model['provider']
        if provider == 'local':
            configured = True
        elif provider == 'comfyui':
            configured = bool(runtime.get('comfyUrl') and runtime.get('comfyWorkflow'))
        elif provider == 'runpod':
            configured = False
        else:
            configured = bool(settings.get(provider + 'Key'))
        videos.append(model | {'configured': configured, 'selectionLimit': selection_limit(model)})
    default_image = settings.get('imageModel') or 'gpt-image-2'
    image_ids = dict.fromkeys([default_image, *IMAGE_MODELS, *settings.get('customImageModels', [])])
    image_ids.pop(runpod_image.FLUX3, None)
    image_configured = bool(settings.get('openaiKey'))
    images = [dict(id=model_id, label=IMAGE_MODELS.get(model_id, model_id), provider='openai', configured=image_configured)
              for model_id in image_ids]
    images.append(dict(id=runpod_image.FLUX3, label='FLUX.3 Image Klein', provider='runpod', configured=False,
                       maxImages=runpod_image.FLUX3_MAX_REFERENCES, gpu={
                           'name': 'GeForce RTX 5090', 'vramGb': 32, 'precision': 'INT8', 'usdPerHour': 1.89}))
    audio = [
        dict(id=ACE_STEP, label='ACE-Step 1.5 XL Turbo', provider='runpod', role='film-music', maxSeconds=240),
        dict(id=MIRELO_MODEL, label='Mirelo SFX 1.5', provider='runware', role='effects', rate=.00025, minSeconds=1, maxSeconds=10),
        {'id': AMBIENCE_MODEL, 'label': 'ElevenLabs SFX v3', 'provider': 'fal', 'role': 'effects', 'rate': .002},
        {'id': MUSIC_MODEL, 'label': 'ElevenLabs Music v2.5', 'provider': 'fal', 'role': 'music', 'perMinute': .60},
        *(dict(id=identifier, label=label, provider=speech_provider(identifier), role='dialogue',
               speechFirst=True, emotion=identifier in EMOTIVE_SPEECH_MODELS,
               **({'per1000': rate} if rate is not None else {}),
               **({'languages': sorted(SPEECH_LANGUAGES[identifier])} if identifier in SPEECH_LANGUAGES else {}))
          for identifier, (label, rate) in SPEECH_MODELS.items()),
        {'id': 'alibaba:qwen@3-tts-1.7b-customvoice', 'label': 'Qwen3 TTS', 'provider': 'runware', 'role': 'dialogue', 'per1000': .015},
    ]
    return {'video': videos, 'image': images,
            'audio': [m | {'configured': bool(settings.get(m['provider'] + 'Key'))} for m in audio]}


def registry(settings, runtime=None, *, choices=False):
    from .model_catalog import generation_catalog

    document = settings.get('_studio')
    catalog = generation_catalog(document, runtime or {}) if document else builtin_registry(settings, runtime)
    if choices:
        catalog['video'] = video_model_choices(catalog['video'])
    return catalog


def audio_duration_ms(template, milliseconds):
    """Duration actually sent in one provider call, separate from the edit length."""
    if template not in AUDIO_LIMITS_MS:
        return milliseconds
    if template == ACE_STEP:
        milliseconds = math.ceil(milliseconds / 1000) * 1000
    low, high = AUDIO_LIMITS_MS[template]
    return max(low, min(high, milliseconds))


def effect_options(body):
    if 'effectSteps' in body and (type(body['effectSteps']) is not int or not 5 <= body['effectSteps'] <= 30):
        raise HTTPException(400, 'Выберите от 5 до 30 шагов генерации эффектов.')
    if 'promptInfluence' in body:
        value = body['promptInfluence']
        if type(value) not in (int, float) or not 0 <= value <= 1:
            raise HTTPException(400, 'Влияние описания задаётся от 0 до 1.')
    return {key: body[key] for key in ('effectSteps', 'promptInfluence') if key in body}


def validate_request(kind, request, settings, runtime=None, *, submitted=False):
    groups = registry(settings, runtime)
    model = next((m for m in groups.get(kind, []) if m['id'] == request['model']), None)
    if not model or not model['configured']:
        raise HTTPException(400, 'Выбранная модель не подключена.')
    if submitted:
        return model
    template = model.get('templateId', model['id'])
    if template == ACE_STEP and request.get('audioRole') not in ('film-music', 'music'):
        raise HTTPException(400, 'Откройте генерацию на дорожке «Музыка».')
    if kind == 'audio' and template in RUNPOD_SPEECH_MODELS:
        raise HTTPException(400, 'Откройте генерацию на дорожке «Речь» или «Всё аудио».')
    no_prompt = kind == 'video' and (request.get('workMode') == 'photo-audio' or model.get('noPrompt'))
    if not str(request.get('prompt', '')).strip() and template != 'local/animatic' and not no_prompt:
        raise HTTPException(400, 'Добавьте текст задания.')
    if kind == 'image' and model.get('maxImages') is not None and len(request.get('images', [])) > model['maxImages']:
        raise HTTPException(400, f"Модель принимает до {model['maxImages']} изображений.")
    if kind == 'audio' and template == AMBIENCE_MODEL and len(str(request['prompt'])) > AMBIENCE_PROMPT_LIMIT:
        raise HTTPException(400, f'ElevenLabs принимает описание звука до {AMBIENCE_PROMPT_LIMIT} символов.')
    seconds = request.get('durationMs', 0) / 1000
    if kind == 'audio' and template == MUSIC_MODEL and not 3 <= seconds <= 600:
        raise HTTPException(400, 'Музыкальная запись должна длиться от 3 до 600 секунд.')
    if kind == 'video':
        if request['mode'] not in model['modes']:
            raise HTTPException(400, 'Модель не поддерживает выбранный режим.')
        if request.get('motionSource') and not model.get('motionReference'):
            raise HTTPException(400, 'Эта модель не принимает видео как референс движения.')
        if request['resolution'] not in model['resolutions']:
            raise HTTPException(400, 'Модель не поддерживает это разрешение.')
        model = video_model_for_resolution(model, request['resolution'])
        if ('durations' in model and seconds not in model['durations']) or ('minSeconds' in model and not model['minSeconds'] <= seconds <= model['maxSeconds']):
            raise HTTPException(400, 'Измените длительность под возможности модели.')
        fixed_clip = request.get('referenceVideo') if model.get('referenceSetsDuration') else None
        padded_motion = bool(fixed_clip and request.get('continuityMotion') and template in RUNPOD_H3_TEMPLATES and
                             0 < fixed_clip['endMs'] - fixed_clip['startMs'] < request['durationMs'] and
                             seconds == model.get('minSeconds'))
        if fixed_clip and not padded_motion and abs(fixed_clip['endMs'] - fixed_clip['startMs'] - request['durationMs']) > 1:
            raise HTTPException(400, 'Длительность дубля задаётся границами видео-референса.')
        if model.get('integerSeconds') and not fixed_clip and seconds != int(seconds):
            raise HTTPException(400, 'Эта модель принимает целое число секунд.')
        if request['mode'] in ('video-to-video', 'audio-to-video'):
            source = request.get('speechAudio') or request.get('source')
            if not source:
                raise HTTPException(400, 'Укажите исходный отрывок.')
            if model.get('speechOnly') and not request.get('speechAudio'):
                raise HTTPException(400, 'Загрузите готовую речь сцены.')
            if abs(source['endMs'] - source['startMs'] - request['durationMs']) > 1:
                raise HTTPException(400, 'Длительность обработки задаётся границами исходника.')
        max_audio = model.get('audioMaxByResolution', {}).get(request['resolution'])
        if max_audio and seconds > max_audio:
            raise HTTPException(400, f'Лимит озвучки для {request["resolution"]} — {max_audio:g} с.')
        if request['mode'] == 'reference-to-video':
            if model.get('referenceVideoRequired') and not request.get('referenceVideo'):
                raise HTTPException(400, 'Добавьте видео-референс сцены.')
            lengths = {}
            for field, bounds, name in (('referenceAudio', 'audioBounds', 'Аудиореференс'),
                                        ('referenceVideo', 'videoBounds', 'Видеореференс')):
                if material := request.get(field):
                    length = lengths[field] = (seconds if padded_motion and field == 'referenceVideo' else
                                               (material['endMs'] - material['startMs']) / 1000)
                    if model.get(bounds) and not model[bounds][0] <= length <= model[bounds][1]:
                        low, high = model[bounds]
                        raise HTTPException(400, f'{name} должен быть длительностью {low:g}–{high:g} с.')
            if combined := model.get('combinedSeconds'):
                length = (lengths.get('referenceVideo', 0) +
                          (seconds if template.startswith('alibaba:') else lengths.get('referenceAudio', 0)))
                if length > combined:
                    raise HTTPException(400, f'Общая длительность для этих входов не должна превышать {combined} с.')
        if request.get('endOnly') and not model.get('endOnlyMode'):
            raise HTTPException(400, 'Выберите модель с поддержкой одного конечного кадра.')
        audio_without_frames = (request['mode'] == 'reference-to-video' and model.get('audioReferenceWithoutFrames')
                                and request.get('referenceAudio'))
        appearance_input = (model.get('referenceFrames') or request['mode'] == 'reference-to-video' and model.get('visualRefs')) and request.get('visualReferences')
        if (request['mode'] in ('frames-to-video', 'audio-to-video', 'reference-to-video') and not request.get('images')
                and not appearance_input and not audio_without_frames):
            raise HTTPException(400, 'Добавьте начальный кадр.')
        if model.get('sourceImages') == 'referenceImages' and not request.get('images'):
            raise HTTPException(400, 'Добавьте изображение персонажа для замены.')
        if model.get('promptLimit') and len(request['prompt']) > model['promptLimit']:
            raise HTTPException(400, 'Текст задания превышает лимит выбранной модели.')
        frame_limit = model.get('maxImages', 30)
        visual_limit = model.get('visualRefs', 0)
        if template in RUNPOD_H3_TEMPLATES:
            frame_limit = min(8, frame_limit)
            visual_limit = min(9, visual_limit)
        elif model.get('referenceImageRoles'):
            visual_limit = min(9, visual_limit)
        if len(request.get('images', [])) > frame_limit:
            raise HTTPException(400, 'Слишком много референсов для выбранной модели.')
        if len(request.get('visualReferences', [])) > visual_limit:
            raise HTTPException(400, f'Эта модель принимает до {visual_limit} отдельных образов с выбранными кадрами.')
        combined = model.get('combinedImageLimit') or (model['maxImages'] if model.get('referenceFrames') else None)
        if model.get('referenceOpeningField') and request['mode'] == 'reference-to-video':
            pins = int(bool(request.get('anchorOpening'))) + int(bool(request.get('anchorClosing'))) + int('middleFrameTime' in request)
            if len(request.get('images', [])) - pins + len(request.get('visualReferences', [])) > 9:
                raise HTTPException(400, 'Модель принимает до 9 изображений в списке референсов.')
        if combined and len(request.get('images', [])) + len(request.get('visualReferences', [])) > combined:
            raise HTTPException(400, f"Выберите до {combined} изображений вместе с кадрами сцены.")
        if model.get('referenceOnly') and not request.get('images'):
            raise HTTPException(400, 'Для Vidu S2 выберите готовый кадр в целевом стиле.')
        if request.get('strength') and request['strength'] not in [f'{prefix}_{level}' for prefix in ('adhere', 'flex', 'reimagine') for level in (1, 2, 3)]:
            raise HTTPException(400, 'Неизвестная сила преобразования.')
    return model


def video_output_seconds(model, request):
    duration_ms = request['durationMs']
    if request.get('visibleDurationMs'):
        return request['visibleDurationMs'] / 1000
    if request.get('endOnly') and model.get('endOnlyMinSeconds'):
        return max(duration_ms / 1000, model['endOnlyMinSeconds'])
    if model.get('templateId', model['id']) == LTX_AUDIO_MODEL:
        # LTX works with 8n + 1 frames. Leave 1 ms so rounding to whole frames keeps the last frame.
        frame_ms = 1000 // LTX_AUDIO_FPS
        frames = 8 * math.ceil((duration_ms - frame_ms) / (8 * frame_ms)) + 1
        return (frames * frame_ms + 1) / 1000
    return duration_ms / 1000


def quote(kind, request, settings, runtime=None):
    model = validate_request(kind, request, settings, runtime)
    if model['provider'] == 'runpod':
        rate = model.get('gpu', {}).get('usdPerHour')
        tariff = f'Runpod · {rate:.2f} USD/ч активного воркера. ' if rate is not None else ''
        return dict(amount=None, unit='USD', estimated=True, checkedAt='2026-11-29', model=model['id'],
                    note=tariff + 'Оплачивается время работы GPU, включая запуск и ожидание перед выключением.')
    seconds = video_output_seconds(model, request) if kind == 'video' else request.get('durationMs', 0) / 1000
    billable = max(model.get('minBillable', 0), math.ceil(seconds) if model.get('referenceOnly') else seconds)
    rate_date = '2026-11-26' if model['id'] == MUSIC_MODEL else '2026-11-23' if model['id'].startswith('viduq3-') else '2026-11-18'
    if kind == 'video':
        resolution = request['resolution']
        rate = model.get('rates', {}).get(resolution, model.get('rate'))
        template = model.get('templateId', model['id'])
        audio_rates = AUDIO_RATES.get(template.removesuffix('-refs')) if 'audio' in request else None
        builtin = BY_ID.get(template, {})
        if audio_rates and rate == builtin.get('rates', {}).get(resolution, builtin.get('rate')):
            sizes, silent_rates, sound_rates = audio_rates
            if resolution in sizes:
                rates = sound_rates if request['audio'] else silent_rates
                rate = rates[sizes.index(resolution)]
                rate_date = '2026-11-30'
        if request.get('endOnly') and model.get('referenceRates'):
            rate = model['referenceRates'].get(resolution)
        image_cost = model.get('inputImageRate', 0) * len(request.get('images', []))
        if template == 'prunaai:p-video@2-pro' and request.get('visualReferences'):
            rate = {'480p': .02, '768p': .035}[resolution]
            image_cost = .01 * (len(request['images']) + len(request['visualReferences']))
        amount = round(rate * billable + image_cost, 4) if rate is not None else None
        if request.get('motionSource'):
            amount = None
    elif kind == 'audio':
        seconds = audio_duration_ms(model.get('templateId', model['id']), request.get('durationMs', 0)) / 1000
        if 'perMinute' in model:
            amount = round(model['perMinute'] * math.ceil(seconds / 60), 4)
        else:
            amount = (round(model['per1000'] * len(request['prompt']) / 1000, 4) if 'per1000' in model
                      else round(model['rate'] * seconds, 4) if 'rate' in model else None)
    else:
        amount = None
    return {'amount': amount, 'unit': model.get('unit', 'USD'), 'estimated': True, 'checkedAt': rate_date,
            'note': 'Стоимость рассчитывает провайдер' if amount is None else 'Оценка по тарифу провайдера', 'model': model['id']}


def fal_video_endpoint(model, request):
    if model.get('nativeId'):
        return model['nativeId']
    if request['mode'] == 'text-to-video':
        return model['textEndpoint']
    if 'first-last-frame-to-video' in model['id'] and len(request.get('images', [])) == 1:
        return model['id'].replace('first-last-frame-to-video', 'image-to-video')
    return model['id']


def fal_resolution(model, size):
    if model['id'].startswith('minimax/'):
        return '2K' if size == '1440p' else size.upper()
    return '4k' if size == '2160p' else size


def set_model_audio(body, model, request):
    if 'audio' not in request or not (field := (model_audio_contract(model) or {}).get('field')):
        return
    *parents, name = field.split('.')
    target = body
    for parent in parents:
        target[parent] = dict(target.get(parent, {}))
        target = target[parent]
    target[name] = request['audio']


def fal_frame_payload(model, request, images):
    seconds = request['durationMs'] / 1000
    duration = int(seconds) if seconds.is_integer() else seconds
    if model.get('durationFormat') == 'string':
        duration = str(duration)
    elif model.get('durationFormat') == 'seconds':
        duration = f'{duration}s'
    body = {'prompt': request['prompt'], 'duration': duration, **model.get('falSettings', {})}
    if images:
        first = 'image_url' if 'first-last-frame-to-video' in model['id'] and len(images) == 1 else model.get('startField', 'image_url')
        body[model['endField'] if request.get('endOnly') else first] = images[0]
    if not images or model.get('sendAspectRatio'):
        body['aspect_ratio'] = request.get('aspectRatio', '16:9')
    if len(images) > 1:
        body[model['endField']] = images[1]
    if model.get('sendResolution'):
        body['resolution'] = fal_resolution(model, request['resolution'])
    set_model_audio(body, model, request)
    return body


def fal_audio_video_payload(model, request, images, audio_url=None, video_url=None):
    body = dict(model.get('falSettings', {}))
    if request['prompt']:
        body['prompt'] = request['prompt']
    if request['mode'] == 'reference-to-video':
        image_field, video_field, audio_field = model['referenceFields']
        if request.get('anchorOpening') or request.get('anchorClosing') or 'middleFrameTime' in request:
            frames = list(images[:len(request['images'])])
            appearances = images[len(frames):]
            if request.get('anchorOpening'):
                body[model['referenceOpeningField']] = frames.pop(0)
            if request.get('anchorClosing'):
                body['end_image_url'] = frames.pop()
            if 'middleFrameTime' in request:
                body.update(middle_image_url=frames.pop(), middle_frame_time=request['middleFrameTime'])
            images = [*frames, *appearances]
        if images:
            body[image_field] = images if image_field.endswith('_urls') else images[0]
        if video_url:
            body[video_field] = [video_url]
        if audio_url:
            body[audio_field] = [audio_url] if audio_field.endswith('_urls') else audio_url
        seconds = request['durationMs'] / 1000
        seconds = int(seconds) if seconds.is_integer() else seconds
        body['duration'] = str(seconds) if model.get('durationFormat') == 'string' else seconds
        body['resolution'] = fal_resolution(model, request['resolution'])
    else:
        body.update(image_url=images[0], audio_url=audio_url)
        if model.get('sendResolution'):
            body['resolution'] = fal_resolution(model, request['resolution'])
    if model.get('sendAspectRatio'):
        body['aspect_ratio'] = request.get('aspectRatio', 'auto')
    set_model_audio(body, model, request)
    return body


def vidu_video_payload(model, request, images, job_id, sounds=()):
    body = {'model': model.get('nativeId', model['id']), 'prompt': request['prompt'],
            'duration': int(video_output_seconds(model, request)), 'resolution': request['resolution'],
            'audio': request.get('audio', False), 'payload': job_id}
    if request['mode'] == 'text-to-video':
        body['aspect_ratio'] = request.get('aspectRatio', '16:9')
        return 'text2video', body
    body['images'] = images
    if model.get('referenceFrames') or request.get('endOnly'):
        body['aspect_ratio'] = request.get('aspectRatio', '16:9')
        if sounds:
            body.update(sounds=list(sounds), audio=True)
        return 'reference2video', body
    if len(images) == 2:
        return 'start-end2video', body
    body['is_rec'] = False
    return 'img2video', body


def runware_video_payload(model, request, images, *, video_id=None, audio_id=None, image_size=None, visual_refs=(), motion_id=None):
    body = dict(taskType='videoInference', model=model.get('nativeId', model['id']), positivePrompt=request['prompt'],
                numberResults=1, deliveryMethod='async', outputType='URL', outputFormat='MP4', includeCost=True)
    if not request['prompt']:
        body.pop('positivePrompt')
    size = request['resolution']
    mode = request.get('mode', 'frames-to-video')
    sizing = model.get('sizing')
    aspect = request.get('aspectRatio')
    if sizing == 'runway-aspect':
        width, height = image_size or film_size(size, aspect)
        allowed = [(1280,720), (720,1280), (1104,832), (832,1104), (960,960)]
        body['width'], body['height'] = min(allowed, key=lambda pair: abs(math.log(pair[0]*height / (pair[1]*width))))
    elif sizing == 'ltx-aspect':
        dimensions = image_size or film_size(size, aspect)
        scale = min(int(size.rstrip('p')) / min(dimensions), 2048 / max(dimensions))
        body['width'], body['height'] = (max(128, 64 * round(edge * scale / 64)) for edge in dimensions)
    elif sizing == 'dimensions' or mode == 'text-to-video':
        width, height = model.get('sizesByResolution', {}).get(size, film_size(size, '16:9'))
        body['width'], body['height'] = (height, width) if aspect == '9:16' else (width, height)
    elif sizing != 'fixed':
        aliases = {'2160p': '4K' if model['id'].startswith('google:') else '4k', '1440p': '2k'}
        body['resolution'] = size if body['model'] == 'minimax:h3@0' else aliases.get(size, size)
    inputs = {}
    if motion_id:
        inputs['referenceVideos'] = [motion_id]
    if visual_refs:
        inputs['referenceImages'] = list(visual_refs)
    if video_id:
        inputs['video'] = video_id
    if audio_id:
        inputs['audio'] = audio_id
    if images:
        field = model.get('sourceImages', 'frameImages')
        if field == 'image':
            inputs[field] = images[0]
        elif field == 'referenceImages':
            inputs[field] = [*images, *visual_refs]
        else:
            inputs[field] = [dict(image=image, frame='last' if request.get('endOnly') or i else 'first') for i, image in enumerate(images)]
    if mode == 'reference-to-video':
        image_field, video_field, audio_field = model['referenceFields']
        inputs = {image_field: [*images, *visual_refs]}
        if video_id:
            inputs[video_field] = [video_id]
        if audio_id:
            inputs[audio_field] = [audio_id]
    if inputs:
        body['inputs'] = inputs
    duration_from_media = ((video_id or audio_id) and mode != 'reference-to-video' or
                           video_id and model.get('referenceSetsDuration'))
    if not duration_from_media or model.get('sendAudioDuration'):
        seconds = video_output_seconds(model, request)
        body['duration'] = int(seconds) if seconds.is_integer() else seconds
    if model['id'] == LTX_AUDIO_MODEL:
        body['fps'] = LTX_AUDIO_FPS
    if model.get('runwareSettings'):
        body['settings'] = model['runwareSettings']
    if model.get('runwareProviderSettings'):
        body['providerSettings'] = model['runwareProviderSettings']
    if model['id'] == 'prunaai:p-video@2-pro' and visual_refs:
        body['settings'] = {'mode': 'speed', 'promptUpsampling': 'off'}
    if model['id'] == 'luma:ray@3.2-edit':
        body['settings'] = {'edit': {'strength': request.get('strength', 'flex_2'),
                                    'controls': {'face': False, 'poseStrength': 'coarse', 'trajectorySparsity': 0}}}
    set_model_audio(body, model, request)
    return body


async def interruptible_response(method, url, timeout, check, on_event, **kwargs):
    async def receive():
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
            if not on_event:
                return await client.request(method, url, **kwargs)
            async with client.stream(method, url, **kwargs) as response:
                if response.status_code >= 400 or 'text/event-stream' not in response.headers.get('content-type', ''):
                    await response.aread()
                    return response
                data = []
                async for line in response.aiter_lines():
                    if line.startswith('data:'):
                        data.append(line[5:].lstrip())
                    if line or not data:
                        continue
                    payload = '\n'.join(data)
                    data.clear()
                    if payload == '[DONE]':
                        break
                    event = json.loads(payload)
                    kind = event.get('type')
                    if kind in ('response.completed', 'response.failed', 'response.incomplete'):
                        return httpx.Response(response.status_code, json=event['response'])
                    if kind == 'error':
                        raise RuntimeError(event.get('message') or 'Модель прервала поток ответа.')
                    on_event(event)
                raise httpx.RemoteProtocolError('Поток ответа модели прервался до завершения.')

    check()
    task = asyncio.create_task(receive())
    try:
        while not task.done():
            await asyncio.wait((task,), timeout=.5)
            check()
        return task.result()
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


class Providers:
    def __init__(self, store, media, vault):
        self.store, self.media, self.vault = store, media, vault

    def request(self, method, url, *, timeout=45, check=None, on_event=None, **kwargs):
        response = (asyncio.run(interruptible_response(method, url, timeout, check, on_event, **kwargs)) if check
                    else httpx.request(method, url, timeout=timeout, follow_redirects=False, **kwargs))
        if response.status_code >= 400:
            message = response.text[:1000]
            try:
                value = response.json()
                message = str(value.get('error', {}).get('message') or value.get('detail') or value.get('message') or message)
                if value.get('errors'):
                    item = value['errors'][0]
                    message = item.get('message', message)
                    if item.get('responseContent'):
                        nested = json.loads(item['responseContent'])
                        detail = nested.get('detail', {}).get('error', {})
                        message = detail.get('message', message)
                        if detail.get('code') == 'content_moderated':
                            message = 'Провайдер отклонил материалы по правилам сервиса (content_moderated).'
            except (ValueError, AttributeError, TypeError, KeyError, IndexError):
                pass
            error = RuntimeError(f'Провайдер ответил HTTP {response.status_code}. {message}')
            error.provider_status = response.status_code
            error.provider_detail = response.text[:8000]
            raise error
        return response

    def check_video_speech(self, owner, state):
        if expected := state.get('voiceSignature'):
            from .video_preflight import voice_snapshot
            project, scene = self.store.scene(owner, state['projectId'], state['sceneId'])
            if voice_snapshot(project, scene) != expected:
                raise ValueError('Озвучка изменилась перед отправкой. Проверьте входы видеозадания.')

        if expected := state.get('generationInputSignature') or state.get('originInputSignature'):
            from .video_preflight import generation_input_snapshot
            project, scene = self.store.scene(owner, state['projectId'], state['sceneId'])
            request = state['request']
            if generation_input_snapshot(project, scene, request.get('workMode', 'photo-audio'),
                                         with_origin=not request.get('timelineSound'),
                                         use_audio=request.get('useAudioReference')) != expected:
                raise ValueError('Входы видеозадания изменились перед отправкой. Проверьте режим и референсы.')

    def paid(self, row, context, method, url, *, headers, timeout=600, **kwargs):
        state = context.state()
        if state.get('submissionAttempted'):
            raise RuntimeError('Исход отправки неизвестен. Сверьте ID запроса и время отправки в истории провайдера.')
        self.check_video_speech(row['owner'], state)
        context.patch({'submissionAttempted': True, 'submissionState': 'attempted', 'submittedAt': now(), 'phase': 'submitting'})
        try:
            result = self.request(method, url, headers={**headers, 'X-Request-ID': row['id']}, timeout=timeout, **kwargs)
            return result.json()
        except BaseException as error:
            status = getattr(error, 'provider_status', 0)
            rejected = 400 <= status < 500 and not (status == 408 and state.get('provider') == 'vidu')
            context.patch({'submissionState': 'rejected' if rejected else 'uncertain'})
            raise

    def find_vidu_task(self, row, context, cfg, model, submitted_at, known_ids):
        def timestamp(value):
            return datetime.fromtimestamp(value / 1000, UTC).isoformat(timespec='seconds').replace('+00:00', 'Z')

        params = {'created_at.from': timestamp(submitted_at - 60000),
                  'created_at.to': timestamp(min(now() + 60000, submitted_at + 11 * 60000)),
                  'pager.pagesz': 100}
        headers = {'Authorization': 'Token ' + cfg['viduKey']}
        details_auth = 'Bearer ' if model.get('referenceFrames') or model.get('referenceOnly') else 'Token '
        details_headers = {'Authorization': details_auth + cfg['viduKey']}
        native_model = model.get('nativeId', model['id']).lower()
        checked = set()
        for _ in range(2):
            listing = self.request('GET', VIDU + '/ent/v2/tasks', params=params.copy(), headers=headers,
                                   timeout=8, check=context.check).json()
            for summary in listing.get('tasks') or []:
                identifier = str(summary.get('id') or '')
                if not re.fullmatch(r'[A-Za-z0-9_-]{1,160}', identifier) or identifier in known_ids or identifier in checked:
                    continue
                if summary.get('model') and str(summary['model']).lower() != native_model:
                    continue
                checked.add(identifier)
                try:
                    detail = self.request('GET', f'{VIDU}/ent/v2/tasks/{identifier}/creations',
                                          headers=details_headers, timeout=8, check=context.check).json()
                except RuntimeError as error:
                    if getattr(error, 'provider_status', None) != 404:
                        raise
                    continue
                if str(detail.get('id', identifier)) == identifier and detail.get('payload') == row['id']:
                    return identifier
            next_page = listing.get('next_page_token')
            if not next_page or params.get('pager.page_token') == next_page:
                break
            params['pager.page_token'] = next_page
        return None

    def recover_vidu_submission(self, row, context, cfg, model):
        submitted_at = context.state().get('submittedAt')
        context.patch({'submissionState': 'uncertain', 'phase': 'submitting',
                       'progress': 'Сверяем отправку с историей Vidu'})
        if submitted_at:
            with self.store.connect() as db:
                known_ids = {str(task[0]) for task in db.execute("""
                    SELECT json_extract(document,'$.providerTaskId') FROM jobs
                    WHERE owner=? AND json_extract(document,'$.provider')='vidu'
                    AND json_extract(document,'$.providerTaskId') IS NOT NULL
                """, (row['owner'],))}
            for delay in (0, 4, 12):
                if delay:
                    context.sleep(delay)
                try:
                    remote = self.find_vidu_task(row, context, cfg, model, submitted_at, known_ids)
                except (httpx.HTTPError, RuntimeError, ValueError, TypeError, AttributeError):
                    continue
                if remote:
                    context.patch({'progress': ''})
                    return remote
        raise RuntimeError('История Vidu не подтвердила приём задачи. '
                           'Перед новым запуском сверьте отправку по ID и времени в очереди.')

    def submit_vidu(self, row, context, cfg, model, endpoint, headers, body):
        for last_attempt in (False, True):
            try:
                response = self.paid(row, context, 'POST', endpoint, headers=headers, json=body,
                                     timeout=VIDU_SUBMIT_TIMEOUT, check=context.check)
            except (httpx.ConnectError, httpx.ConnectTimeout) as error:
                # The connection failed before an HTTP request could be sent.
                context.patch({'submissionAttempted': False, 'submissionState': 'rejected'})
                if last_attempt:
                    raise RuntimeError('Не удалось установить соединение с Vidu.') from error
                context.sleep(2)
                continue
            except (httpx.HTTPError, RuntimeError, ValueError):
                if context.state().get('submissionState') != 'uncertain':
                    raise
                break
            if isinstance(response, dict):
                remote = str(response.get('task_id') or response.get('id') or '')
                if re.fullmatch(r'[A-Za-z0-9_-]{1,160}', remote):
                    return remote
            break
        return self.recover_vidu_submission(row, context, cfg, model)

    def cancel_remote(self, owner, job):
        target = remote_cancel_target(job)
        if target is None:
            return 'unconfirmed'
        method, url, key, prefix = target
        cfg = self.vault.read(owner)
        profile = job.get('stepProfile') or job.get('modelProfile') or next((value for value in (job.get('inferenceProfiles') or {}).values()
                                                    if value and value['providerId'] == job.get('stepProviderId')), None)
        try:
            connection = provider_for(cfg, profile) if profile and profile['adapter'] + 'Key' == key else None
        except ValueError:
            return 'unconfirmed'
        if not (token := (connection or {}).get('key') or cfg.get(key)):
            return 'unconfirmed'
        try:
            response = self.request(method, url, headers={'Authorization': prefix + token}, timeout=6)
            if key == 'viduKey' and response.status_code == 200:
                return 'requested'
            status = response.json().get('status')
            if status == 'OK' and response.status_code == 200:
                return 'confirmed'
            if key == 'runpodKey' and status == 'CANCELLED':
                return 'confirmed'
            if status == 'CANCELLATION_REQUESTED' and response.status_code == 202:
                return 'requested'
        except (httpx.HTTPError, RuntimeError, ValueError, AttributeError):
            pass
        return 'unconfirmed'

    def runware_response(self, token, remote, **kwargs):
        return self.request('POST', RUNWARE, headers={'Authorization': 'Bearer ' + token},
                            json=[{'taskType': 'getResponse', 'taskUUID': remote}], **kwargs).json()

    def stopped_runware_video_status(self, owner, job):
        remote = stopped_runware_task(job)
        if not remote:
            return None
        try:
            cfg = self.vault.read(owner)
            profile = job.get('modelProfile')
            key = provider_for(cfg, profile)['key'] if profile else cfg.get('runwareKey')
            if not key:
                return None
            response = self.runware_response(key, remote, timeout=5)
        except (httpx.HTTPError, RuntimeError, ValueError):
            return None

        if not isinstance(response, dict):
            return None
        records, errors = response.get('data') or [], response.get('errors') or []
        if not isinstance(records, list) or not isinstance(errors, list):
            return None
        item = next((entry for entry in records if isinstance(entry, dict)
                     and entry.get('taskUUID') == remote and entry.get('taskType') == 'videoInference'), {})
        status = str(item.get('status') or '').lower()
        checked = {'providerTaskId': remote, 'providerCheckedAt': now(), 'providerState': status}
        if status == 'success' or item.get('videoURL'):
            cost = item.get('cost')
            return dict(checked, providerState='success', submissionState='completed', error=None,
                        outputUrl=item.get('videoURL'), actualCost=cost if type(cost) in (int, float) and math.isfinite(cost) else None)
        terminal = ('error', 'failed', 'cancelled', 'canceled')
        if status in terminal or any(
                isinstance(error, dict) and error.get('taskUUID') == remote
                and (error.get('taskType') == 'videoInference'
                     or error.get('taskType') is None and error.get('status') in terminal)
                for error in errors):
            return dict(checked, providerState=status if status in terminal else 'failed', providerTerminalError=True)
        if status:
            return dict(checked, submissionState='accepted')
        return None

    def image_uri(self, owner, ref):
        return 'data:image/jpeg;base64,' + base64.b64encode(self.media.picture(owner, ref, ref.get('aspectRatio'))).decode()

    def fal_upload(self, cfg, path, mime):
        response = self.request('POST', 'https://rest.fal.ai/storage/upload/initiate?storage_type=fal-cdn-v3',
                                headers={'Authorization': 'Key ' + cfg['falKey']}, json={'file_name': Path(path).name, 'content_type': mime}).json()
        for key in ('upload_url', 'file_url'):
            url = httpx.URL(response[key])
            if url.scheme != 'https' or not (url.host == 'fal.media' or url.host.endswith('.fal.media')):
                raise ValueError('Некорректный адрес загрузки fal.ai.')
        with Path(path).open('rb') as stream:
            self.request('PUT', response['upload_url'], headers={'Content-Type': mime}, content=stream.read(), timeout=180)
        return response['file_url']

    def runware_upload(self, cfg, path, mime):
        task_id = uid()
        content = path if isinstance(path, bytes) else Path(path).read_bytes()
        body = [{'taskType': 'mediaStorage', 'taskUUID': task_id, 'operation': 'upload',
                 'media': 'data:' + mime + ';base64,' + base64.b64encode(content).decode()}]
        response = self.request('POST', RUNWARE, headers={'Authorization': 'Bearer ' + cfg['runwareKey']}, json=body, timeout=180).json()
        item = next((item for item in response.get('data', []) if item.get('taskUUID') == task_id), {})
        if not item.get('mediaUUID'):
            raise ValueError('Runware не подтвердил загрузку медиа.')
        return item['mediaUUID']

    def vidu_upload(self, cfg, path, seconds):
        endpoint = VIDU + '/tools/v1/files/uploads'
        headers = {'Authorization': 'Token ' + cfg['viduKey']}
        created = self.request('POST', endpoint, headers=headers, json={'scene': 'vidu', 'metadata': {'duration': str(seconds)}}).json()
        upload_id = str(created['id'])
        url = httpx.URL(created['put_url'])
        if url.scheme != 'https' or not url.host.startswith('prod-maas-uploads.s3.') or not url.host.endswith(('.amazonaws.com', '.amazonaws.com.cn')):
            raise ValueError('Некорректный адрес загрузки Vidu.')
        signed_headers = {str(k).lower(): str(v) for k, v in created.get('headers', {}).items() if str(k).lower() == 'content-type' or str(k).lower().startswith('x-amz-')}
        signed_headers.setdefault('content-type', 'video/mp4')
        if 'x-amz-meta-duration' in url.params.get('X-Amz-SignedHeaders', '').split(';'):
            signed_headers['x-amz-meta-duration'] = str(seconds)
        with Path(path).open('rb') as stream:
            uploaded = self.request('PUT', str(url), headers=signed_headers, content=stream.read(), timeout=180)
        finished = self.request('PUT', endpoint + '/' + upload_id + '/finish', headers=headers,
                                json={'id': upload_id, 'etag': uploaded.headers['etag']}, timeout=90).json()
        if finished.get('uri') != 'ssupload:?id=' + upload_id:
            raise ValueError('Vidu не подтвердил передачу исходника.')
        return finished['uri']

    def generate(self, row, context):
        state = context.state()
        owner = row['owner']
        cfg = self.vault.read(owner)
        if state['kind'] == 'image' and 'frame-composition' in state.get('inferenceProfiles', {}):
            from .frame_composition import analyze_source
            analyze_source(self, row, context, cfg)
            state = context.state()
        request = state['request']
        kind = state['kind']
        remote = state.get('providerTaskId')
        recovering = state.get('runwareTaskUUID') if state.get('submissionAttempted') and state.get('submissionState') != 'rejected' else None
        profile = state.get('modelProfile')
        connection = None
        if profile:
            connection = provider_for(cfg, profile, image=kind == 'image')
            cfg = dict(cfg, **{connection['adapter'] + 'Key': connection.get('key')})
            model = dict(profile['params'], id=profile['templateId'], provider=profile['adapter'])
            if profile['nativeId'] != profile['templateId']:
                model['nativeId'] = profile['nativeId']
            if kind == 'image' and connection['adapter'] == 'openai':
                cfg['openaiBase'] = profile['endpoint']
        else:
            # Already queued jobs retain their original identifier and can resume after migration.
            submitted = remote or recovering or (state.get('provider') == 'vidu' and state.get('submissionAttempted'))
            model = validate_request(kind, request, cfg, self.store.config.runtime, submitted=bool(submitted))
        provider = model['provider']
        context.patch({'provider': provider})
        if kind == 'image' and provider == 'openai':
            return self.openai_image(row, context, cfg)
        if provider == 'local':
            return self.local_video(row, context)
        if provider == 'comfyui':
            return self.comfy_video(row, context)
        if provider == 'runpod':
            if not connection:
                raise ValueError('Подключение Runpod недоступно. Откройте настройки студии.')
            if kind == 'image':
                if model['id'] != runpod_image.FLUX3:
                    raise ValueError('Для фотографий Runpod выберите профиль FLUX.3 Image Klein.')
                request = {'quality': cfg.get('imageQuality') or 'medium', **request}
                return runpod_video.generate(self, row, context, connection, request=request)
            return runpod_video.generate(self, row, context, connection)
        if not remote and recovering:
            remote = recovering
            context.patch({'providerTaskId': remote, 'phase': 'processing'})
        if not remote:
            if state.get('submissionAttempted'):
                if provider == 'vidu' and state.get('submissionState') not in ('rejected', 'abandoned'):
                    remote = self.recover_vidu_submission(row, context, cfg, model)
                    context.patch({'providerTaskId': remote, 'submissionState': 'accepted', 'phase': 'processing',
                                   'providerCheckedAt': now(), 'providerState': 'accepted'})
                    return self.poll(row, context, cfg, provider, model)
                raise RuntimeError('Неизвестный исход отправки. Продолжите по сохранённому ID провайдера.')
            self.check_video_speech(owner, state)
            aspect = request.get('aspectRatio')
            preparing = {'phase': 'preparing'}
            if kind == 'video' and aspect:
                preparing['expectedVideoSize'] = list(film_size(request['resolution'], aspect))
            context.patch(preparing)
            images = request.get('images', [])
            if kind == 'video' and aspect and request['mode'] != 'video-to-video':
                images = [dict(i, media=dict(i['media'], aspectRatio=aspect)) for i in images]
            visuals = request.get('visualReferences', [])
            source = request.get('source')
            speech = request.get('speechAudio')
            clip = None
            reference_audio = None
            reference_video = None
            motion_clip = None
            try:
                if speech:
                    pad_to_ms = round(1000 * video_output_seconds(model, request)) if model['id'] == LTX_AUDIO_MODEL else 0
                    clip = self.media.source_audio(owner, speech, check=context.check,
                                                   compressed=model['id'].endswith('/ai-avatar'), pad_to_ms=pad_to_ms)
                elif source:
                    if request['mode'] == 'audio-to-video':
                        clip = self.media.source_audio(owner, source, check=context.check)
                    else:
                        clip = self.media.clip(owner, source, request['resolution'], minimum=model.get('minSeconds', 0),
                                               short_side=model.get('referenceOnly', False), aspect_ratio=request.get('aspectRatio'),
                                               silent=request.get('workMode') == 'photo-video-prompt', check=context.check)
                if material := request.get('referenceAudio'):
                    if provider == 'vidu' and (bounds := model.get('audioBounds')):
                        reference_audio = self.media.vidu_reference_audio(owner, material, bounds, check=context.check)
                    else:
                        reference_audio = self.media.source_audio(owner, material, check=context.check, mp3=provider == 'vidu')
                if material := request.get('referenceVideo'):
                    reference_video = self.media.clip(owner, material, model.get('referenceVideoResolution', '540p'),
                                                      aspect_ratio=aspect, short_side=True, silent=True, check=context.check)
                if provider == 'vidu':
                    headers = {'Authorization': ('Bearer ' if model['id'] == 'vidu-s2-editing' else 'Token ') + cfg['viduKey']}
                    if model['id'] == 'vidu-s2-editing':
                        video_uri = state.get('providerSourceId') or self.vidu_upload(cfg, clip, inspect(clip)['durationMs'] / 1000)
                        context.patch({'providerSourceId': video_uri})
                        body = {'model': model.get('nativeId', model['id']), 'video': video_uri, 'actions': [{'time_s': 0, 'image_uri': self.image_uri(owner, images[0]['media']), 'editing_type': 'style_transfer'}], 'payload': row['id']}
                        endpoint = VIDU + '/ent/s_editing/offline'
                    else:
                        sounds = ['data:video/mp3;base64,' + base64.b64encode(reference_audio.read_bytes()).decode()] if reference_audio else []
                        refs = [self.image_uri(owner, image['media']) for image in [*images, *visuals]]
                        route, body = vidu_video_payload(model, request, refs, row['id'], sounds)
                        endpoint = VIDU + '/ent/v2/' + route
                        if len(json.dumps(body, ensure_ascii=False).encode()) > 20 * 1024 * 1024:
                            raise ValueError('Размер изображений превышает лимит запроса Vidu в 20 МБ.')
                    remote = self.submit_vidu(row, context, cfg, model, endpoint, headers, body)
                elif provider == 'fal':
                    if kind == 'audio':
                        body = self.audio_body(dict(request, model=model['id']), provider)
                    elif request['mode'] in ('audio-to-video', 'reference-to-video'):
                        audio_path = reference_audio or clip
                        audio_url = self.fal_upload(cfg, audio_path, 'audio/mp4' if audio_path.suffix == '.m4a' else 'audio/wav') if audio_path else None
                        video_url = self.fal_upload(cfg, reference_video, 'video/mp4') if reference_video else None
                        body = fal_audio_video_payload(model, request, [self.image_uri(owner, i['media']) for i in [*images, *visuals]],
                                                       audio_url, video_url)
                    elif source:
                        body = {'prompt': FAL_EDIT_PREFIX + request['prompt'], 'video_url': self.fal_upload(cfg, clip, 'video/mp4'),
                                'keep_audio': request.get('workMode') != 'photo-video-prompt'}
                        if images or visuals:
                            body['image_urls'] = [self.image_uri(owner, image['media']) for image in [*images, *visuals]]
                            body['prompt'] += fal_edit_reference(len(body['image_urls']))
                    else:
                        body = fal_frame_payload(model, request, [self.image_uri(owner, image['media']) for image in images])
                    endpoint = fal_video_endpoint(model, request) if kind == 'video' and not source else model.get('nativeId', model['id'])
                    result = self.paid(row, context, 'POST', FAL_QUEUE + endpoint, headers={'Authorization': 'Key ' + cfg['falKey']}, json=body)
                    remote = result.get('request_id')
                    # fal returns the canonical queue path, which can differ from the inference endpoint.
                    if remote and result.get('response_url'):
                        url = httpx.URL(result['response_url'])
                        if (url.scheme == 'https' and url.host == 'queue.fal.run' and url.port in (None, 443)
                                and not url.userinfo and not url.query and url.path.endswith('/requests/' + remote)):
                            context.patch({'falResponsePath': url.path})
                else:
                    if kind == 'audio':
                        body = self.audio_body(dict(request, model=model['id']), provider)
                        body['model'] = model.get('nativeId', model['id'])
                    else:
                        image_size = None
                        if model.get('sizing') in ('runway-aspect', 'ltx-aspect') and not aspect and images:
                            with Image.open(self.media.path(owner, images[0]['media'])) as picture:
                                image_size = picture.size
                        audio_input = request['mode'] == 'audio-to-video'
                        motion_id = None
                        if request.get('motionSource'):
                            motion_clip = self.media.clip(owner, request['motionSource'], model['referenceVideoResolution'],
                                                          aspect_ratio=aspect, short_side=True, silent=True, check=context.check)
                            motion_id = self.runware_upload(cfg, motion_clip, 'video/mp4')
                        if model['id'] == 'luma:ray@3.2-edit':
                            refs = [self.runware_upload(cfg, self.media.picture(owner, image['media']), 'image/jpeg') for image in images]
                        else:
                            refs = [self.image_uri(owner, image['media']) for image in images]
                        body = runware_video_payload(model, request, refs, image_size=image_size, motion_id=motion_id,
                            visual_refs=[self.image_uri(owner, v['media']) for v in visuals],
                            video_id=self.runware_upload(cfg, reference_video or clip, 'video/mp4') if reference_video or clip and not audio_input else None,
                            audio_id=self.runware_upload(cfg, reference_audio or clip, 'audio/wav') if reference_audio or audio_input else None)
                    task_uuid = state.get('runwareTaskUUID') or uid()
                    submission = {'runwareTaskUUID': task_uuid}
                    if kind == 'video' and 'width' in body and 'height' in body:
                        submission['expectedVideoSize'] = [body['width'], body['height']]
                    context.patch(submission)
                    body['taskUUID'] = task_uuid
                    result = self.paid(row, context, 'POST', RUNWARE, headers={'Authorization': 'Bearer ' + cfg['runwareKey']},
                                       json=[body], check=context.check)
                    if result.get('errors'):
                        context.patch({'submissionState': 'rejected'})
                        raise ValueError(str(result['errors']))
                    remote = task_uuid
                    immediate = next((item for item in result.get('data', []) if item.get('taskUUID') == remote and item.get(kind + 'URL')), None)
                    if immediate:
                        context.patch({'providerTaskId': remote, 'submissionState': 'accepted', 'outputUrl': immediate[kind + 'URL'], 'actualCost': immediate.get('cost')})
            finally:
                for temporary in (motion_clip, clip, reference_audio, reference_video):
                    if temporary:
                        temporary.unlink(missing_ok=True)
            if not remote:
                context.patch({'submissionState': 'uncertain'})
                raise ValueError('Провайдер не подтвердил ID задачи. Проверьте историю по requestId.')
            context.patch({'providerTaskId': remote, 'submissionState': 'accepted', 'phase': 'processing',
                           'providerCheckedAt': now(), 'providerState': 'accepted'})
        return self.poll(row, context, cfg, provider, model)

    def poll(self, row, context, cfg, provider, model):
        remote = context.state()['providerTaskId']
        kind = context.state()['kind']
        attempts = 0
        while True:
            context.check()
            saved = context.state()
            if saved.get('outputUrl'):
                if saved.get('submissionState') != 'completed':
                    context.patch({'submissionState': 'completed'})
                return self.download_result(row, context, saved['outputUrl'], kind)
            try:
                percent, position = None, None
                if provider == 'vidu':
                    auth = 'Bearer ' if model.get('referenceFrames') or model.get('referenceOnly') else 'Token '
                    response = self.request('GET', VIDU + '/ent/v2/tasks/' + remote + '/creations', headers={'Authorization': auth + cfg['viduKey']}).json()
                    if response.get('id') is not None and str(response['id']) != remote:
                        raise ValueError('Провайдер вернул другую задачу.')
                    status = str(response.get('state', response.get('status', ''))).lower()
                    if status == 'success':
                        context.patch({'outputUrl': response['creations'][0]['url'], 'credits': response.get('credits'),
                                       'providerState': 'success', 'providerCheckedAt': now()})
                        continue
                    if status in ('failed', 'cancelled', 'canceled'):
                        resources = response.get('blocked_resources')
                        blocked_inputs = sorted({
                            resource['content_type'] for resource in resources
                            if isinstance(resource, dict) and resource.get('content_type') in ('text', 'image', 'audio', 'video')
                        }) if isinstance(resources, list) else []
                        context.patch({'providerTerminalError': True, 'providerState': status,
                                       'providerCheckedAt': now(), 'providerBlockedInputs': blocked_inputs})
                        raise ValueError('Vidu завершил задачу с ошибкой. ' + str(response.get('err_code', '')))
                elif provider == 'fal':
                    path = saved.get('falResponsePath') or '/'.join(model.get('nativeId', model['id']).split('/')[:2]) + '/requests/' + remote
                    base = FAL_QUEUE + path.lstrip('/')
                    response = self.request('GET', base + '/status', headers={'Authorization': 'Key ' + cfg['falKey']}).json()
                    status = response.get('status', '')
                    position = response.get('queue_position') if status == 'IN_QUEUE' else None
                    if status == 'COMPLETED':
                        output = self.request('GET', base, headers={'Authorization': 'Key ' + cfg['falKey']}).json()
                        if output.get('detail') or output.get('error'):
                            context.patch({'providerTerminalError': True})
                            raise ValueError(str(output.get('detail', output.get('error'))))
                        context.patch({'outputUrl': output[kind]['url'], 'providerCheckedAt': now(), 'providerState': status})
                        continue
                else:
                    response = self.runware_response(cfg['runwareKey'], remote, check=context.check)
                    if response.get('errors'):
                        context.patch({'providerTerminalError': True})
                        raise ValueError(str(response['errors']))
                    item = next((item for item in response.get('data', []) if item.get('taskUUID') == remote), {})
                    status = str(item.get('status') or 'awaiting_result').lower()
                    if item.get(kind + 'URL'):
                        context.patch({'outputUrl': item[kind + 'URL'], 'actualCost': item.get('cost'),
                                       'providerCheckedAt': now(), 'providerState': 'success'})
                        continue
                    if status in ('error', 'failed', 'cancelled'):
                        context.patch({'providerTerminalError': True, 'providerState': status, 'providerCheckedAt': now()})
                        raise ValueError('Runware сообщил об ошибке задания.')
                    percent = item.get('progress') if status == 'processing' else None
                context.patch({'providerState': status, 'providerCheckedAt': now(), 'phase': 'processing', 'error': None,
                               'providerPercent': percent if type(percent) in (int,float) and 0 <= percent <= 100 else None,
                               'queuePosition': position if type(position) is int and position >= 0 else None})
                attempts = 0
            except (httpx.TransportError, RuntimeError) as error:
                code = getattr(error, 'provider_status', 0)
                if code and code < 500 and code not in (404, 408, 425, 429):
                    context.patch({'providerTerminalError': True})
                    raise
                attempts += 1
                context.patch({'phase': 'waiting', 'error': 'Нет ответа провайдера. Повторный опрос той же задачи.'})
                if attempts >= 24:
                    raise RuntimeError('Провайдер временно недоступен. Возобновите получение по сохранённому ID.')
            context.sleep(8)

    def image_request(self, row, context, request, *, max_images=16, native_canvas=False):
        related = context.state().get('referenceJob')
        if related:
            previous = self.store.job(related, row['owner'])['value']
            if previous.get('status') != 'done' or not previous.get('output'):
                raise ValueError('Основной ракурс ещё не готов.' if row['value'].get('lookTarget') else
                                 'Начальный кадр не готов. Возобновите задание после его получения.')
            if row['value'].get('lookTarget'):
                request = request | {'images': [dict(media=ref(previous['output'])), *request.get('images', [])]}
            else:
                request = with_opening_frame(request, previous['output'])
        state = context.state()
        guide = state.get('spec', {}).get('continuityGuide')
        composition = state.get('frameComposition')
        if guide:
            from .frame_composition import include_observed_detail
            from .route_frames import appearance_references
            if composition and guide.get('detail'):
                composition = include_observed_detail(composition, guide['detail'])
            # Reserve one slot for the current composition in addition to its depth map.
            request = appearance_references(self, row, context, request, composition,
                                            min(max_images, request.get('smallObjectImageLimit', max_images)) - 1)
        images = request.get('images', [])
        if (source := request.get('geometrySource')) and composition:
            from PIL import ImageOps
            from .frame_composition import render_direction
            with Image.open(self.media.path(row['owner'], source)) as photo:
                size = ImageOps.exif_transpose(photo).size
            direction = render_direction(composition, size, request.get('aspectRatio'), native_canvas,
                                         trim=request.get('geometryViewport', False))
            if len(images) < min(max_images, request.get('smallObjectImageLimit', 0)):
                images = [*images, dict(media=source, compositionGuide=True)]
                direction += (f'\nImage {len(images)} is the entire original layout with subjects at their actual '
                              'screen scale. Match the visible shapes in place. Use the selected style for surfaces.')
            return dict(request, prompt=request['prompt'] + '\n' + direction, images=images,
                        frameComposition=composition, nativeGeometryCanvas=native_canvas)
        if (source := request.get('geometrySource')) and len(images) < min(max_images, request.get('smallObjectImageLimit', 0)):
            overview = request.get('objectOverview', False)
            sheet = self.media.frame_objects(row['owner'], source, overview=overview)
            if sheet:
                label = 'Detail' if overview else 'Subject'
                places = ' '.join(f'{label} {n}: center ({x:.1%}, {y:.1%}), width {w:.1%}, height {h:.1%}.'
                                  for n, (x, y, w, h) in enumerate(sheet[1], 1))
                if overview:
                    guide = (f'Image {len(images) + 1} shows a flat-colour overview of the original composition. '
                             'Read the people, creatures, props and architecture together in this overview. '
                             'Preserve the visible count, pose, scale and position of each figure, including '
                             'partly occluded figures. Keep foreground objects separate from the people behind them. '
                             'Use Image 1 for perspective and distance; rebuild all surfaces in the requested style. '
                             'Omit interface graphics, captions and neutral margins.')
                    if places:
                        guide += (' Below the overview are enlarged details from the same scene in reading order. '
                                  'A detail may show only part of one object; the overview determines its identity '
                                  'and how many complete subjects are present. Positions in the full frame: ' + places)
                else:
                    guide = (f'Image {len(images) + 1} contains enlarged cutouts of small subjects in Image 1, '
                             'in reading order. Each cutout identifies one subject. Use its silhouette, defining '
                             'features, pose and body colours to reconstruct the same subject in the requested style. '
                             'Its placement and size in the finished shot come from Image 1. Coordinates below are '
                             'relative to the full frame, from its top left. ' + places +
                             ' The neutral backdrop and reference layout are for identification only.')
                request = dict(request, images=[*images, dict(media=source, objectSheet=True)],
                               prompt=request['prompt'] + '\n' + guide)
        return request

    def frame_picture(self, owner, request, image):
        if crop := image.get('continuityCrop'):
            return crop
        reference = image['media']
        if reference == request.get('geometrySource'):
            if composition := request.get('frameComposition'):
                from .frame_composition import fit_guide, subject_guide
                guide = (subject_guide(self.media.path(owner, reference), composition) if image.get('compositionGuide')
                         else self.media.depth_picture(owner, reference, details=request.get('preserveSmallObjects', False)))
                return fit_guide(guide, composition if request.get('geometryViewport') else None,
                                 request.get('aspectRatio'), request['nativeGeometryCanvas'])
            if image.get('objectSheet'):
                return self.media.frame_objects(owner, reference, overview=request.get('objectOverview', False))[0]
            return self.media.depth_picture(owner, reference, details=request.get('preserveSmallObjects', False))
        return self.media.picture(owner, reference)

    def openai_image(self, row, context, cfg):
        owner = row['owner']
        state = context.state()
        request = self.image_request(row, context, state['request'], native_canvas=True)
        model_id = state.get('modelProfile', {}).get('nativeId', request['model'])
        context.patch({'phase': 'preparing'})
        header = {'Authorization': 'Bearer ' + cfg['openaiKey']}
        endpoint = (cfg.get('openaiBase') or 'https://api.openai.com/v1').rstrip('/')
        if not endpoint.startswith('https://'):
            raise ValueError('Адрес OpenAI должен использовать HTTPS.')
        images = request.get('images', [])
        portrait = request.get('aspectRatio') == '9:16'
        fields = {'model': model_id, 'prompt': request['prompt'], 'size': '1024x1536' if portrait else '1536x1024', 'quality': request.get('quality', cfg.get('imageQuality') or 'medium'), 'n': '1'}
        if request.get('frameComposition'):
            fields['prompt'] += '\nPreserve the registered reference layout through the center crop to the final film aspect ratio.'
        elif request.get('aspectRatio'):
            fields['prompt'] += f"\nCompose for a {request['aspectRatio']} film frame. Keep key subjects inside the central frame."
        if images:
            files = [('image[]', (f'reference-{index}.jpg', self.frame_picture(owner, request, image), 'image/jpeg')) for index, image in enumerate(images)]
            result = self.paid(row, context, 'POST', endpoint + '/images/edits', headers=header, data=fields, files=files)
        else:
            result = self.paid(row, context, 'POST', endpoint + '/images/generations', headers=header, json=fields | {'n': 1})
        item = result.get('data', [{}])[0]
        if item.get('b64_json') or item.get('url'):
            context.patch({'submissionState': 'completed', 'usage': result.get('usage')})
        path = self.media.temporary('.png')
        if item.get('b64_json'):
            path.write_bytes(base64.b64decode(item['b64_json']))
        elif item.get('url'):
            path = self.media.download(owner, item['url'], 'image', context.check)
        else:
            raise ValueError('OpenAI не вернул изображение.')
        from PIL import Image
        with Image.open(path) as image:
            image.verify()
        if request.get('aspectRatio'):
            from PIL import ImageOps
            with Image.open(path) as image:
                framed = ImageOps.fit(image, (864, 1536) if portrait else (1536, 864))
            framed.save(path, format='PNG')
        return {'image': self.media.save(owner, path, 'Опорный кадр.png', 'image/png')}

    def inspect_video_result(self, path, context):
        expected = context.state().get('expectedVideoSize')
        info = inspect(path, display_aspect=bool(expected))
        error = None
        if not info['hasVideo'] or not info['width'] or not info['height'] or not info['durationMs']:
            error = INVALID_VIDEO_RESULT
        elif expected:
            width, height = expected
            # Some providers round their native presets to encoder or model boundaries.
            if abs(info['displayAspect'] * height / width - 1) > .03:
                error = f"Провайдер вернул видео {info['width']}×{info['height']}. В запросе задан кадр {width}×{height}."
        if error:
            context.patch({'resultRejected': True})
            path.unlink(missing_ok=True)
            raise ValueError(error)
        return info

    def download_result(self, row, context, url, kind):
        context.patch({'phase': 'downloading'})
        path = self.media.download(row['owner'], url, kind, context.check)
        if kind == 'video':
            return self.video_result(row, context, path)
        if context.state()['request'].get('audioRole') == 'film-music':
            from .film_music import finish_recording
            try:
                return finish_recording(self.media, row, context, path)
            finally:
                path.unlink(missing_ok=True)
        request = context.state()['request']
        try:
            role = request.get('audioRole')
            if role in ('effects', 'effect', 'ambience', 'music'):
                from .media import check_generated_audio
                info = check_generated_audio(path, 'effect' if role == 'effects' else role, context)
            else:
                info = inspect(path)
            media = self.media.save(row['owner'], path, 'Сгенерированный звук.mp3', 'audio/mpeg', info)
        finally:
            path.unlink(missing_ok=True)
        return {'sound': {'role': request.get('audioRole', 'effects'), 'name': 'Сгенерированный звук', 'media': media,
                          'offsetMs': 0, 'muted': False, 'volume': 1, 'durationMs': info['durationMs']}}

    def video_result(self, row, context, path):
        state = context.state()
        info = self.inspect_video_result(path, context)
        original = path
        request = state['request']
        trim = {'max_extra_ms': 710} if state.get('provider') == 'runpod' else {}
        visible_ms = request.get('visibleDurationMs', request['durationMs'])
        if trim and (request.get('referenceVideo') or request.get('visibleDurationMs')):
            trim['snap_to_frame'] = True
            trim['max_extra_ms'] += max(0, request['durationMs'] - visible_ms)
        path, info, provider_ms = self.media.conform_video(
            row['owner'], path, info, visible_ms, context.check, **trim)
        if request.get('audio') is False and info['hasAudio']:
            info = self.media.remove_video_audio(path, context.check)
        if request.get('continuityMotion') and request.get('referenceVideo'):
            from .route_motion import guide_figures
            from .route_timing import align_route
            aligned = self.media.temporary('.mp4')
            timing = {}
            try:
                source = self.media.path(row['owner'], request['referenceVideo']['video'])
                figures = guide_figures(self.store, row['owner'], state)
                timing = align_route(path, info, source, request, figures, aligned, context.check)
            except InterruptedError:
                raise
            except (HTTPException, OSError, ValueError, RuntimeError) as error:
                context.patch({'routeTimingIssue': self.vault.redact(row['owner'], str(error))})
            finally:
                if not timing:
                    aligned.unlink(missing_ok=True)
            if timing:
                if path != original:
                    path.unlink(missing_ok=True)
                provider_ms = provider_ms or info['durationMs']
                path, info = aligned, inspect(aligned)
                context.patch(timing)
        if info['durationMs'] + 42 < request.get('minSpeechMs', 0):
            context.patch({'resultRejected': True, 'providerDurationMs': provider_ms or info['durationMs']})
            raise ValueError(SHORT_VIDEO_RESULT)
        profile = state.get('modelProfile', {}).get('params') or BY_ID.get(request['model'], {})
        if request.get('endOnly') and profile.get('endOnlyMode') == 'reference':
            unanchored = path
            try:
                path, info = self.media.anchor_ending(row['owner'], path, info, request['images'][0]['media'], context.check)
            finally:
                if not provider_ms or unanchored != original:
                    unanchored.unlink(missing_ok=True)
        if provider_ms:
            raw = self.media.save(row['owner'], original, 'Оригинал провайдера.mp4', 'video/mp4', {'durationMs': provider_ms})
            context.patch({'rawMedia': 'srv:' + raw['assetId'], 'providerDurationMs': provider_ms})
        poster = self.media.poster(row['owner'], path, check=context.check)
        media = self.media.save(row['owner'], path, 'Сгенерированное видео.mp4', 'video/mp4', info)
        return {'take': {'id': row['id'], 'name': 'Генерация ' + str(state.get('takeNumber', 1)), 'durationMs': info['durationMs'],
                         'poster': poster, 'video': media, 'hasAudio': info['hasAudio'], 'inputRevision': state['revision'],
                         'filename': 'Сгенерированное видео.mp4'}}

    def audio_body(self, request, provider):
        if provider == 'runware' and request['model'] == MIRELO_MODEL:
            return dict(taskType='audioInference', model=MIRELO_MODEL, positivePrompt=request['prompt'],
                        duration=audio_duration_ms(MIRELO_MODEL, request['durationMs']) / 1000, steps=request.get('effectSteps', 25),
                        outputType='URL', outputFormat='MP3', deliveryMethod='async', includeCost=True, numberResults=1)
        if provider == 'runware':
            if request['model'] == RUNWARE_SPEECH_MODEL:
                return dict(taskType='audioInference', model=RUNWARE_SPEECH_MODEL, deliveryMethod='async',
                            outputType='URL', outputFormat='MP3', includeCost=True, numberResults=1,
                            audioSettings=dict(bitrate=256, sampleRate=44100, channels=1),
                            speech=dict(text=request['prompt'], voice=request['voice']),
                            settings=dict(turbo=True, languageBoost=request['language']))
            speech = {'text': request['prompt'], 'voice': request.get('voice') or 'ryan'}
            if request.get('language'):
                speech['language'] = request['language']
            return {'taskType': 'audioInference', 'model': request['model'], 'speech': speech,
                    'deliveryMethod': 'async', 'outputType': 'URL', 'outputFormat': 'MP3', 'includeCost': True, 'numberResults': 1}
        if request['model'] == MUSIC_MODEL:
            return dict(prompt=request['prompt'], music_length_ms=request['durationMs'],
                        force_instrumental=True, output_format='mp3_48000_192')
        if request['model'] == AMBIENCE_MODEL:
            body = {'text': request['prompt'], 'duration_seconds': audio_duration_ms(AMBIENCE_MODEL, request['durationMs']) / 1000,
                    'prompt_influence': .3, 'output_format': 'mp3_44100_128'}
            if request.get('soundtrack'):
                body.update(loop=request['loop'], output_format='mp3_44100_192')
            body['prompt_influence'] = request.get('promptInfluence', .65 if request.get('designed') else .3)
            return body
        if request['model'] == ELEVEN_SPEECH_MODEL:
            return dict(text=request['prompt'], voice=request.get('voice') or 'Aria',
                        language_code=request.get('language') or 'ru', speed=request.get('speed', 1))
        voice = {'speed': request.get('speed', 1), 'vol': 1, 'pitch': 0}
        if request.get('voice'):
            voice['voice_id'] = request['voice']
        if request.get('emotion'):
            voice['emotion'] = request['emotion']
        return {'prompt': request['prompt'], 'voice_setting': voice, 'language_boost': request.get('language') or 'auto',
                'audio_setting': {'format': 'mp3', 'sample_rate': 44100, 'bitrate': 128000, 'channel': 1}, 'output_format': 'url'}

    def local_video(self, row, context):
        from .media import ffmpeg
        job = context.state()
        request = job['request']
        owner = row['owner']
        seconds = request['durationMs'] / 1000
        if request.get('source'):
            path = self.media.clip(owner, request['source'], request['resolution'], aspect_ratio=request.get('aspectRatio'), check=context.check)
        else:
            path = self.media.temporary('.mp4')
            frame = film_filter(*film_size(request['resolution'], request.get('aspectRatio')))
            ffmpeg(['-loop', '1', '-i', self.media.path(owner, request['images'][0]['media']), '-t', seconds,
                    '-vf', frame, '-r', '24', '-pix_fmt', 'yuv420p', '-c:v', 'libx264', '-preset', 'fast', '-movflags', '+faststart', path], check=context.check)
        info = inspect(path)
        poster = self.media.poster(owner, path, check=context.check)
        video = self.media.save(owner, path, 'Локальный аниматик.mp4', 'video/mp4', info)
        return {'take': {'id': row['id'], 'name': 'Локальный аниматик', 'durationMs': info['durationMs'], 'video': video, 'poster': poster, 'inputRevision': job['revision']}, 'actualCost': 0}

    def runpod_balance(self, group):
        keys = list(dict.fromkeys(item['key'] for item in group if connection_ready(item)))
        for index, key in enumerate(keys):
            try:
                return self.request('GET', 'https://api.runpod.io/v2/billing/balance',
                                    headers={'Authorization': 'Bearer ' + key}).json()
            except RuntimeError as error:
                if getattr(error, 'provider_status', 0) not in (401, 403) or index == len(keys) - 1:
                    raise

    def balances(self, owner):
        cfg = self.vault.read(owner)
        items = []
        for group in balance_groups(cfg['_studio']):
            connection = group[0]
            provider = connection['adapter']
            key = connection.get('key')
            item = balance_row(group)
            if item['configured']:
                try:
                    if provider == 'openai':
                        models = self.request('GET', (connection.get('imageBaseUrl') or connection['baseUrl']) + '/models',
                                              headers={'Authorization': 'Bearer ' + key}).json()
                        item['status'] = 'Доступен' if models.get('data') else 'Нет списка моделей'
                    elif provider == 'vidu':
                        response = self.request('GET', VIDU + '/ent/v2/credits', headers={'Authorization': 'Token ' + key}).json()
                        remains = response.get('remains', response.get('remaining_credits'))
                        item['remaining'] = sum(r['credit_remain'] for r in remains) if isinstance(remains, list) else remains
                    elif provider == 'fal':
                        value = self.request('GET', 'https://api.fal.ai/v1/account/billing?expand=credits', headers={'Authorization': 'Key ' + key}).json()
                        item['remaining'] = value.get('credits', {}).get('current_balance')
                    elif provider == 'runpod':
                        value = self.runpod_balance(group)
                        item['remaining'] = value['balanceAmount']
                        if value.get('billingMode') == 'POSTPAID':
                            item['status'] = 'Оплата по счёту'
                    else:
                        task_id = uid()
                        value = self.request('POST', RUNWARE, headers={'Authorization': 'Bearer ' + key}, json=[{'taskType': 'accountManagement', 'taskUUID': task_id, 'operation': 'getDetails'}]).json()
                        row = next((r for r in value.get('data', []) if r.get('taskUUID') == task_id), {})
                        balance = row.get('balance')
                        item['remaining'] = balance if isinstance(balance, (int, float)) else (balance or {}).get('amount')
                except Exception as error:
                    item['error'] = ('Для баланса нужен ключ Runpod с правом billing:read.'
                                     if provider == 'runpod' and getattr(error, 'provider_status', 0) == 403 else
                                     self.vault.redact(owner, str(error)))
            item['checkedAt'] = now()
            items.append(item)
        return items

    def comfy_video(self, row, context):
        from .media import ffmpeg
        runtime = self.store.config.runtime
        state = context.state()
        profile = state.get('modelProfile')
        connection = provider_for(self.vault.read(row['owner']), profile) if profile else None
        base = (connection['baseUrl'] if connection else runtime['comfyUrl']).rstrip('/')
        headers = {'Authorization': 'Bearer ' + connection['key']} if connection and connection.get('key') else {}
        request = state['request']
        remote = context.state().get('providerTaskId')
        if not remote:
            if context.state().get('submissionAttempted'):
                raise RuntimeError('Неизвестный исход локальной отправки. Укажите prompt_id из истории ComfyUI.')
            images = []
            aspect = request.get('aspectRatio')
            for index, image in enumerate(request.get('images', [])):
                picture = self.media.picture(row['owner'], image['media'], aspect)
                response = self.request('POST', base + '/upload/image', headers=headers, files={'image': (f'{row["id"]}-{index}.jpg', picture, 'image/jpeg')}, data={'type': 'input', 'overwrite': 'false'}).json()
                images.append((response.get('subfolder', '') + '/' + response['name']).lstrip('/'))
            width, height = (round(edge / 16) * 16 for edge in film_size(request['resolution'], aspect))
            bindings = {'$prompt': request['prompt'], '$start_image': images[0] if images else '', '$end_image': images[1] if len(images) > 1 else '',
                        '$width': width, '$height': height, '$frames': round(request['durationMs'] / 1000 * 24), '$fps': 24}
            def replace(value):
                if isinstance(value, str):
                    return bindings.get(value, value)
                if isinstance(value, dict):
                    return {key: replace(item) for key, item in value.items()}
                return [replace(item) for item in value] if isinstance(value, list) else value
            workflow = (connection or {}).get('workflow') or json.loads(Path(runtime['comfyWorkflow']).read_text(encoding='utf-8-sig'))
            workflow = replace(workflow)
            submission = {'submissionAttempted': True, 'phase': 'submitting'}
            if aspect:
                submission['expectedVideoSize'] = [width, height]
            context.patch(submission)
            response = self.request('POST', base + '/prompt', headers=headers, json={'client_id': row['id'], 'prompt': workflow}).json()
            remote = response.get('prompt_id')
            if not remote:
                raise ValueError('ComfyUI отклонил workflow. ' + str(response.get('node_errors', '')))
            context.patch({'providerTaskId': remote, 'submissionState': 'accepted'})
        while True:
            context.check()
            history = self.request('GET', base + '/history/' + remote, headers=headers).json().get(remote)
            if not history:
                context.sleep(2)
                continue
            outputs = [entry for node in history.get('outputs', {}).values() for key in ('gifs', 'videos', 'images') for entry in node.get(key, [])]
            result = next((entry for entry in outputs if Path(entry.get('filename', '')).suffix.lower() in ('.mp4', '.webm', '.mov')), None)
            if not result:
                raise ValueError('ComfyUI завершил workflow без видео. ' + str(history.get('status', {}).get('messages', ''))[-800:])
            response = self.request('GET', base + '/view', headers=headers, params={'filename': result['filename'], 'subfolder': result.get('subfolder', ''), 'type': 'output'}, timeout=180)
            raw = self.media.temporary(Path(result['filename']).suffix)
            target = self.media.temporary('.mp4')
            try:
                raw.write_bytes(response.content)
                ffmpeg(['-i', raw, '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-movflags', '+faststart', target], check=context.check)
            finally:
                raw.unlink(missing_ok=True)
            context.patch({'submissionState': 'completed'})
            info = self.inspect_video_result(target, context)
            poster = self.media.poster(row['owner'], target, check=context.check)
            video = self.media.save(row['owner'], target, 'Локальная генерация.mp4', 'video/mp4', info)
            return {'take': {'id': row['id'], 'name': 'ComfyUI', 'durationMs': info['durationMs'], 'video': video, 'poster': poster, 'inputRevision': context.state()['revision']}, 'actualCost': 0}
