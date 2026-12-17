"""Transactional planning for one scene or a whole timeline."""
import json
import math
import uuid
from copy import deepcopy
from functools import cache

from fastapi import Depends, HTTPException, Request

from .media import Media, inspect
from .model_catalog import SERVICE_IDS, capture_job_profiles, model_enabled, profile_for, role_id, runtime_models, snapshot_profile
from .providers import AMBIENCE_MODEL, audio_duration_ms, effect_options, quote, registry, validate_request, video_output_seconds
from .frame_review import check_character_opening, frame_slots as ordered_frame_slots
from .production_views import ContinuityView, MotionStatus
from .speech_languages import language_mode
from .shot_prompt import check_delivery
from .store import abandon_submission, blocks_generation, event, find_scene, now, public_job, uid, unconfirmed_submission
from .studio import (VISUAL_KINDS, fingerprint, key_for, native_request, pending_signature,
                     picked_images, plan_spec, ref, selected_key, shot_directions, signature, style_image, style_image_direction, style_text,
                     video_reference_inputs, visual_label, with_opening_frame)
from .video_models import (DEFAULT_WORK_MODE, RUNPOD_H3_TEMPLATES, WORK_MODES, accepts_text_without_frames, choose_project_video_model,
                           project_video_model, required_frames, selection_limit, video_audio_choice, video_model_for_resolution,
                           video_resolution, work_input)
from .video_preflight import (clip_input, duration_limit, generation_input_snapshot, reference_clip,
                              source_seconds, suggested_cut, video_voice, visual_delivery)
from .voice_sync import sync_job
from .voiceover import voice_jobs
from .voice_samples import plan_voice_sample
from .soundtrack import plan_soundtrack, retry_audio_jobs, select_audio_version


LOOK_GUIDANCE = {
    'Персонаж': (
        'Create one landscape character reference sheet on a seamless pure white background. '
        'Show the same character standing in a neutral pose in exactly three side-by-side views '
        '(front, three-quarter, and side profile). Keep the same face, hair, build, clothing, and shoes in every view. '
        'Show each figure in full from head to toe, with matching scale and space between views. '
        'Use any source image for identity and wardrobe. Disregard its pose and framing. '
        'Exclude other people, handheld objects, scenery, text, and panel borders.'
    ),
    'Фон': (
        'Create a single clean location plate. Preserve the architecture, landscape, lighting, and furnishings '
        'that define the setting. Remove all people, animals, and unrelated objects or clutter. '
        'Show the empty location as one continuous image without text, overlays, or panels.'
    ),
    'Реквизит': (
        'Show exactly one complete instance of the named prop, centered on a seamless pure white background. '
        'Preserve its shape, materials, colors, and details. Keep the entire object in frame. '
        'Exclude hands, people, supporting objects, scenery, text, and overlays.'
    ),
}


def project_in(workspace, project_id):
    p = next((v for v in workspace['projects'] if v['id'] == project_id), None)
    if not p:
        raise HTTPException(404, 'Проект не найден.')
    return p


def new_project_video(request, preferred, settings, config):
    mode, work_mode, model_id = request['mode'], request.get('workMode'), request.get('videoModel')
    catalog = registry(settings, config.runtime, choices=model_id is None)['video']
    if request.get('reshoot') is not None:
        work_mode = 'photo-prompt'
        catalog = [model for model in catalog if model.get('templateId', model['id']) in RUNPOD_H3_TEMPLATES]
    if work_mode is not None and (not isinstance(work_mode, str) or work_mode not in WORK_MODES):
        raise HTTPException(422, 'Выберите режим работы проекта.')
    if work_mode is None and not config.manual_only:
        work_mode = DEFAULT_WORK_MODE
        # Earlier clients could choose a model without sending a work mode.
        legacy = next((model for model in catalog if model['id'] == model_id), None)
        if legacy and work_mode not in legacy['workModes']:
            work_mode = next(iter(legacy['workModes']), work_mode)
    if model_id is not None and not project_video_model(model_id, mode, work_mode, catalog):
        raise HTTPException(422, 'Выберите видеомодель, подходящую для проекта.')
    if model_id is None and work_mode and not config.manual_only:
        model = choose_project_video_model(catalog, mode, work_mode, role_id(settings, 'video-default', preferred))
        model_id = model['id'] if model else None
    return {key: value for key, value in (('workMode', work_mode), ('videoModel', model_id)) if value is not None}


def project_video_job(workspace, project, body, settings, config):
    if (body.get('kind') != 'video' or body.get('operation') == 'voiceover-sync'
            or not (work_mode := project.get('workMode'))):
        return body
    model_id = body.get('model')
    catalog = registry(settings, config.runtime, choices=model_id is None and 'inputMode' not in body)['video']
    if 'reshoot' in project:
        catalog = [model for model in catalog if model.get('templateId', model['id']) in RUNPOD_H3_TEMPLATES]
    if model_id is None:
        model = project_video_model(project.get('videoModel'), project['mode'], work_mode, catalog)
        if model is None:
            preferred = role_id(settings, 'video-default', workspace['prefs'].get('model'))
            model = choose_project_video_model(catalog, project['mode'], work_mode, preferred)
    else:
        model = project_video_model(model_id, project['mode'], work_mode, catalog)
    if model is None:
        raise HTTPException(400, 'Выберите видеомодель и вход для текущего режима работы проекта.')
    return dict(body, model=model['id'], inputMode=body.get('inputMode', work_input(work_mode, model)))


def ready_frame(scene, side):
    return bool(selected_key(scene, side))


def reshoot_take(scene, resolution, *, model=None):
    return next((take for take in scene['takes'] if take['id'] == scene['takeId'] and
                 take.get('reshootResolution') == resolution and take.get('reshootRevision') == scene['revision']
                 and (not model or take['model'] == model)), None)


def pending_frame(project, scene, history, side):
    expected = {details: signature(project, scene, 'image', side, visual_details=details) for details in (False, True)}
    return next((job for job in history if job['kind'] == 'image' and job['status'] in ('running', 'queued')
                 and job['spec'].get('slot') == side and job.get('inputSignature') == expected[job.get('includesVisualDetails', False)]), None)


def plan_token(rows, jobs):
    fields = ('kind', 'projectId', 'sceneId', 'inputSignature', 'request', 'lookTarget', 'spec', 'quote',
              'firstReferenceSignature', 'referenceJob', 'frameJobs', 'voiceSignature', 'generationInputSignature', 'retryOf',
              'voiceSampleTarget', 'folderSoundTarget', 'modelProfile', 'inferenceProfiles', 'continuityReferences')
    snapshots = [{key: job[key] for key in fields if key in job} for job in jobs]
    return fingerprint([rows, snapshots])


def duration_for(model, seconds, *, cover=False):
    if model.get('durations'):
        if cover:
            return next((n for n in sorted(model['durations']) if n >= seconds), max(model['durations']))
        return min(model['durations'], key=lambda n: abs(n - seconds))
    value = math.ceil(seconds - .00001) if model.get('integerSeconds') else seconds
    return max(model.get('minSeconds', .1), min(model.get('maxSeconds', 86400), value))


def image_model(catalog, requested, preferences=()):
    connected = {model['id']: model for model in catalog if model['configured']}
    if requested:
        return connected.get(requested) if isinstance(requested, str) else None
    return next((connected[model_id] for model_id in preferences if model_id in connected), next(iter(connected.values()), None))


def frame_retry(workspace, project, body):
    retry_id = body.get('retryJobId')
    if retry_id is None:
        return None
    if body.get('kind') != 'image' or body.get('operation') != 'single':
        raise HTTPException(400, 'Повтор доступен для одного опорного кадра.')
    job = next((entry for entry in workspace['jobs'] if entry['id'] == retry_id), None)
    if (not job or job['projectId'] != project['id'] or job['kind'] != 'image' or job.get('lookTarget') or
            [job['sceneId']] != body.get('sceneIds') or (job['spec'].get('slot') or 'first') != body.get('slot', 'first') or
            not unconfirmed_submission(job)):
        raise HTTPException(409, 'Статус предыдущей отправки изменился. Откройте кадр заново.')
    return job


def target_scene_ids(project, body):
    selected = body.get('sceneIds')
    if selected is None:
        return None
    known = {scene['id'] for scene in project['scenes']}
    if not isinstance(selected, list) or any(not isinstance(item, str) or item not in known for item in selected):
        raise HTTPException(409, 'Состав сцен изменился.')
    return set(selected)


def plan(w, p, body, settings, config, *, retry_job=None, audio_length=lambda _: 0):
    kind = body.get('kind')
    if kind == 'voiceover' and body.get('operation') == 'batch':
        return plan_soundtrack(w, p, body, settings, config, audio_length)
    if kind not in ('image', 'video', 'audio'):
        raise HTTPException(400, 'Выберите тип генерации.')
    catalog = registry(settings, config.runtime)[kind]
    model = (image_model(catalog, body.get('model'), (w.get('prefs', {}).get('imageModel'), settings.get('imageModel'))) if kind == 'image'
             else next((m for m in catalog if m['id'] == body.get('model') and m['configured']), None))
    if not model:
        raise HTTPException(400, 'Подключите выбранную модель в настройках.')
    work_mode = p.get('workMode') if kind == 'video' else None
    input_mode = body.get('inputMode', work_input(work_mode, model) if work_mode else 'frames')
    if work_mode and (work_mode not in model['workModes'] or input_mode != work_input(work_mode, model)):
        raise HTTPException(400, 'Выберите видеомодель и вход для текущего режима работы проекта.')
    if kind == 'video' and input_mode not in ('frames', 'video', 'audio', 'voice', 'reference'):
        raise HTTPException(400, 'Неизвестный тип входа видеомодели.')
    if kind == 'video' and 'resolution' in body and body['resolution'] not in model['resolutions']:
        raise HTTPException(400, 'Модель не поддерживает это разрешение.')
    output_resolution = None
    if kind == 'video':
        output_resolution = body.get('resolution') or video_resolution(model, p['resolution'])
        model = video_model_for_resolution(model, output_resolution)
    allows_no_frames = kind == 'video' and accepts_text_without_frames(model, input_mode)
    allows_frame_only = work_mode in ('photo-prompt', 'photo-audio-prompt')
    selected = target_scene_ids(p, body)
    scenes = [s for s in p['scenes'] if selected is None or s['id'] in selected]
    reshoot = p.get('reshoot') if kind == 'video' else None
    needs_pilot = reshoot is not None and len(scenes) > 1 and not any(
        scene['takeId'] == reshoot.get('approvedTakeId') and reshoot_take(scene, output_resolution, model=model['id'])
        for scene in p['scenes'])
    operation = body.get('operation')
    single = operation == 'single'
    batch_slot = body.get('slot') if kind == 'image' and operation == 'batch' else None
    if batch_slot not in (None, 'first', 'last'):
        raise HTTPException(400, 'Выберите начальные, конечные или все кадры.')
    link_first = kind == 'image' and not single and batch_slot != 'first' and body.get('linkFirstFrame') is True
    if single and len(scenes) != 1:
        raise HTTPException(400, 'Выберите одну сцену.')
    if single and kind == 'video' and body.get('saveProjectResolution') is True:
        # Preview has a private snapshot. Submission commits this default with the accepted job.
        resolution = body.get('resolution')
        if resolution is None:
            raise HTTPException(400, 'Модель не поддерживает это разрешение.')
        p['resolution'] = resolution
    rows, jobs = [], []
    style_list = getattr(config, 'styles', []) + p.get('customStyles', [])
    from .continuity import active_guide, owned_guide
    from .route_frames import blocking_guide, route_enabled, route_ready, skipped_optional_guides, style_key, wire_frame_jobs
    follows_route = route_enabled(p)
    if body.get('continuityOnly') and (kind != 'image' or not follows_route or single):
        raise HTTPException(422, 'Выберите подготовку опор маршрута для пересъёмки.')
    by_scene={}
    for record in w['jobs']:
        if record is not retry_job and record['projectId']==p['id']:
            for scene_id in record.get('timelineScenes', {record.get('sceneId'): None}):
                by_scene.setdefault(scene_id, []).append(record)
    for s in scenes:
        history = by_scene.get(s['id'], [])
        continuity_style = style_key(p, s, style_list) if follows_route else None
        route_video = kind == 'video' and follows_route and any(owned_guide(frame) for _, frame in ordered_frame_slots(s))
        skipped_guides = skipped_optional_guides(s, continuity_style, history) if route_video else set()
        route_motion = bool(route_video and body.get('continuityMotion', True) and s.get('source') and
                            abs(s['source']['duration'] - s['seconds']) <= .001 and
                            model.get('templateId', model['id']) in RUNPOD_H3_TEMPLATES)
        route_clip = clip_input(s['source']) if route_motion else None
        speech_first = 'useAudioReference' not in body and not work_mode and (
            body.get('speechFirst') is True or p['mode'] == 'create' or not s.get('source'))
        audio_work = work_mode and work_mode not in ('photo-prompt', 'photo-video-prompt')
        uses_audio = work_mode not in ('photo-prompt', 'photo-video-prompt') and body.get('useAudioReference') is not False and (
            input_mode != 'reference' or bool((model.get('referenceFields') or (None, None, None))[2]))
        needs_reference = (work_mode and 'video' in work_mode or
                           input_mode == 'reference' and model.get('referenceVideoRequired'))
        scheme = s.get('motionSource') if kind == 'video' and needs_reference and s.get('motionSource') in ('clay', 'outline') else None
        scheme_problem = ''
        if scheme:
            from .motion_guide import current as current_motion
            if model.get('templateId', model['id']) not in RUNPOD_H3_TEMPLATES or route_motion:
                scheme_problem = 'Для схемы движения выберите RunPod MiniMax H3 в режиме с видеореференсом без пересъёмки исходника.'
            elif not current_motion(p, s, s.get('motionGuide') or {}):
                scheme_problem = 'Сценарий, кадры или звук изменились. Обновите схему движения.'
        clip = reference_clip(s) if needs_reference else None
        video_reference = clip_input(clip) if clip else None
        speech, audio_reason = (None, '')
        if audio_work or kind == 'video' and not work_mode:
            speech, audio_reason = video_voice(p, s, history, input_mode, audio_length, speech_first=speech_first,
                                               use_origin=not work_mode and input_mode in ('voice', 'reference'),
                                               use_audio=uses_audio)
        video_sets_duration = input_mode == 'video' or bool(clip and model.get('referenceSetsDuration'))
        speech_minimum = input_mode != 'reference' or model.get('referenceAudioSetsMinimum')
        recording_only = work_mode == 'photo-audio' and model.get('fixedReferenceAudio')
        fixed_duration = video_sets_duration or input_mode in ('audio', 'voice') or recording_only
        planned_seconds = clip['duration'] if clip and video_sets_duration else source_seconds(s, input_mode)
        if speech and speech_minimum and not video_sets_duration:
            planned_seconds = speech['seconds'] if input_mode == 'voice' else max(planned_seconds, speech['seconds'])
            if recording_only:
                planned_seconds = max(model.get('minSeconds', 0), speech['seconds'])
        maximum = duration_limit(model) if kind == 'video' else None
        first_job = pending_frame(p, s, history, 'first') if link_first else None
        slots = list(('first', 'last')[:model.get('maxImages', 2)]) if kind == 'video' else []
        if (slots == ['first'] and (input_mode == 'frames' or work_mode and input_mode in ('video', 'reference'))
                and not ready_frame(s, 'first') and
                (single or not pending_frame(p, s, history, 'first')) and
                (ready_frame(s, 'last') or not single and pending_frame(p, s, history, 'last'))):
            slots = ['last']
        opening_only = input_mode == 'voice' and model.get('maxImages') == 1
        picked = picked_images(s) if kind == 'video' and slots and 'middleKeys' in s and not opening_only else None
        reference_count = len(video_reference_inputs(p, s, model, s['seconds'])[0]) if kind == 'video' else 0
        reference_images = input_mode == 'reference' and model.get('visualRefs') and reference_count
        if kind != 'image':
            sides = [None]
        elif single or batch_slot:
            sides = [body.get('slot', 'first')]
        else:
            sides = ['first', *(slot for slot, keyframe in ordered_frame_slots(s)
                                if slot.startswith('middle:') and (not keyframe['image'] or
                                   follows_route and owned_guide(keyframe) and not route_ready(keyframe, continuity_style))), 'last']
        for side in sides:
            if kind == 'image' and (not isinstance(side, str) or key_for(s, side) is None):
                raise HTTPException(400, 'Неизвестный ключевой кадр.')
            frame = key_for(s, side) if kind == 'image' else None
            route_slot = follows_route and frame is not None and owned_guide(frame)
            if body.get('continuityOnly') and not route_slot:
                continue
            route_guide = active_guide(s, frame) if route_slot else None
            existing = [j for j in history if j['kind'] == kind and j.get('spec', {}).get('slot') == side]
            blocker = next((j for j in existing if blocks_generation(j)), None)
            reason = ''
            awaiting = {}
            if blocker:
                reason = {'queued': 'Задание в очереди', 'running': 'Генерация уже идёт'}.get(blocker['status'], 'Проверьте неподтверждённую отправку')
            elif scheme_problem:
                reason = scheme_problem
            elif route_slot and not route_guide:
                reason = 'Исходный отрывок изменился. Обновите опоры через «Маршрут и персонажи».'
            elif route_slot and frame.get('geometryOnly') and not role_id(settings, 'frame-composition'):
                reason = 'Для опор маршрута назначьте модель «Анализ композиции кадра» в настройках.'
            elif not single and ((side and (route_ready(frame, continuity_style) if route_slot else ready_frame(s, side))) or
                                 (kind == 'video' and s['takeId'] and
                                  (reshoot is None or reshoot_take(s, output_resolution)))):
                reason = 'Уже готово'
            elif kind == 'video' and model.get('speechOnly') and input_mode != 'voice':
                reason = 'Эта модель принимает готовую озвучку сцены.'
            elif needs_reference and not clip:
                reason = 'Добавьте видео-референс сцены.'
            elif recording_only and not speech:
                audio_reason = audio_reason or 'Добавьте запись и включите дорожку «Речь».'
                reason = audio_reason
            elif audio_reason:
                reason = audio_reason
            elif maximum is not None and planned_seconds > maximum:
                if output_resolution in model.get('maxSecondsByResolution', {}):
                    reason = f'Сцена {planned_seconds:g} с · лимит профиля для {output_resolution} — {maximum:g} с'
                else:
                    reason = f'Сцена {planned_seconds:g} с · у модели максимум {maximum:g} с'
            elif picked is not None:
                minimum = (int(not (allows_no_frames or reference_images)) if work_mode else 0 if allows_no_frames or input_mode == 'frames'
                           else required_frames(model, ('audio' if input_mode == 'voice' else input_mode) + '-to-video'))
                limit = selection_limit(model, reference_count)
                if not minimum <= len(picked) <= limit:
                    allowed = str(limit) if minimum == limit else f'{minimum}–{limit}'
                    reason = f'Количество кадров для модели — {allowed}. Сейчас выбрано {len(picked)}.'
            if not reason and kind == 'video' and not single and (picked is None or not s.get('middleKeys')):
                for endpoint in slots:
                    if ready_frame(s,endpoint):
                        continue
                    queued = pending_frame(p, s, history, endpoint)
                    if queued:
                        awaiting[endpoint]=queued['id']
            if not reason and reshoot is not None:
                if needs_pilot:
                    reason = 'Сначала сгенерируйте и утвердите один пробный дубль пересъёмки.'
                elif follows_route and (guide_reason := blocking_guide(s, continuity_style, skipped_guides)):
                    reason = guide_reason
                elif not all(ready_frame(s, endpoint) for endpoint in ('first', 'last')):
                    reason = 'Выберите начальный и конечный кадры в целевом стиле.'
            expected = body.get('revision') if single else None
            if expected is not None and expected != s['revision']:
                raise HTTPException(409, 'Входы сцены изменились. Откройте задание заново.')
            seconds = (planned_seconds if kind == 'video' and fixed_duration else
                       body['seconds'] if single and 'seconds' in body else
                       duration_for(model, planned_seconds, cover=bool(speech) and speech_minimum) if kind == 'video' else s['seconds'])
            if route_video:
                seconds = (max(model.get('minSeconds', 0), (route_clip['endMs'] - route_clip['startMs']) / 1000)
                           if route_clip else duration_for(model, s['seconds'], cover=True))
            if not isinstance(seconds, (int, float)) or not math.isfinite(seconds) or not 0 < seconds <= 86400:
                raise HTTPException(400, 'Проверьте длительность.')
            if kind == 'audio' and model.get('role') == 'effects':
                seconds = audio_duration_ms(model.get('templateId', model['id']), round(seconds * 1000)) / 1000
            spec = plan_spec(p, s, kind, model['id'], side, seconds, input_mode, model_contract=model)
            if route_guide:
                spec.update(continuityGuide=route_guide, continuityStyle=continuity_style)
            opening = {}
            if kind == 'video':
                if not reason and not needs_reference and not spec.get('motionReference'):
                    opening = check_character_opening(p, s, pending_frame(p, s, history, 'first'))
                    reason = opening.get('reason', '')
                if route_video:
                    spec['routeSeconds'] = s['seconds']
                if route_motion:
                    spec['continuityMotion'] = True
                if scheme:
                    spec['motionGuideView'] = scheme
                if speech and speech_minimum:
                    spec['voiceSeconds'] = speech['seconds']
                    if seconds < speech['seconds']:
                        reason = reason or f"Озвучка длится {speech['seconds']:g} с. Увеличьте длительность видеодубля."
                if single and not work_mode and body.get('motionReference') is True:
                    spec['motionReference'] = True
                audio = video_audio_choice(model, work_mode, input_mode, body.get('audio'), bool(speech))
                if audio is not None:
                    spec['audio'] = audio
                spec['resolution'] = output_resolution
                if reshoot is not None:
                    spec['reshoot'] = True
                if picked is None and 'last' not in slots:
                    spec['end'] = ''
                if 'first' not in slots:
                    spec['start'] = ''
                if awaiting and not s.get('middleKeys'):
                    spec.pop('frameImages', None)
                has_frames = bool(spec['start'] or spec['end'] or awaiting)
                has_description = bool(s['script'].strip() or (s.get('direction') or {}).get('action', '').strip()
                                       or any(shot_directions(s)))
                if work_mode and not (allows_no_frames or reference_images or has_frames):
                    reason = reason or 'Добавьте ключевой кадр.'
                recording_is_enough = speech and input_mode == 'reference' and model.get('fixedReferenceAudio')
                if (input_mode == 'frames' or allows_frame_only) and not (has_description or has_frames or recording_is_enough):
                    reason = reason or 'Добавьте описание сцены, начальный или конечный кадр.'
                elif work_mode and work_mode != 'photo-audio' and not (allows_frame_only or has_description or recording_is_enough):
                    reason = reason or 'Добавьте описание сцены.'
            if single and side and body.get('start'):
                spec['start'] = body['start']
            if side and not spec['start'] and not spec['script'].strip() and not spec['refs'] and not (s.get('direction') or {}).get('action', '').strip():
                reason = reason or 'Добавьте описание, изображение или эскиз'
            result = dict(sceneId=s['id'], name=s['name'], slot=side, seconds=seconds, reason=reason, modelId=model['id'])
            result.update(opening)
            if blocker:
                result['blockingJobId'] = blocker['id']
            if maximum is not None:
                result.update(sceneSeconds=planned_seconds, maxSeconds=maximum)
                if speech:
                    result['voiceSeconds'] = speech['seconds']
                    result['speechDelivery'] = ('reference' if input_mode == 'reference' else 'recording' if input_mode == 'voice' else
                                                'timings' if speech['lines'] else 'duration')
                if reason == audio_reason and audio_reason:
                    result['audioRequired'] = True
                if planned_seconds > maximum and not speech:
                    result['cutAt'] = suggested_cut(s, model, planned_seconds,
                                                   allow_silent=output_resolution in model.get('maxSecondsByResolution', {}))
            if awaiting and not reason:
                result['waitingForFrames']=True
            if not reason:
                try:
                    video_audio = bool(video_reference and not speech and
                                       model.get('templateId', model['id']) in RUNPOD_H3_TEMPLATES and audio_length(clip['url']))
                    warnings = []
                    native = native_request(p, s, spec, style_text(style_list, spec['style']), awaiting,
                                            speech=speech, video_reference=route_clip or video_reference, video_audio=video_audio,
                                            model_contract=model, warnings=warnings)
                    if kind == 'audio' and model.get('role') in ('effects', 'music'):
                        if model['role'] == 'effects':
                            native.update(effect_options(body))
                        if 'description' in body:
                            description = body['description']
                            if not isinstance(description, str) or not 0 < len(description.strip()) <= 2000:
                                raise HTTPException(400, 'Добавьте текст задания.')
                            spec['script'] = native['prompt'] = description.strip()
                        result['stage'] = 'music' if model['role'] == 'music' else 'ambience'
                    if kind == 'video':
                        warnings.extend(check_delivery(p, s, model, native, speech))
                        if skipped_guides:
                            result['optionalGuidesSkipped'] = len(skipped_guides)
                        if route_motion:
                            result['sourceMotion'] = True
                        if scheme:
                            result['motionGuideView'] = scheme
                        native['useAudioReference'] = bool(speech or input_mode == 'audio')
                        spec['useAudioReference'] = uses_audio
                    if model.get('quality'):
                        native['quality'] = model['quality']
                    if warnings:
                        result['promptWarnings'] = warnings
                except HTTPException as exc:
                    rows.append(dict(result, reason=exc.detail))
                    continue
                if awaiting and not native.get('timedKeyframes'):
                    native['images']=[{'fromJob':awaiting[k]} if k in awaiting else {'media':ref(selected_key(s, k))}
                                      for k in slots if k in awaiting or ready_frame(s, k)]
                first_reference = selected_key(s, 'first') if side == 'last' and not route_slot and (not spec.get('geometryOnly') or link_first) else ''
                if side == 'last' and first_job and not route_slot:
                    result['waitingForFirst'] = True
                elif first_reference:
                    native = with_opening_frame(native, first_reference)
                if kind == 'video':
                    result.update(visual_delivery(p, s, spec, native, model, w['jobs'], style_list))
                    if result['reason']:
                        rows.append(result)
                        continue
                needs_start = input_mode in ('audio', 'voice') or not work_mode and input_mode == 'video'
                if kind == 'video' and needs_start and not spec['start'] and 'first' not in awaiting and required_frames(model, native['mode']) > 0:
                    result['reason'] = 'Добавьте ключевые кадры'
                else:
                    try:
                        validate_request(kind, native, settings, config.runtime)
                        amount = quote(kind, native, settings, config.runtime)
                        result['quote'] = amount
                        if kind == 'video':
                            result['seconds'] = video_output_seconds(model, native)
                        frame_slots = slots if kind == 'video' else None
                        if picked is not None:
                            frame_slots = ['first', 'last']
                        size = spec['resolution'] if kind == 'video' else None
                        # A profile can consume both authored directions with fewer image inputs.
                        shot_details = (frame_slots is not None and len(frame_slots) < 2 and work_mode != 'photo-audio'
                                        and not model.get('noPrompt'))
                        signature_fields = dict(frame_slots=frame_slots, resolution=size, visual_details=kind in ('video','image'),
                                                shot_direction_details=shot_details)
                        job = dict(kind=kind, projectId=p['id'], sceneId=s['id'], name=s['name'], revision=s['revision'],
                                   inputSignature=signature(p, s, kind, side, **signature_fields), spec=spec, request=native,
                                   previousAudio=s['mix']['ambience'].get('url',''), provider=model['provider'], quote=amount)
                        if profile := snapshot_profile(settings, model['id']):
                            job['modelProfile'] = profile
                        if native.get('geometrySource') and native.get('preserveSmallObjects'):
                            analysis = role_id(settings, 'frame-composition')
                            result['frameCompositionModel'] = analysis
                            if analysis and (reader := snapshot_profile(settings, analysis)):
                                job['inferenceProfiles'] = {'frame-composition': reader}
                                native['geometryViewport'] = True
                                amount['note'] += ' Первичный разбор исходника тарифицируется отдельно выбранной моделью анализа.'
                        if kind == 'audio':
                            job['audioReset'] = s.get('audioReset', 0)
                            if model.get('role') == 'music':
                                job['spec']['audioRole'] = 'music'
                                job['request']['audioRole'] = 'music'
                                job['previousAudio'] = s['mix']['music']['url']
                        if work_mode or kind == 'video' and input_mode in ('frames', 'voice', 'reference', 'audio'):
                            job['generationInputSignature'] = generation_input_snapshot(
                                p, s, work_mode or 'photo-audio', with_origin=not native.get('timelineSound'),
                                use_audio=native['useAudioReference'])
                        if link_first and side == 'first' and not route_slot:
                            first_job = job
                        elif side == 'last' and first_job and not route_slot:
                            if 'id' in first_job:
                                job['referenceJob'] = first_job['id']
                        elif first_reference:
                            job['firstReference'] = first_reference
                            if not link_first:
                                job['firstReferenceSignature'] = signature(p, s, 'image', 'first', visual_details=True)
                        if frame_slots is not None:
                            job['frameSlots'] = frame_slots
                        if kind in ('video','image'):
                            job['includesVisualDetails'] = True
                        if shot_details:
                            job['includesShotDirections'] = True
                        if awaiting:
                            job.update(frameJobs=awaiting,dependsOn=list(awaiting.values()),
                                       pendingSignature=pending_signature(p, s, awaiting, **signature_fields))
                        jobs.append(job)
                    except HTTPException as exc:
                        result['reason'] = exc.detail
            rows.append(result)
    if follows_route and kind == 'image':
        wire_frame_jobs(p, jobs, w['jobs'], style_list)
    return rows, jobs


def plan_look(p, body, settings, config):
    from .prompts import LOOK_CONTINUITY, LOOK_TASKS, prompt_text

    def field(name, limit):
        value = body.get(name, '')
        if not isinstance(value, str) or len(value) > limit:
            raise HTTPException(400, 'Проверьте описание образа.')
        return value.strip()
    visual_id, scene_id = field('visualId', 160), field('sceneId', 160)
    visual = next((v for v in p['visuals'] if v['id'] == visual_id), None)
    scene = next((s for s in p['scenes'] if s['id'] == scene_id), None)
    if (visual_id and not visual) or (scene_id and not scene):
        raise HTTPException(409, 'Объект или сцена уже удалены.')
    if visual and visual.get('sharedFrom') and not visual.get('folderVisualId'):
        raise HTTPException(409, 'Откройте общий референс в библиотеке для редактирования.')
    replace_id = field('replaceLookId', 160)
    original = next((look for look in visual['looks'] if look['id'] == replace_id), None) if visual else None
    if replace_id and (not original or (scene and scene['bindings'].get(visual_id) != replace_id)):
        raise HTTPException(409, 'Референс изменился. Откройте его ещё раз.')
    baseline = dict(name=visual['name'], kind=visual['kind'], look=original) if original else None
    if baseline and body.get('expected', baseline) != baseline:
        raise HTTPException(409, 'Референс изменился. Откройте его ещё раз.')
    name = visual['name'] if visual and not replace_id else field('objectName', 160)
    kind = visual['kind'] if visual and not replace_id else field('objectKind', 40)
    look, description, image = field('lookName', 160), field('description', 12000), field('reference', 256)
    if kind not in VISUAL_KINDS or not name or not look or not (description or image):
        raise HTTPException(400, 'Укажите объект, вариант и описание или референс.')
    style_id = (scene or {}).get('style') or p['style'] or 'photorealism'
    art = style_text(config.styles + p['customStyles'], style_id)
    requested = field('model', 180)
    available = image_model(registry(settings, config.runtime)['image'], requested, (settings.get('imageModel'),))
    if not available:
        raise HTTPException(400, 'Подключите выбранную модель в настройках.')
    prompt = '\n'.join(filter(None, (
        f'Create one reusable visual reference image for this film asset. {visual_label(kind, name, look)}.',
        description,
        'Use the supplied image as a guide to the named asset only. Ignore unrelated subjects and objects.' if image else '',
        prompt_text(settings, 'look-continuity', LOOK_CONTINUITY, available['id']) if image else '',
        f'Visual style: {art}.' if art else '',
        prompt_text(settings, LOOK_TASKS[kind], LOOK_GUIDANCE[kind], available['id']),
    )))
    images = [image] if image else []
    sample = style_image(p, style_id)
    if sample:
        if sample not in images:
            images.append(sample)
        prompt += '\n' + style_image_direction(f'Image {images.index(sample) + 1}')
    request = dict(model=available['id'], prompt=prompt, images=[dict(media=ref(item)) for item in images])
    if available.get('quality'):
        request['quality'] = available['quality']
    model = validate_request('image', request, settings, config.runtime)
    target = dict(visualId=visual_id, sceneId=scene_id, name=name, kind=kind, look=look,
                  binding=(scene or {}).get('bindings', {}).get(visual_id))
    if 'lookContext' in body:
        target['context'] = field('lookContext', 1000)
    if replace_id:
        target.update(replaceLookId=replace_id, expected=baseline)
    return dict(kind='image', projectId=p['id'], sceneId='', revision=0, name=f'Образ · {name} · {look}',
                lookTarget=target, request=request, provider=model['provider'],
                **({'modelProfile': profile} if (profile := snapshot_profile(settings, model['id'])) else {}),
                spec=dict(kind='image', lookName=look, model=model['id'], start=image, end='', refs=[sample] if sample else [], style=style_id,
                          resolution=p['resolution'], seconds=1, script=description))


def attach(app, owner, store, media, vault, authorize):
    config = store.config
    style_file = config.root / 'src/styles.json'
    config.styles = json.loads(style_file.read_text(encoding='utf-8')) if style_file.is_file() else []

    @app.post('/api/plan')
    async def preview(request: Request, account=Depends(owner)):
        return preview_jobs(store, vault, account, await request.json(), media=media)

    @app.post('/api/submit')
    async def submit(request: Request, account=Depends(owner)):
        return submit_jobs(store, media, vault, account, await request.json())

    @app.get('/api/v1/projects/{project_id}/motion', tags=['Production v1'], responses={200: {'model': MotionStatus}})
    def read_motion(project_id: str, account=Depends(authorize)):
        from .motion_guide import guide_status
        project = project_in(store.workspace(account, include_jobs=False)['workspace'], project_id)
        return {'scenes': guide_status(project)}

    @app.get('/api/v1/projects/{project_id}/continuity/{job_id}', tags=['Production v1'],
             responses={200: {'model': ContinuityView}})
    @app.get('/api/projects/{project_id}/continuity/{job_id}', include_in_schema=False)
    def read_continuity(project_id: str, job_id: str, account=Depends(authorize)):
        from .continuity import current_plan
        project = project_in(store.workspace(account, include_jobs=False)['workspace'], project_id)
        job = store.job(job_id, account)['value']
        plan, current = current_plan(project, job)
        return dict(plan, current=current)

    @app.post('/api/projects/{project_id}/scenes/{scene_id}/audio-version', include_in_schema=False)
    async def set_audio_version(project_id: str, scene_id: str, request: Request, account=Depends(owner)):
        body = await request.json()
        job_id = body.get('jobId')
        if not isinstance(job_id, str) or not job_id:
            raise HTTPException(400, 'Выберите версию аудио.')
        with store.transaction() as db:
            workspace = store.workspace(account, db, include_jobs=False)['workspace']
            project, scene = find_scene(workspace, project_id, scene_id)
            if 'revision' in body and body['revision'] != scene['revision']:
                raise HTTPException(409, 'Сцена изменилась. Прочитайте её ещё раз.')
            job = store.job(job_id, account, db=db)['value']
            fields = ('id', 'revision', 'mix', 'voiceover')
            before = deepcopy({name: scene[name] for name in fields if name in scene})
            if select_audio_version(project, scene, job, scene_audio_length(media, account), body.get('previous')):
                event(workspace, 'Выбрана версия аудио', scene['name'], project_id, job_id=job_id)
                store.write_workspace(account, workspace, db)
                return {'selected': job_id, 'before': before, 'scene': {name: scene[name] for name in fields if name in scene}}
        return {'selected': job_id}


def scene_audio_length(media, owner):
    @cache
    def length(track):
        material = ref(track)
        try:
            path = media.path(owner, material)
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
            return 0
        info = media.record(owner, material['assetId'])['metadata'] if 'assetId' in material else {}
        if 'hasAudio' not in info or 'durationMs' not in info:
            info = inspect(path)
        return info['durationMs'] / 1000 if info['hasAudio'] else 0
    return length


def agent_job_request(body):
    body = dict(body)
    kind, operation, scene_id = body['kind'], body.get('operation'), body.get('sceneId')
    allowed = {'image': ('single', 'batch', 'look'), 'video': ('single', 'batch', 'voiceover-sync'),
               'audio': ('single', 'batch', 'folder-sound', 'film-music'), 'voiceover': ('single', 'batch')}
    if operation is not None and operation not in allowed.get(kind, ()):
        raise HTTPException(422, 'Операция не подходит для этого типа задания.')
    if kind in ('image', 'video', 'audio', 'voiceover', 'transcribe') and operation not in ('look', 'voiceover-sync') and scene_id:
        if 'sceneIds' in body and body['sceneIds'] != [scene_id]:
            raise HTTPException(422, 'Укажите sceneId или sceneIds с тем же идентификатором сцены.')
        body['sceneIds'] = [scene_id]
        if kind in ('image', 'video', 'audio'):
            body.setdefault('operation', 'single')
    if kind == 'video':
        body.setdefault('alternatives', False)
    if kind == 'voiceover' and operation == 'batch':
        body.setdefault('speechFirst', True)
        if body.get('timelineAudio') and not body['speechFirst']:
            raise HTTPException(422, 'Непрерывный звук требует текущего режима озвучки.')
        if body['speechFirst']:
            body.setdefault('timelineAudio', 'sceneIds' not in body)
            if body['timelineAudio'] and 'sceneIds' in body:
                raise HTTPException(422, 'Для непрерывной дорожки всего таймлайна опустите sceneId и sceneIds.')
            if body['timelineAudio']:
                body.setdefault('replaceVoice', True)
                body.setdefault('replaceAmbience', True)
    return body


def agent_project_job(project, body, config, settings):
    if body['kind'] == 'audio' and body.get('operation') not in ('folder-sound', 'film-music') and 'model' not in body:
        body['model'] = role_id(settings, 'effects', AMBIENCE_MODEL)
    if body.get('operation') == 'voiceover-sync' and project.get('workMode') in ('photo-prompt', 'photo-video-prompt'):
        raise HTTPException(409, 'Для синхронизации губ выберите режим проекта с аудио.')
    if body['kind'] == 'voiceover':
        body.setdefault('targetLanguage', project.get('voiceLanguage', 'original'))
    if body['kind'] == 'analyze':
        available = runtime_models(settings.get('_studio'), config.runtime)
        adapt = project['mode'] == 'adapt' and 'sources' not in body
        body.setdefault('split', adapt and available['splitter'])
        body.setdefault('describe', body['split'] and available['local-vision'])
        body.setdefault('transcribe', adapt and available['transcription'])
    return body


def preview_jobs(store, vault, account, body, *, media=None, agent=False):
    if agent:
        body = agent_job_request(body)
    include_prompts = body.pop('includePrompts', not agent or body.get('operation') == 'single')
    config = store.config
    manual_import = require_job_access(config, body)
    project_id = body.get('projectId')
    shared = body.get('kind') == 'voice-sample' or body.get('operation') in ('folder-sound', 'look')
    w = store.workspace(account, job_project=project_id if isinstance(project_id, str) and not shared else None)['workspace']
    settings = vault.read(account)
    project = prepare_project(w, body, settings, config)
    if agent:
        body = agent_project_job(project, body, config, settings)
    body = project_video_job(w, project, body, settings, config)
    media = media or Media(store)
    audio_length = scene_audio_length(media, account)
    rows, jobs = prepare_jobs(w, project, body, settings, config, media, account, manual_import,
                              retry_job=frame_retry(w, project, body), audio_length=audio_length)
    token = plan_token(rows, jobs)
    # Expose only the assembled text, never provider credentials or the media payload.
    # Batches can contain hundreds of shots. Only expand the text on request for external clients.
    if include_prompts and body.get('kind') in ('video', 'image', 'audio') and body.get('operation') in ('single', 'batch'):
        previews = {(job.get('sceneId'), job.get('spec', {}).get('slot')): job['request']['prompt']
                    for job in jobs if job.get('sceneId') and 'prompt' in job.get('request', {})}
        for row in rows:
            identity = (row.get('sceneId'), row.get('slot'))
            if identity in previews and not row.get('reason'):
                row['promptPreview'] = previews[identity]
    video = body.get('kind') == 'video' and body.get('operation') != 'voiceover-sync'
    if video and body.get('alternatives', True):
        video_alternatives(w, project, body, settings, config, rows, audio_length)
    if video or body.get('kind') == 'image':
        by_id = {job['id']: job for job in w['jobs']}
        for entry in rows:
            if job_id := entry.get('blockingJobId'):
                entry['job'] = public_job(by_id[job_id])
    result = dict(rows=rows, count=len(jobs), token=token)
    if agent:
        for row in rows:
            profile = profile_for(settings, row.get('modelId'))
            if profile and (connection := settings['_studio']['providers'].get(profile['providerId'])):
                row.update(provider=connection['adapter'], providerId=connection['id'])
            if row.get('stage') == 'film-music':
                row['audioLane'] = 'music'
            elif row.get('stage') in ('voice', 'ambience', 'music'):
                row['audioLane'] = 'voice' if row['stage'] == 'voice' else 'effects'
        estimates = {}
        unpriced = 0
        for job in jobs:
            price = job.get('quote') or {}
            if price.get('amount') is not None:
                unit = price['unit']
                estimates[unit] = estimates.get(unit, 0) + price['amount']
            elif job['kind'] not in ('export', 'analyze', 'transcribe', 'continuity'):
                unpriced += 1
        result.update(estimatedTotals={unit: round(total, 5) for unit, total in estimates.items()},
                      jobsWithoutEstimate=unpriced)
    if video and project.get('workMode'):
        selected_model = project_video_model(body['model'], project['mode'], project['workMode'], registry(settings, config.runtime)['video'])
        result['video'] = dict(workMode=project['workMode'], modelId=body['model'], inputMode=body['inputMode'],
                               aspectRatio=project.get('aspectRatio', '16:9'),
                               resolution=body.get('resolution') or video_resolution(selected_model, project['resolution']))
    return result


def video_alternatives(workspace, project, body, settings, config, rows, audio_length):
    mode = body.get('inputMode', 'frames')
    contract = 'audio-to-video' if mode == 'voice' else mode + '-to-video'
    work_mode = project.get('workMode')
    by_scene = {row['sceneId']: row for row in rows}
    for model in registry(settings, config.runtime, choices=True)['video']:
        if (not model['configured'] or model['id'] == body.get('model') or body.get('model') in model.get('aliases', ()) or
                model['provider'] in ('local', 'comfyui') or
                (work_mode not in model['workModes'] if work_mode else
                 contract not in model['modes'] or model.get('speechOnly') and mode != 'voice')):
            continue
        resolution = video_resolution(model, body.get('resolution') or project['resolution'])
        candidates = [row['sceneId'] for row in rows if row.get('sceneSeconds', 0) <= duration_limit(video_model_for_resolution(model, resolution))
                      and row['reason'] != 'Уже готово' and not row.get('audioRequired') and not row.get('blockingJobId')]
        if not candidates:
            continue
        request = dict(body, model=model['id'], sceneIds=candidates, resolution=resolution,
                       inputMode=work_input(work_mode, model) if work_mode else mode)
        request.pop('seconds', None)
        request.pop('saveProjectResolution', None)
        alternatives, _ = plan(workspace, project, request, settings, config, audio_length=audio_length)
        for result in alternatives:
            by_scene[result['sceneId']].setdefault('alternatives', []).append(dict(
                id=model['id'], label=model['label'], resolution=resolution, seconds=result['seconds'],
                reason=result['reason'], quote=result.get('quote')))


def prepare_project(w, body, settings, config):
    requested_project = body.get('newProject')
    if requested_project is not None:
        if not isinstance(requested_project, dict) or body.get('kind') != 'analyze' or requested_project.get('id') != body.get('projectId') or requested_project.get('mode') not in ('edit','adapt') or not str(requested_project.get('name','')).strip():
            raise HTTPException(400, 'Проверьте параметры импорта.')
        if any(v['id'] == body['projectId'] for v in w['projects']):
            raise HTTPException(409, 'Проект с этим ID уже существует.')
        default = w['prefs'].get('defaultStyle') or {}
        ratio = requested_project.get('aspectRatio', '16:9')
        if ratio not in ('16:9', '9:16'):
            raise HTTPException(400, 'Проверьте формат видео.')
        folder = requested_project.get('folderId')
        if folder is not None and not any(f['id'] == folder for f in w.get('projectFolders', [])):
            raise HTTPException(409, 'Папка проекта уже удалена. Выберите другую.')
        w['projects'].append(dict(id=body['projectId'],name=str(requested_project['name'])[:160],mode=requested_project['mode'],
                                  style=default.get('id') or 'model-default',resolution='540p',aspectRatio=ratio,scenes=[],visuals=[],
                                  customStyles=[default] if default.get('category') == 'custom' else [],created=now()))
        if folder is not None:
            w['projects'][-1]['folderId'] = folder
        w['projects'][-1].update(new_project_video(requested_project, w['prefs'].get('model'), settings, config))
        w['active']=body['projectId']
    return project_in(w, body.get('projectId'))


def prepare_jobs(w, p, body, settings, config, media, account, manual_import, *, retry_job=None, audio_length):
    if body.get('kind') == 'voiceover' and body.get('operation') == 'batch':
        from .soundtrack import soundtrack_settings
        settings = soundtrack_settings(settings, body)
    if body.get('kind') == 'image' and body.get('operation') == 'look':
        job = plan_look(p, body, settings, config)
        target = job['lookTarget']
        visual = next((v for v in p['visuals'] if v['id'] == target['visualId']), {})
        if visual.get('folderVisualId') and target.get('replaceLookId'):
            target.update(folderId=p['folderId'], folderVisualId=visual['folderVisualId'])
            if any(item.get('lookTarget', {}).get('folderId') == target['folderId']
                   and item['lookTarget'].get('replaceLookId') == target['replaceLookId']
                   and blocks_generation(item) for item in w['jobs']):
                raise HTTPException(409, 'Этот вариант уже генерируется для папки.')
        job['quote'] = quote('image', job['request'], settings, config.runtime)
        jobs, rows = [job], []
    elif body.get('kind') == 'audio' and body.get('operation') == 'film-music':
        from .film_music import plan_film_music
        job = plan_film_music(w, p, body, settings, config)
        jobs = [job]
        rows = [dict(sceneId=None, stage='film-music', name=job['name'], seconds=job['spec']['seconds'],
                     modelId=job['spec']['model'], quote=job['quote'], reason='')]
    elif body.get('kind') == 'audio' and body.get('operation') == 'folder-sound':
        from .folder_content import plan_sound
        jobs, rows = [plan_sound(w, p, body, settings, config)], []
    elif body.get('kind') == 'video' and body.get('operation') == 'voiceover-sync':
        jobs, rows = [sync_job(w, p, body, settings, media, account)], []
    elif body.get('kind') == 'audio-retry':
        jobs, rows = retry_audio_jobs(w, p, body, settings, config), []
    elif body.get('kind') == 'voiceover' and body.get('operation') != 'batch':
        jobs, rows = voice_jobs(w, p, body, settings, audio_length), []
    elif body.get('kind') == 'voice-sample':
        job = plan_voice_sample(w, p, body, settings, audio_length)
        jobs = [job]
        rows = [dict(sceneId=None, stage='voice-sample', name=job['name'], seconds=job['spec']['seconds'],
                     modelId=job['spec']['model'], quote=job['quote'], reason='')]
    elif body.get('kind') == 'export':
        export_format = body.get('exportFormat', 'mp4')
        if export_format not in ('mp4', 'package'):
            raise HTTPException(400, 'Выберите фильм или пакет проекта.')
        draft = bool(body.get('draft', False))
        animatic = draft and body.get('animatic') is True
        package = export_format == 'package'
        motion_view = body.get('motionView')
        if motion_view:
            from .motion_guide import preview_project
            if package or draft or animatic:
                raise HTTPException(400, 'Для схемы движения выберите сборку MP4.')
            p = preview_project(p, motion_view)
        if not package and not p['scenes']:
            raise HTTPException(400, 'Добавьте сцену, чтобы собрать фильм.')
        if not package and not draft and any(not any(t['id'] == s['takeId'] for t in s['takes']) for s in p['scenes']):
            raise HTTPException(400, 'Для финальной сборки у каждой сцены должен быть выбран готовый клип.')
        if not package and not draft and not motion_view and 'reshoot' in p and not all(reshoot_take(s, p['resolution']) for s in p['scenes']):
            raise HTTPException(400, 'Для финальной сборки выберите дубль пересъёмки в разрешении проекта для каждой сцены.')
        title = 'Пакет проекта' if package else 'Аниматик' if animatic else 'Быстрый фильм' if draft else 'Фильм из выбранных версий'
        if motion_view:
            title = 'Схема движения · ' + ('контуры' if motion_view == 'outline' else 'серые объёмы')
        project = p if package else dict(p, draft=draft, animatic=animatic)
        jobs = [dict(kind='export', projectId=p['id'], sceneId='', name=p['name'] + ' · ' + title, revision=0,
                     request=dict(project=project, format=export_format),
                     spec=dict(kind='export', exportFormat=export_format, model='JetDraft' if package else 'FFmpeg',
                               resolution=p['resolution'], seconds=0, script='', start='', end='', style='', refs=[]))]
        rows = []
    elif body.get('kind') == 'analyze':
        requested_project = body.get('newProject')
        import_request = dict(split=bool(body.get('split', True)), describe=bool(body.get('describe', True)),
                              transcribe=bool(body.get('transcribe', p['mode'] != 'edit')), speechLanguage=language_mode(body))
        name = body.get('name') or p['name']
        if 'sources' in body:
            sources = body['sources']
            if (not isinstance(sources, list) or not sources or 'source' in body or body.get('split') or
                    body.get('describe') or (requested_project and requested_project['mode'] != 'edit')):
                raise HTTPException(400, 'Выберите ролики для импорта отдельными сценами.')
            clips = []
            for item in sources:
                if (not isinstance(item, dict) or not isinstance(item.get('source'), str) or
                        not isinstance(item.get('name'), str) or not item['name'].strip()):
                    raise HTTPException(400, 'Проверьте список роликов.')
                media_ref = ref(item['source'])
                if 'assetId' not in media_ref:
                    raise HTTPException(400, 'Загрузите ролики на сервер.')
                media.path(account, media_ref)
                metadata = media.record(account, media_ref['assetId'])['metadata']
                if not metadata.get('width') or not metadata.get('durationMs'):
                    raise HTTPException(400, f"«{item['name']}». В файле отсутствует видеодорожка.")
                clips.append(dict(media=media_ref, name=item['name']))
            import_request.update(sources=clips, split=False, describe=False)
            name = f'{name} · видео {len(clips)}'
        else:
            source = body.get('source')
            if not isinstance(source, str):
                raise HTTPException(400, 'Выберите загруженный исходник.')
            media_ref = ref(source)
            media.path(account, media_ref)
            import_request.update(media=media_ref, name=body.get('name'))
        if manual_import:
            import_request.update(split=False, describe=False, transcribe=False)
        elif document := settings.get('_studio'):
            for field, role in (('split', 'splitter'), ('describe', 'local-vision'), ('transcribe', 'transcription')):
                entry = document['models'].get(SERVICE_IDS[role])
                if import_request[field] and not model_enabled(document, entry):
                    if body.get(field) is True:
                        raise HTTPException(409, 'Модель локальной обработки отключена.')
                    import_request[field] = False
            if not import_request['split']:
                import_request['describe'] = False
        jobs = [dict(kind='analyze', projectId=p['id'], sceneId='', name=name, revision=0,
                     request=import_request,
                     spec=dict(kind='analyze', model='PyAV · TransNetV2' if import_request['split'] else 'FFmpeg', resolution=p['resolution'], seconds=0,
                               script='', start='', end='', style='', refs=[]))]
        if manual_import:
            jobs[0]['manualImport'] = True
        rows = []
    elif body.get('kind') == 'continuity':
        from .continuity import plan_job
        jobs, rows = [plan_job(p, media, account)], []
        if (analysis := role_id(settings, 'frame-composition')) and (reader := snapshot_profile(settings, analysis)):
            jobs[0]['inferenceProfiles'] = {'frame-composition': reader}
    elif body.get('kind') == 'motion':
        from .motion_guide import plan_job
        job = plan_job(p, body, settings, w['jobs'])
        jobs = [job]
        rows = [dict(sceneId=s['id'], name=s['name'], seconds=s['seconds'], reason='', modelId=job['spec']['model'])
                for s in job['request']['targets']]
    elif body.get('kind') == 'transcribe':
        source = body.get('source','')
        language = language_mode(body)
        if not isinstance(source, str):
            raise HTTPException(400, 'Выберите загруженный исходник.')
        media_ref = ref(source)
        selected = target_scene_ids(p, body)
        targets = [dict(id=s['id'], start=s['source']['start'], duration=s['source']['duration'],
                        previous=fingerprint(s.get('dialogue')))
                   for s in p['scenes'] if (selected is None or s['id'] in selected) and
                   (s.get('source') or {}).get('url') == source and not (s.get('dialogue') or {}).get('edited')]
        if 'assetId' not in media_ref or not targets:
            raise HTTPException(409, 'Для этого исходника нет планов без ручных правок реплик.')
        media.path(account, media_ref)
        if not runtime_models(settings.get('_studio'), config.runtime)['transcription']:
            raise HTTPException(409, 'Подключите локальную модель распознавания речи.')
        jobs = [dict(kind='transcribe', projectId=p['id'], sceneId='', name=p['name'] + ' · речь исходника', revision=0,
                     speechSource=source, request=dict(media=media_ref,targets=targets,speechLanguage=language),
                     spec=dict(kind='transcribe',model='Whisper',resolution=p['resolution'],seconds=0,script='',start='',end='',style='',refs=[]))]
        rows = []
    else:
        rows, jobs = plan(w, p, body, settings, config, retry_job=retry_job, audio_length=audio_length)

    if not rows:
        rows = [dict(sceneId=job.get('sceneId') or job.get('lookTarget', {}).get('sceneId') or None,
                     name=job['name'], stage=job['kind'], seconds=job['spec']['seconds'],
                     reason='', quote=job.get('quote')) for job in jobs]
        for row, job in zip(rows, jobs):
            if profile := profile_for(settings, job['spec'].get('model')):
                row['modelId'] = profile['id']
            if job.get('folderSoundTarget'):
                row['stage'] = 'music' if job['spec']['audioRole'] == 'music' else 'ambience'
    for job in jobs:
        for image in [*job['request'].get('images', []), *job['request'].get('visualReferences', [])]:
            if 'media' in image:
                media.path(account, image['media'])
        for field in ('speechAudio', 'referenceAudio', 'referenceVideo'):
            if material := job['request'].get(field):
                media.path(account, material.get('audio') or material['video'])
    for job in jobs:
        if 'inferenceProfiles' not in job:
            capture_job_profiles(job, settings)
    return rows, jobs


def require_job_access(config, body):
    requested_project = body.get('newProject')
    manual_import = (config.manual_only and config.manual_video_import and body.get('kind') == 'analyze'
                     and body.get('split', False) is False and not body.get('describe') and not body.get('transcribe')
                     and (requested_project is None or isinstance(requested_project, dict) and requested_project.get('mode') == 'edit'))
    if body.get('kind') != 'export' and not manual_import:
        config.require_automation()
    return manual_import


def submit_jobs(store, media, vault, account, body, *, guard=None, agent=False, look_reference_job=None, wizard_turn_id=None):
    if 'includePrompts' in body:
        body = {key: value for key, value in body.items() if key != 'includePrompts'}
    config = store.config
    manual_import = require_job_access(config, body)
    token = body.get('requestId')
    try:
        namespace = uuid.UUID(token)
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(400, 'Некорректный requestId.')
    digest = fingerprint([body, look_reference_job] if look_reference_job else body)
    with store.transaction() as db:
        settings = vault.read(account, db)
        if guard:
            guard(db)
        if db.execute('SELECT 1 FROM deleted_projects WHERE owner=? AND project=?', (account, body.get('projectId'))).fetchone():
            raise HTTPException(410, 'Проект удалён.')
        prior = db.execute('SELECT * FROM submissions WHERE id=?', (token,)).fetchone()
        if prior:
            if prior['owner'] != account or prior['signature'] != digest:
                raise HTTPException(409, 'requestId уже использован.')
            return json.loads(prior['receipt'])
        if agent:
            body = agent_job_request(body)
        shared = body.get('kind') == 'voice-sample' or body.get('operation') in ('folder-sound', 'look')
        w = store.workspace(account, db, job_project=None if shared else body.get('projectId'))['workspace']
        p = prepare_project(w, body, settings, config)
        if agent:
            body = agent_project_job(p, body, config, settings)
        body = project_video_job(w, p, body, settings, config)
        retry_job = frame_retry(w, p, body)
        rows, jobs = prepare_jobs(w, p, body, settings, config, media, account, manual_import,
                                  retry_job=retry_job, audio_length=scene_audio_length(media, account))
        if body.get('planToken') and body['planToken'] != plan_token(rows, jobs):
            raise HTTPException(409, 'Таймлайн изменился. Проверьте обновлённый список заданий.')
        if body.get('operation') == 'single' and not jobs:
            raise HTTPException(409, rows[0]['reason'] if rows else 'Сцена недоступна.')
        if body.get('kind') == 'voiceover' and body.get('operation') == 'batch':
            if not jobs:
                raise HTTPException(409, 'В этом пакете нет заданий к запуску.')
            if any(job['kind'] == 'voiceover' for job in jobs):
                p['voiceLanguage'] = body.get('targetLanguage', 'original')
        if body.get('kind') == 'continuity':
            prior = next((j for j in w['jobs'] if j.get('continuitySourceKey') == jobs[0]['continuitySourceKey']
                          and j['kind'] == 'continuity' and j['status'] in ('queued', 'running', 'done')), None)
            if prior:
                receipt = dict(ids=[prior['id']], count=1, skipped=0)
                db.execute('INSERT INTO submissions VALUES(?,?,?,?)', (token, account, digest, json.dumps(receipt)))
                return receipt
        if body.get('kind') == 'transcribe':
            source, language = body.get('source', ''), jobs[0]['request']['speechLanguage']
            active = db.execute("""SELECT id,document FROM jobs WHERE owner=? AND state IN ('queued','running')
                AND json_extract(document,'$.kind')='transcribe' AND json_extract(document,'$.projectId')=?
                AND json_extract(document,'$.speechSource')=?""", (account, p['id'], source)).fetchone()
            if active:
                active_request = json.loads(active['document'])['request']
                if active_request.get('speechLanguage', 'auto') != language:
                    raise HTTPException(409, 'Для этого исходника выполняется распознавание с другим выбором языка.')
                if any(target not in active_request['targets'] for target in jobs[0]['request']['targets']):
                    raise HTTPException(409, 'Для этого исходника уже выполняется распознавание другого набора сцен.')
                receipt = dict(ids=[active['id']], count=1, skipped=0)
                db.execute('INSERT INTO submissions VALUES(?,?,?,?)', (token, account, digest, json.dumps(receipt)))
                return receipt
        ids = []
        if any(job.get('continuityReferences') for job in jobs):
            from .route_frames import attach_frame_dependencies
            attach_frame_dependencies(jobs, namespace)
        first_in_scene = {}
        voice_in_scene = {}
        previous_voice = None
        for index, job in enumerate(jobs):
            job_id = str(uuid.uuid5(namespace, str(index)))
            timestamp = now()
            job.update(id=job_id, status='queued', phase='queued', time=timestamp, createdAt=timestamp, batchId=token)
            if wizard_turn_id:
                job['wizardTurnId'] = wizard_turn_id
            if job['kind'] == 'video' and body.get('operation') == 'single':
                job['runNext'] = True
            if job['kind'] == 'voiceover':
                if previous_voice:
                    job['dependsOn'] = [previous_voice]
                previous_voice = voice_in_scene[job['sceneId']] = job_id
            if job['request'].pop('waitForBatchVoice', False):
                dependency = voice_in_scene[job['sceneId']]
                job['request']['voiceJob'] = dependency
                job['dependsOn'] = [dependency]
            if job.get('dependsOn'):
                if job['kind'] == 'voiceover':
                    job.update(phase='waiting_cast', progress='Ожидаем голоса предыдущей сцены')
                elif job['spec'].get('voiceSync'):
                    job.update(phase='waiting_voice', progress='Синхронизация начнётся после озвучки')
                else:
                    job.update(phase='waiting_frames',progress='Ожидает готовности ключевых кадров')
            if (job['kind'] == 'image' and not job.get('lookTarget') and not job['spec'].get('continuityGuide')
                    and body.get('linkFirstFrame') is True):
                if job['spec']['slot'] == 'first':
                    first_in_scene[job['sceneId']] = job_id
                elif job['sceneId'] in first_in_scene:
                    job['referenceJob'] = first_in_scene[job['sceneId']]
            if look_reference_job and (target := job.get('lookTarget')):
                from .prompts import LOOK_CONTINUITY, prompt_text
                prior_look = store.job(look_reference_job, account, db)['value']
                if (prior_look['projectId'] != p['id'] or prior_look.get('lookTarget', {}).get('visualId') != target['visualId']
                        or prior_look['lookTarget'].get('replaceLookId') == target.get('replaceLookId')):
                    raise HTTPException(409, 'Исходный ракурс изменился.')
                job.update(referenceJob=look_reference_job, phase='waiting_reference', progress='Ожидаем основной ракурс')
                job['request']['prompt'] += '\n' + prompt_text(settings, 'look-continuity', LOOK_CONTINUITY, job['spec']['model'])
            elif job.get('referenceJob'):
                job['phase'] = 'waiting_first'
            db.execute('INSERT INTO jobs(id,owner,state,document,created) VALUES(?,?,?,?,?)',
                       (job_id, account, 'queued', json.dumps(job, ensure_ascii=False), timestamp))
            ids.append(job_id)
        if retry_job:
            abandon_submission(retry_job)
            db.execute('UPDATE jobs SET state=?,document=? WHERE id=?',
                       (retry_job['status'], json.dumps(retry_job, ensure_ascii=False), retry_job['id']))
        skipped = sum(bool(r.get('reason')) for r in rows) if body.get('kind') == 'motion' or any(j.get('timelineScenes') for j in jobs) else max(0, len(rows) - len(ids))
        receipt = dict(ids=ids, count=len(ids), skipped=skipped)
        db.execute('INSERT INTO submissions VALUES(?,?,?,?)', (token, account, digest, json.dumps(receipt)))
        if jobs:
            event(w, 'Добавлено в очередь', f"{p['name']} · заданий {len(ids)}", p['id'])
            store.write_workspace(account, w, db)
        return receipt
