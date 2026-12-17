"""Plan the independent speech, atmosphere and lip-sync stages for a timeline."""

from textwrap import shorten

from fastapi import HTTPException

from .model_catalog import ACE_STEP, MIRELO_MODEL, builtin_models, profile_for, profile_ready, role_id, role_ready, runtime_models, snapshot_profile
from .providers import AMBIENCE_MODEL, AMBIENCE_PROMPT_LIMIT, audio_duration_ms, effect_options, quote, validate_request
from .store import blocks_generation
from .studio import fingerprint, signature
from .video_models import BY_ID
from .voice_sync import make_sync_job, on_camera_lines, sync_inputs
from .espeech import duration_fits, has_reference as has_espeech_reference
from .voice_catalog import (ESPEECH_REFERENCE_ROLE, ESPEECH_TEXT_LIMIT, MINIMAX_SPEECH_MODELS, REFERENCE_SPEECH_MODEL,
                            RUNPOD_QWEN_MODEL, SPEECH_MODEL, SPEECH_MODELS, speech_provider)
from .inference import step_model
from .voiceover import (QUOTED_LINE, runware_audio_step, actor_for, casting_ages, casting_hints, has_voice_inputs, recording_matches_cast,
                        same_speech_snapshot, saved_speech_matches, mounted_speech_inputs, scene_take, speech_language_issue,
                        saved_voice_recording, scripted_speech, synthesis_options, uses_voice_sample, voice_inputs_match, voice_job,
                        voice_reference_required, voice_reference_unavailable, voice_target)
from .voice_picture import generated_take


def soundtrack_settings(settings, body):
    overrides = {}
    for role, field in (('effects', 'effectsModel'), ('music', 'musicModel')):
        identifier = body.get(field)
        if identifier is None:
            continue
        profile = (profile_for(settings, identifier) or builtin_models().get(identifier)) if isinstance(identifier, str) else None
        if not profile or not profile_ready(settings, identifier):
            raise HTTPException(400, 'Выберите подключённую модель для этой дорожки.')
        if profile['params'].get('role') != role and not (role == 'music' and profile['templateId'] == ACE_STEP):
            raise HTTPException(400, 'Выберите подключённую модель для этой дорожки.')
        overrides[role] = identifier
    effect_options(body)
    document = settings.get('_studio')
    if overrides and document:
        return dict(settings, _studio=dict(document, assignments=document['assignments'] | overrides))
    return settings


def record_effect(engine, row, context, step, native, fal):
    endpoint = step_model(context, 'effects', AMBIENCE_MODEL)
    profile = context.state().get('stepProfile') or {}
    if profile.get('templateId') == MIRELO_MODEL:
        body = engine.audio_body(dict(native, model=MIRELO_MODEL), 'runware')
        body['model'] = endpoint
        return runware_audio_step(engine, row, context, step, body)
    return fal(engine, row, context, step, endpoint, engine.audio_body(dict(native, model=AMBIENCE_MODEL), 'fal'))


def ambience_inputs(project, scene):
    names = [v['name'] for v in project['visuals'] if v['kind'] in ('Фон', 'Реквизит')
             and v['id'] in scene['bindings']]
    return dict(scene=scene['name'], script=scene['script'], seconds=scene['seconds'], setting=names,
                audioReset=scene.get('audioReset', 0))


def ambience_inputs_match(project, scene, signature):
    inputs = ambience_inputs(project, scene)
    if fingerprint(inputs) == signature:
        return True
    seconds = inputs['seconds']
    # JavaScript serializes integral seconds without a decimal point.
    if seconds != int(seconds):
        return False
    equivalent = int(seconds) if isinstance(seconds, float) else float(seconds)
    return fingerprint(dict(inputs, seconds=equivalent)) == signature


def ambience_job(project, scene, settings, config, *, prompt_override='', replace_native_audio=True):
    data = ambience_inputs(project, scene)
    guidance = ('Quiet cinematic ambience and natural foley. No speech, singing or music. '
                'Any crowd murmur should be distant and indistinct. Scene: ')
    description = '. '.join(part for part in (data['scene'], ', '.join(data['setting']), data['script']) if part)
    prompt = prompt_override or guidance + shorten(description, width=AMBIENCE_PROMPT_LIMIT - len(guidance), placeholder='…')
    model_id = role_id(settings, 'effects', AMBIENCE_MODEL)
    profile = snapshot_profile(settings, model_id)
    duration_ms = audio_duration_ms((profile or {}).get('templateId', model_id), round(data['seconds'] * 1000))
    seconds = duration_ms / 1000
    native = dict(model=model_id, prompt=prompt, durationMs=duration_ms,
                  audioRole='effects', loop=data['seconds'] > seconds)
    take = scene_take(scene)
    if replace_native_audio and take and take.get('hasAudio') is not False:
        model = BY_ID.get(take.get('model'))
        if model and model['provider'] != 'local':
            native['replaceTakeAudio'] = dict(id=take['id'], muted=scene.get('muteTake', False))
    return dict(kind='audio', projectId=project['id'], sceneId=scene['id'], name=scene['name'] + ' · атмосфера',
                revision=scene['revision'], provider=profile['adapter'] if profile else 'fal', inputSignature=fingerprint(data),
                previousAudio=scene['mix']['ambience']['url'], audioReset=scene.get('audioReset', 0),
                **({'modelProfile': profile} if profile else {}),
                spec=dict(kind='audio', model=model_id, seconds=seconds,
                          resolution=project['resolution'], start='', end='', script=prompt, style='', refs=[]),
                request=dict(native, soundtrack=True), quote=quote('audio', native, settings, config.runtime))


def retry_audio_jobs(workspace, project, body, settings, config):
    ids = body.get('jobIds')
    if (not isinstance(ids, list) or not 1 <= len(ids) <= 2 or
            any(not isinstance(identifier, str) or not identifier for identifier in ids) or len(set(ids)) != len(ids)):
        raise HTTPException(400, 'Выберите упавшие задания озвучки или атмосферы.')
    scene = next((shot for shot in project['scenes'] if shot['id'] == body.get('sceneId')), None)
    if scene is None:
        raise HTTPException(404, 'Сцена не найдена.')
    latest, blocked = {}, set()
    for job in workspace['jobs']:
        if job['projectId'] != project['id'] or scene['id'] not in job.get('timelineScenes', {job.get('sceneId'): None}) or job['kind'] not in ('voiceover', 'audio'):
            continue
        latest.setdefault(job['kind'], job)
        if blocks_generation(job):
            blocked.add(job['kind'])
    by_id = {job['id']: job for job in latest.values()}
    jobs = []
    for identifier in ids:
        previous = by_id.get(identifier)
        if (not previous or previous['status'] != 'error' or previous['kind'] in blocked or
                previous.get('phase') == 'archived' or
                previous.get('timelineScenes', {}).get(scene['id'], previous['revision']) != scene['revision'] or
                (previous.get('providerTaskId') and previous.get('submissionState') != 'rejected' and
                 not previous.get('providerTerminalError'))):
            raise HTTPException(409, 'Состояние аудиозаданий изменилось. Проверьте дорожку сцены.')
        request = previous['request']
        if previous.get('timelineScenes'):
            from .timeline_audio import inputs_match
            current = inputs_match(project, request)
            if previous['kind'] == 'audio':
                if 'native' in request:
                    validate_request('audio', request['native'], settings, config.runtime)
        elif previous['kind'] == 'voiceover':
            current = voice_inputs_match(project, scene, previous)
        else:
            expected = previous['inputSignature']
            matches = (ambience_inputs_match(project, scene, expected) if request.get('soundtrack')
                       else signature(project, scene, 'audio') == expected)
            role = 'music' if previous['spec'].get('audioRole') == 'music' else 'ambience'
            current = (matches and
                       scene['mix'][role]['url'] == previous.get('previousAudio', '') and
                       scene.get('audioReset', 0) == previous.get('audioReset', 0))
            validate_request('audio', request, settings, config.runtime)
        if not current:
            raise HTTPException(409, 'Входы или микшер сцены изменились. Подготовьте новое аудиозадание.')
        fields = ('kind', 'projectId', 'sceneId', 'name', 'revision', 'provider', 'spec', 'request', 'inputSignature',
                  'previousAudio', 'audioReset', 'quote', 'voicePlans', 'voiceLines', 'voiceRetry', 'modelProfile', 'inferenceProfiles',
                  'timelineScenes', 'timelineSpeech', 'timelineRawSpeech', 'scoreSignature', 'soundCues', 'soundSources')
        retry = {field: previous[field] for field in fields if field in previous}
        retry.update({field: value for field, value in previous.items() if field.startswith('timelinePlan_')})
        if previous['kind'] == 'voiceover' and any(field in body for field in ('speechModel', 'speechProvider')):
            children = request.get('children') or [previous]
            native = children[0]['request']
            old = native.get('synthesis')
            if not old:
                raise HTTPException(409, 'Для смены провайдера подготовьте новое задание речи.')
            options = dict(body, speechSpeed=old['speed'], speechPause=old['pause'], speechEmotion=old['emotion'])
            synthesis = synthesis_options(options, native['target'], settings)
            model = synthesis['model']
            if model != old['model'] and not {model, old['model']}.issubset(MINIMAX_SPEECH_MODELS):
                raise HTTPException(409, 'Сохранённые записи можно перенести между провайдерами той же модели MiniMax.')
            provider = speech_provider(model)
            if not profile_ready(settings, synthesis.get('profileId', model)):
                raise HTTPException(409, 'Подключите выбранного провайдера речи.')
            retry['provider'] = provider
            if profile := snapshot_profile(settings, synthesis.get('profileId', model)):
                retry['inferenceProfiles'] = dict(retry.get('inferenceProfiles', {}), speech=profile)
            if 'children' in request:
                updated = [dict(child, provider=provider, request=dict(child['request'], synthesis=synthesis)) for child in children]
                retry['request'] = dict(request, children=updated)
                retry['inputSignature'] = fingerprint(retry['request'])
            else:
                retry['request'] = dict(request, synthesis=synthesis)
        children = retry['request'].get('children') or [retry]
        for child in children:
            native = child['request']
            synthesis = native.get('synthesis') or {}
            model = (synthesis.get('profileId') or synthesis.get('model') or
                     (SPEECH_MODEL if child['kind'] == 'voiceover' else native.get('model')))
            if model and not profile_ready(settings, model):
                raise HTTPException(409, 'Подключите модель сохранённого аудиозадания.')
        jobs.append(retry | {'retryOf': identifier})
    return jobs


def same_voice_inputs(previous, job, *, lines=None):
    if not (previous.get('request', {}).get('target') == job['request']['target'] and
            previous['request'].get('synthesis') == job['request'].get('synthesis') and
            abs(previous['spec']['seconds'] - job['spec']['seconds']) <= .01):
        return False
    if previous.get('inputSignature') == job['inputSignature']:
        return True
    inputs = job['request']['inputs']
    old = previous['request'].get('inputs')
    if not old:
        return False
    if job['request'].get('synthesis') and previous.get('inputSignature') and same_speech_snapshot(inputs, previous):
        return True
    if inputs['take'] is None and scripted_speech(inputs, soundtrack=True):
        old = dict(old, take=None)
    if old == inputs:
        return True
    if not lines:
        return False

    def without_voices(data):
        return dict(data, actors=[{key: value for key, value in actor.items() if key != 'voice'}
                                  for actor in data['actors']])

    if without_voices(old) != without_voices(inputs):
        return False
    for line in lines:
        before = (actor_for(old['actors'], line['character']) or {}).get('voice')
        after = (actor_for(inputs['actors'], line['character']) or {}).get('voice')
        if before != after and not (after and after.get('language') == line['language']
                                    and after.get('preset') == line['voice'] and not line.get('voiceModel')):
            return False
    return True


def speech_quote(job, settings, audio_length):
    request = job['request']
    data, model = request['inputs'], request['synthesis']['model']
    cues = [cue for cue in (data['dialogue'] or {}).get('cues', []) if cue['kind'] == 'speech']
    rate = request['synthesis'].get('per1000', SPEECH_MODELS[model][1])
    reference = profile_for(settings, role_id(settings, 'voice-reference', REFERENCE_SPEECH_MODEL)) or {}
    sample_rate = reference.get('params', {}).get('per1000', .025)
    russian_reference = role_ready(settings, ESPEECH_REFERENCE_ROLE)
    total = None
    if cues:
        total = 0
        for cue in cues:
            actor = actor_for(data['actors'], cue.get('character', '')) or {}
            voice = actor.get('voice') or {}
            language = (cue.get('language') or data['dialogue'].get('language')) if request['target'] == 'original' else request['target']
            sample = uses_voice_sample(voice, language)
            if (sample and russian_reference and has_espeech_reference(voice, language)
                    and len(cue['text'].strip()) <= ESPEECH_TEXT_LIMIT and audio_length is not None
                    and duration_fits(audio_length(voice['sample']['url']))):
                total = None
                break
            line_rate = sample_rate if sample else rate
            if line_rate is None:
                total = None
                break
            total += len(cue['text'].strip()) * line_rate
    else:
        by_sample = voice_reference_required(request, job['spec']['seconds'])
        if not by_sample and rate is not None:
            total = rate * sum(len(match[1:-1].strip()) for match in QUOTED_LINE.findall(data['script']))
    note = 'Оценка синтеза по символам исходных реплик'
    if total is None and rate is None:
        note = ('Runpod тарифицирует время работы GPU' if model == RUNPOD_QWEN_MODEL else
                'Runpod рассчитывает стоимость по длительности готовой речи')
    return dict(amount=round(total / 1000, 5) if total else None, unit='USD',
                model=request['synthesis'].get('profileId', model), estimated=True, note=note)


def plan_audio_first(workspace, project, body, settings, config, scenes, target, audio_length=None):
    speech, ambience = body.get('speech', True), body.get('ambience', True)
    source = body.get('speechSource', 'dialogue')
    character = body.get('speechCharacter', '')
    mounted = source == 'mounted'
    replace_voice, replace_ambience = body.get('replaceVoice', False), body.get('replaceAmbience', False)
    prompt = body.get('ambiencePrompt', '')
    if (any(type(value) is not bool for value in (speech, ambience, replace_voice, replace_ambience)) or
            not isinstance(prompt, str) or len(prompt) > AMBIENCE_PROMPT_LIMIT or (prompt and len(scenes) != 1)):
        raise HTTPException(400, 'Проверьте настройки звука. Описание атмосферы одной сцены вмещает до 450 символов.')
    if speech:
        if source not in ('dialogue', 'mounted') or not isinstance(character, str):
            raise HTTPException(400, 'Выберите источник речи и персонажа.')
        inputs_for_language = [mounted_speech_inputs(project, scene, character) for scene in scenes] if mounted else scenes
        synthesis = synthesis_options(body, target, settings, scenes=inputs_for_language)
    history = {}
    for job in workspace['jobs']:
        if job['projectId'] == project['id'] and job['kind'] in ('voiceover', 'audio'):
            for scene_id in job.get('timelineScenes', {job['sceneId']: job['revision']}):
                history.setdefault(scene_id, []).append(job)
    rows, jobs = [], []
    hints = casting_hints(project) if speech else {}
    ages = casting_ages(project) if speech else {}
    for scene in scenes:
        snapshot = dict(sceneId=scene['id'], name=scene['name'], seconds=scene['seconds'])
        previous = history.get(scene['id'], [])
        active = {job['kind'] for job in previous if blocks_generation(job)}
        if speech:
            job = voice_job(project, scene, target, soundtrack=True, synthesis=synthesis, mounted=mounted, character=character,
                            local_cast=not role_ready(settings, 'voice-director'))
            layer = scene['mix']['voice']
            voice = scene.get('voiceover') or {}
            assigned = bool(layer['url'] and layer['url'] == voice.get('track') and voice.get('lines'))
            new_language = assigned and target != 'original' and any(line['language'] != target for line in voice['lines'])
            inputs = job['request']['inputs']
            current = (assigned and (not voice.get('synthesis') or saved_speech_matches(inputs, voice, previous)) and
                       recording_matches_cast(voice, inputs, hints, ages))
            reason = ''
            if 'voiceover' in active:
                reason = 'Озвучка уже в очереди'
            elif mounted and not layer['url']:
                reason = 'В монтаже пока нет дорожки речи'
            elif mounted and not assigned and not runtime_models(settings.get('_studio'), config.runtime)['transcription']:
                reason = 'Для загруженной дорожки подключите распознавание речи'
            elif not mounted and not replace_voice and layer['url'] and not assigned:
                reason = 'Загруженная запись'
            elif not mounted and not replace_voice and not new_language and current:
                reason = 'Озвучка готова'
            elif not mounted and not has_voice_inputs(inputs):
                reason = 'Нет реплик для озвучки'
            elif not mounted and not replace_voice and any(entry.get('voiceSilent') and same_voice_inputs(entry, job) for entry in previous):
                reason = 'В сценарии не найдены реплики'
            elif not profile_ready(settings, synthesis.get('profileId', synthesis['model'])):
                reason = 'Подключите выбранную модель речи'
            elif (not job['request'].get('localDialogue') and not (mounted and not assigned and inputs['mountedTrack']['character'] and target == 'original')
                  and not role_ready(settings, 'voice-director')):
                reason = 'Подключите модель разбора реплик'
            elif voice_reference_unavailable(settings, job['request'], job['spec']['seconds'], audio_length):
                reason = 'Подключите модель озвучки по образцу'
            else:
                reason = speech_language_issue(synthesis['model'], target, inputs)
            price = None
            if not reason:
                job['quote'] = price = speech_quote(job, settings, audio_length)
                jobs.append(job)
            rows.append(dict(snapshot, stage='voice', reason=reason, quote=price,
                             modelId=synthesis.get('profileId', synthesis['model']),
                             voiceSeconds=voice['seconds'] if assigned else None))
        if ambience:
            reason = ''
            if 'audio' in active:
                reason = 'Атмосфера уже в очереди'
            elif scene['mix']['ambience']['url'] and not replace_ambience:
                reason = 'Атмосфера готова'
            elif not (prompt.strip() or scene['script'].strip() or scene.get('source') or ambience_inputs(project, scene)['setting']):
                reason = 'Нужно описание атмосферы или сцены'
            elif not role_ready(settings, 'effects', AMBIENCE_MODEL):
                reason = 'Подключите модель звуковых эффектов'
            price = None
            if not reason:
                job = ambience_job(project, scene, settings, config, prompt_override=prompt.strip(), replace_native_audio=False)
                job['request'].update({k: body[k] for k in ('promptInfluence', 'effectSteps') if k in body})
                jobs.append(job)
                price = job['quote']
            rows.append(dict(snapshot, stage='ambience', reason=reason, quote=price, modelId=role_id(settings, 'effects', AMBIENCE_MODEL)))
    return rows, jobs


def audio_version_role(project, scene, job):
    roles = {'voiceover': 'voice', 'audio': 'ambience'}
    role = 'music' if job['kind'] == 'audio' and job['spec'].get('audioRole') == 'music' else roles.get(job['kind'])
    track = job.get('output')
    if (not role or job['projectId'] != project['id'] or job.get('sceneId') != scene['id'] or
            job['status'] not in ('done', 'stale') or not track or job.get('audioVersionDeletedAt')):
        raise HTTPException(404, 'Версия аудио этой сцены не найдена.')
    return role


def select_audio_version(project, scene, job, audio_length, previous):
    role = audio_version_role(project, scene, job)
    track = job['output']
    layer = scene['mix'][role]
    if layer['url'] == track:
        return False
    if layer['url'] != previous:
        raise HTTPException(409, 'Дорожка уже изменилась. Выберите версию ещё раз.')
    seconds = audio_length(track)
    if not seconds:
        raise HTTPException(404, 'Файл выбранной версии недоступен.')
    if role == 'voice':
        if recording := saved_voice_recording(job, job.get('duration') or seconds):
            scene['voiceover'] = recording
        else:
            scene.pop('voiceover', None)
        layer.pop('approvedInput', None)
    layer.update(url=track, offset=job.get('audioOffset', 0), name={'voice': 'Озвучка сцены', 'ambience': 'Атмосфера сцены', 'music': 'Музыка сцены'}[role])
    return True


def clear_audio_layer(scene, role):
    layer = scene['mix'][role]
    if role == 'voice':
        scene.pop('voiceover', None)
    layer.update(url='', name='', offset=0)
    layer.pop('approvedInput', None)
    scene['revision'] += 1


def remove_audio_version(project, scene, job, previous):
    role = audio_version_role(project, scene, job)
    layer = scene['mix'][role]
    if layer['url'] != previous:
        raise HTTPException(409, 'Дорожка изменилась. Проверьте версию перед удалением.')
    if layer['url'] == job['output']:
        clear_audio_layer(scene, role)


def plan_soundtrack(workspace, project, body, settings, config, audio_length):
    if ('speechFirst' not in body and 'lipSync' not in body and
            project.get('workMode')):
        body = dict(body, speechFirst=True, timelineAudio=body.get('timelineAudio', 'sceneIds' not in body))
    if body.get('speechFirst') is not True and (not role_ready(settings, 'voice-director') or not profile_ready(settings, SPEECH_MODEL)):
        raise HTTPException(409, 'Для озвучки подключите fal.ai в настройках студии.')
    target = voice_target(body.get('targetLanguage', 'original')) if body.get('speech', True) else 'original'
    selected = body.get('sceneIds')
    scene_ids = {s['id'] for s in project['scenes']}
    if selected is not None and (not isinstance(selected, list) or any(
            not isinstance(i, str) or i not in scene_ids for i in selected)):
        raise HTTPException(409, 'Состав сцен изменился.')
    if body.get('speechFirst') is True:
        scenes = [scene for scene in project['scenes'] if selected is None or scene['id'] in selected]
        ambience = body.get('ambience', not project.get('dubOf'))
        music = body.get('music', 'ambience' not in body and not (project.get('dubOf') or project.get('musicBed')))
        if type(ambience) is not bool or type(music) is not bool:
            raise HTTPException(400, 'Проверьте настройки звука.')
        prompt = body.get('ambiencePrompt', '')
        if not isinstance(prompt, str) or len(prompt) > AMBIENCE_PROMPT_LIMIT:
            raise HTTPException(400, 'Описание атмосферы вмещает до 450 символов.')
        designed = music or (ambience and not prompt.strip())
        voice_body = dict(body, ambience=False, ambiencePrompt='') if designed else dict(body, ambience=ambience)
        if body.get('timelineAudio') is True and selected is None and not (body.get('speech', True) and body.get('speechSource') == 'mounted'):
            from .timeline_audio import plan_timeline_audio
            rows, jobs = plan_timeline_audio(workspace, project, voice_body, settings, config, target, audio_length)
        else:
            rows, jobs = plan_audio_first(workspace, project, voice_body, settings, config, scenes, target, audio_length)
        if designed:
            from .sound_design import plan_beds
            beds, recordings = plan_beds(workspace, project, scenes, body, settings, config, ambience=ambience, music=music)
            rows.extend(beds)
            jobs.extend(recordings)
        return rows, jobs
    ambience = body.get('ambience', True)
    lip_sync = body.get('lipSync', True)
    replace_voice = body.get('replaceVoice', False)
    if any(type(value) is not bool for value in (ambience, lip_sync, replace_voice)):
        raise HTTPException(400, 'Проверьте настройки озвучки.')

    rows, jobs = [], []
    history = {}
    for job in workspace['jobs']:
        if job['projectId'] == project['id']:
            for scene_id in job.get('timelineScenes', {job.get('sceneId'): None}):
                history.setdefault(scene_id, []).append(job)
    for scene in project['scenes']:
        scene_id = scene['id']
        if selected is not None and scene_id not in selected:
            continue
        snapshot = dict(sceneId=scene_id, name=scene['name'], seconds=scene['seconds'])
        scene_jobs = history.get(scene_id, [])
        active = [job for job in scene_jobs if blocks_generation(job)]
        candidate = voice_job(project, scene, target, soundtrack=True)
        data = candidate['request']['inputs']
        dialogue = data['dialogue'] or {}
        has_material = bool(scene['script'].strip() or data['source'] or data['take'] or dialogue.get('cues'))
        has_speech = has_voice_inputs(data)
        voice = scene.get('voiceover') or {}
        layer = scene['mix']['voice']
        assigned = bool(layer['url'] and layer['url'] == voice.get('track') and voice.get('lines'))
        ready = assigned and not layer['muted'] and bool(layer['gain'])
        # Older paired jobs could leave an empty voiceover and the previous mixer track after an overlong line.
        failed_pair = bool(lip_sync and data.get('picture') is not None and voice.get('lines') and not voice.get('track') and any(
            j['kind'] == 'voiceover' and j['status'] == 'done' and not j.get('output') and
            j['request'].get('waitForPictureSync') and not j['request'].get('fitPicture') and
            j['request'].get('previousTrack') == layer['url'] and j.get('voiceLines') == voice['lines'] and
            same_voice_inputs(j, candidate) for j in scene_jobs))
        waiting = next((job for job in active if job['kind'] == 'voiceover'), None)
        prepared = next((j for j in scene_jobs if j['kind'] == 'voiceover' and j['status'] == 'done' and
                         j.get('pendingVoice') and same_voice_inputs(j, candidate, lines=j['pendingVoice']['lines']) and
                         voice_inputs_match(project, scene, j)), None) if lip_sync and not replace_voice else None
        source_job = None
        queue_voice = False
        if waiting:
            voice_reason = 'Озвучка уже в очереди'
            if waiting['status'] in ('queued', 'running') and same_voice_inputs(waiting, candidate):
                source_job = waiting['id']
        elif not has_speech:
            voice_reason = 'Нет реплик для озвучки'
        elif prepared:
            source_job = prepared['id']
            voice_reason = 'Озвучка готова для синхронизации'
        elif not replace_voice and layer['url'] and not assigned and not failed_pair:
            voice_reason = 'Сохранена записанная вручную дорожка'
        elif not replace_voice and assigned and voice['target'] == target and any(
                j['kind'] == 'voiceover' and j['status'] == 'done' and j.get('output') == layer['url'] and
                same_voice_inputs(j, candidate, lines=voice['lines']) for j in scene_jobs):
            voice_reason = 'Готовая озвучка из микшера' if ready else 'Озвучка выключена в микшере'
        elif not replace_voice and any(j['kind'] == 'voiceover' and j['status'] == 'done' and j.get('voiceSilent') and
                                       same_voice_inputs(j, candidate) for j in scene_jobs):
            voice_reason = 'Реплики не найдены'
        elif (not replace_voice and not failed_pair and voice.get('target') == target and voice.get('lines') and not voice.get('track') and
              any(j['kind'] == 'voiceover' and j['status'] == 'done' and not j.get('output') and not j.get('voiceSilent') and
                  same_voice_inputs(j, candidate) for j in scene_jobs)):
            voice_reason = 'Проверьте длинные реплики в микшере'
        else:
            jobs.append(candidate)
            queue_voice = True
            voice_reason = ''
        rows.append(dict(snapshot, stage='voice', reason=voice_reason))

        if ambience:
            if scene['mix']['ambience']['url']:
                reason = 'Фон уже есть в микшере'
            elif any(j['kind'] == 'audio' for j in active):
                reason = 'Фоновый звук уже в очереди'
            elif not (has_material or ambience_inputs(project, scene)['setting']):
                reason = 'Нужно описание сцены'
            else:
                job = ambience_job(project, scene, settings, config)
                jobs.append(job)
                reason = ''
            rows.append(dict(snapshot, stage='ambience', reason=reason))

        if lip_sync:
            data = sync_inputs(scene, soundtrack=True)
            visible_voice = ready and on_camera_lines(voice) if voice_reason == 'Готовая озвучка из микшера' else []
            pending = queue_voice or source_job is not None
            take = scene_take(scene)
            if any(j['kind'] == 'video' for j in active):
                reason = 'Для сцены уже есть видеозадание'
            elif not data['take']:
                reason = 'Нужно готовое видео'
            elif not (pending or visible_voice):
                reason = 'Нужны реплики в кадре'
            elif (not pending and take and take.get('syncedVoice') == data['track'] and
                  (take.get('syncChecked') or take.get('audioDriven') or not generated_take(data['take'], scene.get('source')))):
                reason = 'Губы уже синхронизированы'
            else:
                job = make_sync_job(project, scene, data, 0, soundtrack=True)
                if queue_voice:
                    job['request']['waitForBatchVoice'] = True
                    if job['request'].get('pictureSync'):
                        candidate['request']['waitForPictureSync'] = True
                if source_job:
                    job['request']['voiceJob'] = source_job
                    job['dependsOn'] = [source_job]
                jobs.append(job)
                reason = ''
            rows.append(dict(snapshot, stage='sync', reason=reason, afterVoice=bool(not reason and pending)))
    return rows, jobs
