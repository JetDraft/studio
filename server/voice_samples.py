"""Create draft recordings for character voices without changing the selected cast."""

from fastapi import HTTPException

from .espeech import duration_fits, has_reference as has_espeech_reference, input_body as espeech_input
from .inference import step_model
from .media import ffmpeg, inspect
from .model_catalog import model_ready, role_id, profile_for, profile_ready, snapshot_profile
from .runpod_speech import audio_step as runpod_audio_step, recording_file, speech_step as runpod_speech_step
from .store import blocks_generation, now
from .studio import key
from .voice_catalog import (RUNPOD_ESPEECH_MODEL, RUNPOD_MINIMAX_MODEL, RUNPOD_QWEN_MODEL, RUNWARE_SPEECH_MODEL,
                            RUNWARE_VOICE_DESCRIPTION_ERROR, RUNWARE_VOICE_DESCRIPTION_LIMIT,
                            RUNWARE_VOICE_DESCRIPTION_REJECTION, SPEECH_MODEL, SPEECH_MODELS, VOICES,
                            VOICE_DESIGN_LANGUAGES, VOICE_DESIGN_MODELS, VOICE_SAMPLE_DESCRIPTION_LIMIT,
                            VOICE_SAMPLE_TEXT_LIMIT)
from .voiceover import fal_step, runware_audio_step, runware_speech_step


def voice_design_model(settings):
    return role_id(settings, 'voice-design') or next(
        (model for model in DESIGN_MODELS if profile_ready(settings, model)), None)


PRESET_MODELS = (RUNWARE_SPEECH_MODEL, SPEECH_MODEL, RUNPOD_MINIMAX_MODEL)
DESIGN_MODELS = (*[model for model, _ in VOICE_DESIGN_MODELS.values()], RUNPOD_QWEN_MODEL)


def voice_sample_models(settings):
    document = settings['_studio']
    choices = []
    for entry in document['models'].values():
        template = entry['templateId']
        if template not in (*PRESET_MODELS, *DESIGN_MODELS, RUNPOD_ESPEECH_MODEL) or not model_ready(document, entry):
            continue
        provider = document['providers'][entry['providerId']]
        choices.append(dict(id=entry['id'], label=entry['label'], templateId=template, providerId=provider['id'],
                            provider=provider['adapter'], providerLabel=provider['label'], configured=True,
                            sampleMode=('reference' if template == RUNPOD_ESPEECH_MODEL else
                                        'preset' if template in PRESET_MODELS else 'design'),
                            descriptionLimit=description_limit(template)))
    return choices


def preset_model(settings):
    return role_id(settings, 'speech', matches=lambda model: model['templateId'] in PRESET_MODELS) or next(
        (model for model in PRESET_MODELS if profile_ready(settings, model)), None)


def description_limit(model):
    return RUNWARE_VOICE_DESCRIPTION_LIMIT if model == VOICE_DESIGN_MODELS['runware'][0] else VOICE_SAMPLE_DESCRIPTION_LIMIT


def voice_design_description_limit(settings):
    identifier = voice_design_model(settings)
    profile = profile_for(settings, identifier) or {}
    return description_limit(profile.get('templateId', identifier))


def plan_voice_sample(workspace, project, body, settings, audio_length):
    visual_id = body.get('visualId')
    actor = next((visual for visual in project['visuals'] if visual['id'] == visual_id), None)
    if not actor or actor['kind'] != 'Персонаж' or (actor.get('sharedFrom') and not actor.get('folderVisualId')):
        raise HTTPException(404, 'Откройте голос персонажа в его исходном проекте.')
    look_id = body.get('lookId')
    if look_id and not any(look['id'] == look_id for look in actor['looks']):
        raise HTTPException(404, 'Вариант персонажа не найден.')
    folder_visual_id = actor.get('folderVisualId')
    folder_id = project.get('folderId')
    def same_target(job):
        target = job.get('voiceSampleTarget') or {}
        return target.get('lookId') == look_id and (
            target.get('visualId') == visual_id and job['projectId'] == project['id'] or
            folder_visual_id and target.get('folderId') == folder_id and target.get('folderVisualId') == folder_visual_id)
    if any(same_target(job) and blocks_generation(job) for job in workspace['jobs']):
        raise HTTPException(409, 'У этого персонажа уже есть незавершённое задание на образец голоса.')
    language = body.get('targetLanguage')
    if not isinstance(language, str) or language not in VOICES:
        raise HTTPException(400, 'Выберите язык образца.')
    text = body.get('text')
    if not isinstance(text, str) or not 0 < len(text.strip()) <= VOICE_SAMPLE_TEXT_LIMIT:
        raise HTTPException(400, f'Введите текст образца до {VOICE_SAMPLE_TEXT_LIMIT} символов.')
    text = text.strip()
    preset, description = body.get('voicePreset'), body.get('description')
    target = dict(visualId=visual_id, language=language)
    if look_id:
        target['lookId'] = look_id
    if folder_visual_id:
        target.update(folderId=folder_id, folderVisualId=folder_visual_id)
    identifier = body.get('model') or (preset_model(settings) if preset is not None else voice_design_model(settings))
    if not isinstance(identifier, (str, type(None))):
        raise HTTPException(400, 'Выберите модель образца голоса.')
    if not identifier or not profile_ready(settings, identifier):
        raise HTTPException(409, 'Подключите модель для генерации образца голоса.')
    connection = snapshot_profile(settings, identifier)
    configured = profile_for(settings, identifier)
    model = configured['templateId'] if configured else identifier
    provider = connection['adapter'] if connection else ('runware' if model in (RUNWARE_SPEECH_MODEL, VOICE_DESIGN_MODELS['runware'][0]) else 'fal')
    if model not in (PRESET_MODELS if preset is not None else (*DESIGN_MODELS, RUNPOD_ESPEECH_MODEL)):
        raise HTTPException(400, 'Модель не поддерживает выбранный способ создания образца.')
    speed, pitch = body.get('speechSpeed', 1), body.get('voicePitch', 0)
    if type(speed) not in (int, float) or not .7 <= speed <= 1.2 or type(pitch) not in (int, float) or not -6 <= pitch <= 6:
        raise HTTPException(400, 'Проверьте темп и высоту голоса.')
    sample = None
    if model == RUNPOD_ESPEECH_MODEL:
        look = next((item for item in actor['looks'] if item['id'] == look_id), {})
        voice = look.get('voice') or actor.get('voice') or {}
        if not has_espeech_reference(voice, language):
            raise HTTPException(400, 'Сохраните русскую запись с точным текстом для пробы E-Speech.')
        if not duration_fits(audio_length(voice['sample']['url'])):
            raise HTTPException(400, 'Для E-Speech выберите запись от 1 до 15 секунд.')
        if description is not None:
            raise HTTPException(400, 'Для E-Speech укажите текст пробы и сохранённый аудиообразец.')
        sample, rate, description = voice['sample'], None, ''
        target['source'] = 'reference'
    elif preset is not None:
        if not isinstance(preset, str) or preset not in VOICES[language][1] or description is not None:
            raise HTTPException(400, 'Выберите пресет на языке образца.')
        if speed == 1 and pitch == 0:
            target['preset'] = preset
        _, rate = SPEECH_MODELS[model]
        description = ''
    else:
        if language not in VOICE_DESIGN_LANGUAGES:
            raise HTTPException(400, 'Для этого языка доступна проба готового пресета.')
        limit = description_limit(model)
        description = description.strip() if isinstance(description, str) else ''
        if provider == 'runware' and len(description) > limit:
            raise HTTPException(400, RUNWARE_VOICE_DESCRIPTION_ERROR)
        if not 0 < len(description) <= limit:
            raise HTTPException(400, f'Опишите голос в пределах {limit} символов.')
        rate = None if model == RUNPOD_QWEN_MODEL else VOICE_DESIGN_MODELS[provider][1]
    if connection:
        rate = connection['params'].get('per1000', rate)
    return dict(kind='voice-sample', projectId=project['id'], sceneId='', revision=0, provider=provider,
                name=actor['name'] + ' · образец голоса', voiceSampleTarget=target,
                **({'inferenceProfiles': {'voice-sample': connection}} if connection else {}),
                spec=dict(kind='audio', model=identifier, resolution=project['resolution'], seconds=0,
                          script=text, style=description, start='', end='', refs=[]),
                request=dict(model=model, text=text, description=description, language=language, preset=preset, speed=speed,
                             pitch=pitch, **({'sample': sample} if sample else {})),
                quote=dict(amount=round(len(text) * rate / 1000, 5) if rate is not None else None, unit='USD', estimated=True, model=model))


def generate_voice_sample(row, context, engine):
    state = context.state()
    request = state['request']
    owner, media = row['owner'], engine.media
    provider = state['provider']
    reply = None
    if not (url := state.get('voiceSampleResultUrl')):
        text, language, preset = request['text'], request['language'], request['preset']
        spoken_language = VOICES[language][0]
        step, model = 'voice-sample', request['model']
        endpoint = step_model(context, 'voice-sample', model)
        if provider == 'runware':
            if preset:
                reply = runware_speech_step(engine, row, context, step, text, preset, language)
            else:
                description = request['description']
                if not state.get('submissionAttempted') and len(description) > RUNWARE_VOICE_DESCRIPTION_LIMIT:
                    raise ValueError(RUNWARE_VOICE_DESCRIPTION_ERROR)
                body = dict(taskType='audioInference', model=endpoint, deliveryMethod='async', outputType='URL',
                            outputFormat='WAV', includeCost=True, numberResults=1, positivePrompt=description,
                            speech=dict(text=text, voice='design', language=spoken_language))
                try:
                    reply = runware_audio_step(engine, row, context, step, body)
                except (RuntimeError, ValueError) as error:
                    if RUNWARE_VOICE_DESCRIPTION_REJECTION in str(error):
                        context.patch(dict(providerTerminalError=True, providerState='failed', providerCheckedAt=now()))
                    raise
        elif model == RUNPOD_ESPEECH_MODEL:
            body = espeech_input(media, owner, context, request['sample'], text)
            reply = runpod_audio_step(engine, row, context, step, model, body)
        elif provider == 'runpod':
            reply = runpod_speech_step(engine, row, context, step, model, text, preset or '', language, '', 1,
                                       description=request['description'])
        else:
            body = (engine.audio_body(dict(model=model, prompt=text, voice=preset, language=spoken_language), 'fal')
                    if preset else dict(text=text, prompt=request['description'], language=spoken_language, max_new_tokens=1024))
            reply = fal_step(engine, row, context, step, endpoint, body)
        url = (reply.get('audio') or {}).get('url')
        if isinstance(url, str) and url:
            context.patch(dict(voiceSampleResultUrl=url, phase='downloading', progress='Скачиваем образец голоса'))
        elif not {'inlineMp3', 'inlineWav'} & (reply.get('audio') or {}).keys():
            context.patch(dict(providerTerminalError=True))
            raise ValueError('Провайдер завершил генерацию без аудиофайла.')

    raw = recording_file(media, owner, reply or {'audio': {'url': url}}, context.check)
    wave = media.temporary('.wav')
    try:
        pitch_ratio = 2 ** (request.get('pitch', 0) / 12)
        filters = f"aresample=24000,asetrate={round(24000 * pitch_ratio)},aresample=24000,atempo={1 / pitch_ratio},atempo={request.get('speed', 1)}"
        ffmpeg(['-i', raw, '-map', '0:a:0', '-vn', '-af', filters, '-ar', '24000', '-ac', '1', '-c:a', 'pcm_s16le', wave],
               check=context.check)
        info = inspect(wave)
        if not info['hasAudio'] or info['durationMs'] <= 0:
            raise ValueError('Провайдер вернул пустой образец голоса.')
        asset = media.save(owner, wave, state['name'] + '.wav', 'audio/wav', info)
    finally:
        raw.unlink(missing_ok=True)
        wave.unlink(missing_ok=True)
    costs = context.state().get('runwareSpeechCosts', {})
    return dict(voiceSample=key(asset), duration=info['durationMs'] / 1000,
                **({'actualCost': sum(costs.values())} if costs else {}))
