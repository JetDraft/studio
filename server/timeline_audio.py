"""Generate a film-length soundtrack and cut it on the montage's frame boundaries."""
import re
import uuid
import wave
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import HTTPException

from .dialogue import speech_configured, transcript
from .inference import step_model
from .media import audible_recording, ffmpeg, inspect, inspect_generated_audio, process, reject_generated_audio
from .model_catalog import role_id, role_ready, snapshot_profile
from .providers import AMBIENCE_MODEL, AMBIENCE_PROMPT_LIMIT, audio_duration_ms, effect_options, quote
from .runpod_speech import recording_file, speech_step as runpod_speech_step
from .soundtrack import ambience_inputs_match, ambience_job, plan_audio_first, record_effect
from .store import now
from .studio import fingerprint, key, ref
from .voice_catalog import (ELEVEN_SPEECH_MODEL, EMOTIVE_SPEECH_MODELS, MINIMAX_SPEECH_MODELS, REFERENCE_SPEECH_MODEL,
                            RUNPOD_CHATTERBOX_MODEL, RUNPOD_QWEN_MODEL, RUNPOD_SPEECH_MODELS, RUNWARE_SPEECH_MODEL,
                            SPEECH_LANGUAGES, SPEECH_MODEL, SPEECH_MODELS, VOICES)
from .voiceover import (COMPLETED_STEP, actor_for, canonical, cast_key, check_recording, eleven_voice, fal_step, natural_timing, plan_lines,
                        record_reference, reference_role, render_voice_file, runware_speech_filters, runware_speech_step, scene_take,
                        uses_voice_sample, voice_inputs_match)

RATE = 48000
BYTES_PER_FRAME = 4
PAUSE_MARKERS = {**dict.fromkeys(MINIMAX_SPEECH_MODELS, ' <#2.7#> '), ELEVEN_SPEECH_MODEL: ' <break time="2.7s" /> '}


def layout(project):
    return [dict(id=scene['id'], takeId=scene.get('takeId', ''),
                 frames=max(1, round((scene_take(scene) or {}).get('duration', scene['seconds']) * 24)))
            for scene in project['scenes']]


def plan_timeline_audio(workspace, project, body, settings, config, target, audio_length):
    scenes = project['scenes']
    prompt = body.get('ambiencePrompt', '')
    if not isinstance(prompt, str) or len(prompt) > AMBIENCE_PROMPT_LIMIT:
        raise HTTPException(400, 'Описание атмосферы вмещает до 450 символов.')
    options = dict(body, ambiencePrompt='')
    rows, children = plan_audio_first(workspace, project, options, settings, config, scenes, target, audio_length)
    cuts = layout(project)
    total = sum(cut['frames'] for cut in cuts) / 24
    if total * RATE * BYTES_PER_FRAME > 2**32 - 4096:
        raise HTTPException(400, 'Дорожка превышает допустимый размер WAV. Разделите таймлайн на части.')
    jobs = []
    for kind, stage, title in (('voiceover', 'voice', 'Озвучка'), ('audio', 'ambience', 'Атмосфера')):
        stage_rows = [row for row in rows if row['stage'] == stage]
        group = [child for child in children if child['kind'] == kind]
        if not stage_rows:
            continue
        pending = 'Озвучка уже в очереди' if stage == 'voice' else 'Атмосфера уже в очереди'
        if any(row['reason'] == pending for row in stage_rows):
            for row in stage_rows:
                row.update(reason='Дождитесь завершения аудиозаданий на таймлайне', quote=None)
            continue
        if stage == 'ambience' and (group or prompt.strip() and role_ready(settings, 'effects', AMBIENCE_MODEL)):
            # A continuous atmosphere fills gaps even in scenes that have no script.
            for scene, row in zip(scenes, stage_rows, strict=True):
                if row['reason'] == 'Нужно описание атмосферы или сцены':
                    group.append(ambience_job(project, scene, settings, config, replace_native_audio=False))
                    row.update(reason='', quote=None)
        if not group:
            continue
        slots = {child['sceneId']: child['revision'] for child in group}
        request = dict(cuts=cuts, children=group)
        spec = dict(group[0]['spec'], seconds=total)
        price = None
        if stage == 'ambience':
            # This path renders the author's explicit uniform bed; automatic spotting lives in sound_design.
            description = prompt.strip()
            model = role_id(settings, 'effects', AMBIENCE_MODEL)
            template = (snapshot_profile(settings, model) or {}).get('templateId', model)
            duration_ms = audio_duration_ms(template, round(total * 1000))
            native = dict(model=model, prompt=description, durationMs=duration_ms, soundtrack=True,
                          loop=total * 1000 > duration_ms, audioRole='effects', **effect_options(body))
            request['native'] = native
            spec['script'] = description
            price = quote('audio', native, settings, config.runtime)
            first = True
            for row in stage_rows:
                if row['sceneId'] in slots:
                    row.update(quote=price if first else None, sharedTrack=not first)
                    first = False
        else:
            quotes = [row.get('quote') or {} for row in stage_rows if row['sceneId'] in slots]
            if quotes and all(item.get('amount') is not None for item in quotes):
                price = dict(quotes[0], amount=round(sum(item['amount'] for item in quotes), 5))
        job = dict(kind=kind, projectId=project['id'], sceneId='', revision=0, provider=group[0]['provider'],
                   name=f'{title} · весь таймлайн', spec=spec, request=request,
                   timelineScenes=slots, inputSignature=fingerprint(request))
        if price:
            job['quote'] = price
        jobs.append(job)
    return rows, jobs


def input_change(project, request):
    if not project:
        return 'Проект удалён.'
    if 'story' in request:
        from .sound_design import story_snapshot
        if story_snapshot(project, request.get('scoreVersion', 1)) != request['story']:
            return 'Изменился сценарий, порядок сцен или монтаж звуковой дорожки.'
    elif layout(project) != request['cuts']:
        return 'Изменились порядок сцен, длительность или выбранные видеодубли.'
    scenes = {scene['id']: scene for scene in project['scenes']}
    for child in request['children']:
        scene = scenes[child['sceneId']]
        if child['kind'] == 'voiceover':
            if not voice_inputs_match(project, scene, child):
                return f'«{scene["name"]}» — изменились реплики, голоса или настройки речи.'
        elif (not ambience_inputs_match(project, scene, child['inputSignature']) or
              scene['mix'][child['spec'].get('audioRole', 'ambience')]['url'] != child['previousAudio']):
            return f'«{scene["name"]}» — изменились описание или звуковая дорожка.'
    return ''


def inputs_match(project, request):
    return not input_change(project, request)


def initialize_wav(handle):
    handle.setparams((2, 2, RATE, 0, 'NONE', 'not compressed'))


def copy_frames(source, target, frames, check):
    while frames:
        check()
        block = min(RATE, frames)
        data = source.readframes(block) if source else b''
        target.writeframesraw(data.ljust(block * BYTES_PER_FRAME, b'\0'))
        frames -= block


def save_wav(media, owner, path, title, *, timeline_music=False):
    metadata = inspect(path)
    if timeline_music:
        metadata['timelineMusic'] = True
    return key(media.save(owner, path, title + '.wav', 'audio/wav', metadata))


def repeat_ambience(source, master, frames, folder, check):
    with wave.open(str(source), 'rb') as raw:
        length = raw.getnframes()
    if not length:
        raise ValueError('Провайдер вернул пустую дорожку атмосферы.')
    loop = source
    if length < frames:
        fade = min(round(.4 * RATE), length // 5)
        if fade:
            loop = folder / 'loop.wav'
            graph = (f'asplit=3[m][t][h];[m]atrim=start_sample={fade}:end_sample={length-fade},asetpts=PTS-STARTPTS[mid];'
                     f'[t]atrim=start_sample={length-fade},asetpts=PTS-STARTPTS[tail];'
                     f'[h]atrim=end_sample={fade},asetpts=PTS-STARTPTS[head];'
                     f'[tail][head]acrossfade=ns={fade}[blend];[mid][blend]concat=n=2:v=0:a=1[out]')
            ffmpeg(['-i', source, '-filter_complex', graph, '-map', '[out]', '-c:a', 'pcm_s16le', loop], check=check)
    ffmpeg(['-stream_loop', '-1', '-i', loop, '-af', f'atrim=end_sample={frames}', '-c:a', 'pcm_s16le', master], check=check)


def generate_ambience(row, context, engine, native, master, frames, folder):
    context.patch(dict(progress='Генерируем общую дорожку атмосферы'))
    response = record_effect(engine, row, context, 'timeline-ambience', native, fal_step)
    raw = engine.media.download(row['owner'], response['audio']['url'], 'audio', context.check)
    decoded = folder / 'ambience.wav'
    try:
        inspect_generated_audio(raw, context)
        ffmpeg(['-i', raw, '-map', '0:a:0', '-ar', RATE, '-ac', 2, '-c:a', 'pcm_s16le', decoded], check=context.check)
        if not audible_recording(decoded, 'ambience', native['durationMs'], context.check):
            reject_generated_audio(context)
        repeat_ambience(decoded, master, frames, folder, context.check)
    finally:
        raw.unlink(missing_ok=True)


def speech_groups(lines, synthesis):
    groups = []
    for scene_id, line, profile in lines:
        language = line['language']
        preset = profile.get('preset') if profile.get('language') == language else None
        line['voice'] = preset or line['voice']
        endpoint = synthesis['model']
        if uses_voice_sample(profile, language):
            endpoint = REFERENCE_SPEECH_MODEL
        if endpoint in SPEECH_LANGUAGES and language not in SPEECH_LANGUAGES[endpoint]:
            raise ValueError(f'{SPEECH_MODELS[endpoint][0]} не поддерживает язык «{language}».')
        voice = eleven_voice(line, profile) if endpoint == ELEVEN_SPEECH_MODEL else line['voice']
        emotion = (synthesis['emotion'] or line['emotion']) if endpoint in (*EMOTIVE_SPEECH_MODELS, RUNWARE_SPEECH_MODEL) else ''
        contract = endpoint, language, voice, emotion
        delimiter = PAUSE_MARKERS.get(endpoint)
        size = len(line['text']) + len(delimiter or '')
        if (delimiter and groups and groups[-1][0] == contract and len(groups[-1][1]) < 12
                and groups[-1][2] + size <= 5000):
            old, items, count = groups[-1]
            items.append((scene_id, line, profile))
            groups[-1] = (old, items, count + size)
        else:
            groups.append((contract, [(scene_id, line, profile)], size))
    return groups


def speech_bounds(path, count, check):
    with wave.open(str(path), 'rb') as track:
        length = track.getnframes()
    if not length:
        raise ValueError('Провайдер вернул пустую дорожку речи.')
    if count == 1:
        return [(0, length)]
    metadata = process(['ffmpeg', '-nostdin', '-v', 'error', '-i', str(path), '-af',
                        'silencedetect=noise=-43dB:d=1.7,ametadata=mode=print:file=-', '-f', 'null', '-'], check=check)
    starts = []
    gaps = []
    for field, value in re.findall(r'lavfi.silence_(start|end)=([\d.]+)', metadata.decode()):
        at = round(float(value) * RATE)
        if field == 'start':
            starts.append(at)
        elif starts:
            start = starts.pop()
            if start > RATE // 10 and at < length - RATE // 10 and at - start >= 1.7 * RATE:
                gaps.append((start, at))
    if len(gaps) != count - 1:
        return None
    margin = round(.04 * RATE)
    return list(zip([0, *(end - margin for _, end in gaps)], [*(start + margin for start, _ in gaps), length], strict=True))


def align_recognized_words(media, owner, source, path, items, language, context):
    if not speech_configured(media.runtime_for(owner)):
        return None
    material = ref(source)
    digest = media.record(owner, material['assetId'])['sha256']
    info = inspect(path)
    doc = transcript(media, owner, material, info, digest, context, language)
    words = [(canonical(word['text']), word) for phrase in doc['phrases'] for word in phrase['words']]
    words = [(token, word) for token, word in words if token]
    cursor, bounds = 0, []
    for _, line, _ in items:
        expected = canonical(line['text'])
        start = cursor
        found = ''
        while cursor < len(words) and len(found) < len(expected):
            found += words[cursor][0]
            cursor += 1
        if not found or found != expected:
            return None
        bounds.append((round(words[start][1]['start'] * RATE), round(words[cursor - 1][1]['end'] * RATE)))
    if cursor != len(words) or any(end > start for (_, end), (start, _) in zip(bounds, bounds[1:])):
        return None
    with wave.open(str(path), 'rb') as audio:
        length = audio.getnframes()
    margin = round(.025 * RATE)
    cuts = [0, *((end + start) // 2 for (_, end), (start, _) in zip(bounds, bounds[1:])), length]
    return [(max(cuts[index], start - margin), min(cuts[index + 1], end + margin))
            for index, (start, end) in enumerate(bounds)]


def record_group(row, context, engine, synthesis, contract, items, index, folder, *, suffix='', verify=True):
    endpoint, language, voice, emotion = contract
    owner, media = row['owner'], engine.media
    state = context.state()
    recorded = state.get('timelineSpeech', {})
    group_key = str(index) + suffix
    if group_key in recorded:
        return recorded[group_key]
    source = state.get('timelineRawSpeech', {}).get(group_key)
    line, profile = items[0][1:]
    by_sample = endpoint == REFERENCE_SPEECH_MODEL
    role = reference_role(state, media, owner, line, profile) if by_sample else 'speech'
    if not source:
        context.patch(dict(progress=f'Записываем общий отрезок речи {index + 1}'))
        step = 'timeline-speech-' + group_key
        if not by_sample:
            native_model = step_model(context, role, endpoint)
        if by_sample:
            reply = record_reference(engine, row, context, step, role, line, profile)
        elif endpoint == RUNWARE_SPEECH_MODEL:
            text = PAUSE_MARKERS[endpoint].join(item[1]['text'] for item in items)
            reply = runware_speech_step(engine, row, context, step, text, voice, language)
        elif endpoint in RUNPOD_SPEECH_MODELS:
            reply = runpod_speech_step(engine, row, context, step, endpoint, line['text'], voice, language,
                                       emotion, synthesis['speed'], character=line['character'])
        else:
            text = PAUSE_MARKERS[endpoint].join(item[1]['text'] for item in items)
            body = engine.audio_body(dict(model=endpoint, prompt=text, voice=voice, emotion=emotion,
                                          language=language if endpoint == ELEVEN_SPEECH_MODEL else VOICES[language][0],
                                          speed=synthesis['speed']), 'fal')
            if endpoint == SPEECH_MODEL:
                body['audio_setting']['bitrate'] = 256000
                body['normalization_setting'] = dict(enabled=True, target_loudness=-18, target_peak=-1)
            reply = fal_step(engine, row, context, step, native_model, body)
        raw = recording_file(media, owner, reply, context.check)
        decoded = folder / f'speech-{index}.wav'
        try:
            args = ['-i', raw, '-map', '0:a:0', '-ar', RATE, '-ac', 2]
            if endpoint == RUNWARE_SPEECH_MODEL:
                args.extend(['-af', ','.join(runware_speech_filters(synthesis['speed']))])
            elif endpoint in (REFERENCE_SPEECH_MODEL, RUNPOD_CHATTERBOX_MODEL, RUNPOD_QWEN_MODEL):
                args.extend(['-af', f'atempo={synthesis["speed"]}'])
            ffmpeg([*args, '-c:a', 'pcm_s16le', decoded], check=context.check)
        finally:
            raw.unlink(missing_ok=True)
        source = save_wav(media, owner, decoded, f'Общая запись речи {index + 1}')
        context.patch(dict(COMPLETED_STEP, timelineRawSpeech={**state.get('timelineRawSpeech', {}), group_key: source}))
    decoded = media.path(owner, ref(source))
    bounds = speech_bounds(decoded, len(items), context.check)
    if bounds is None:
        bounds = align_recognized_words(media, owner, source, decoded, items, language, context)
    if not bounds:
        fragments = []
        for number, item in enumerate(items):
            fragments.extend(record_group(row, context, engine, synthesis, contract, [item], index, folder,
                                          suffix=f'-line-{number}'))
        context.patch(dict(timelineSpeech={**context.state().get('timelineSpeech', {}), group_key: fragments}))
        return fragments
    fragments = []
    with wave.open(str(decoded), 'rb') as original:
        for number, ((scene_id, line, _), (start, end)) in enumerate(zip(items, bounds, strict=True), 1):
            destination = folder / f'line-{index}-{number}.wav'
            with wave.open(str(destination), 'wb') as output:
                initialize_wav(output)
                original.setpos(start)
                copy_frames(original, output, end - start, context.check)
            saved = dict(line, url=save_wav(media, owner, destination, f'Реплика {index+1}.{number}'),
                         duration=(end - start) / RATE)
            if endpoint not in MINIMAX_SPEECH_MODELS:
                saved['voiceModel'] = ((state.get('inferenceProfiles') or {}).get(role, {}).get('templateId', endpoint)
                                       if by_sample else endpoint)
            fragments.append([scene_id, saved])
    if speech_configured(media.runtime_for(owner)):
        for number, (_, line) in enumerate(fragments):
            material = ref(line['url'])
            warning = check_recording(media, owner, line, material, media.record(owner, material['assetId'])['metadata'], context)
            if warning and verify:
                replacement = record_group(row, context, engine, synthesis, contract, [items[number]], index, folder,
                                           suffix=f'{suffix}-retake-{number}', verify=False)
                fragments[number] = replacement[0]
            elif warning:
                line['warning'] = warning
    context.patch(dict(COMPLETED_STEP, timelineSpeech={**context.state().get('timelineSpeech', {}), group_key: fragments}))
    return fragments


def generate_speech(row, context, engine, request, master, folder):
    owner, media = row['owner'], engine.media
    children = {child['sceneId']: child for child in request['children']}
    synthesis = next(iter(children.values()))['request']['synthesis']
    cast, planned = {}, []
    for index, cut in enumerate(request['cuts']):
        child = children.get(cut['id'])
        if not child:
            continue
        native = child['request']
        actors = native['inputs']['actors']
        local_row = dict(row, value=child)
        lines = plan_lines(local_row, context, engine, native['inputs'], native['target'], native['inputs']['seconds'],
                           soundtrack=True, checkpoint=f'timelinePlan_{index}', timeline_cast=cast)
        for line in sorted(lines, key=lambda item: item['start']):
            actor = actor_for(actors, line['character']) or {}
            profile = actor.get('voice') or {}
            cast[cast_key(actors, line['character'], line['language'])] = (
                profile.get('preset') if profile.get('language') == line['language'] else None) or line['voice']
            planned.append((cut['id'], line, profile))
    by_scene = {}
    for index, (contract, items, _) in enumerate(speech_groups(planned, synthesis)):
        for scene_id, line in record_group(row, context, engine, synthesis, contract, items, index, folder):
            by_scene.setdefault(scene_id, []).append(line)
    context.patch(dict(phase='rendering', progress='Собираем дорожку речи'))
    recordings = {}
    with wave.open(str(master), 'wb') as output:
        initialize_wav(output)
        for cut in request['cuts']:
            scene_id = cut['id']
            frames = cut['frames'] * (RATE // 24)
            seconds = frames / RATE
            lines = by_scene.get(scene_id)
            if not lines:
                copy_frames(None, output, frames, context.check)
                continue
            lines, _ = natural_timing(lines, seconds, synthesis['pause'])
            factor = min(1, seconds / lines[-1]['end'])
            if factor < 1:
                lines = [dict(line, start=line['start'] * factor, end=line['end'] * factor) for line in lines]
            destination = folder / 'speech-segment.wav'
            render_voice_file(media, owner, lines, seconds, destination, context.check, stereo=True)
            with wave.open(str(destination), 'rb') as segment:
                copy_frames(segment, output, frames, context.check)
            recordings[scene_id] = dict(target=children[scene_id]['request']['target'], seconds=seconds, lines=lines,
                                        synthesis=synthesis, sourceSignature=children[scene_id]['inputSignature'])
    return recordings


def generate_timeline_audio(row, context, engine):
    state = context.state()
    owner, media = row['owner'], engine.media
    request = state['request']
    workspace = engine.store.workspace(owner)['workspace']
    project = next((item for item in workspace['projects'] if item['id'] == state['projectId']), None)
    change = input_change(project, request)
    if change and not (state.get('providerTaskId') or state.get('submissionAttempted')):
        return {'stale': True, 'reason': change}
    frames = sum(cut['frames'] * (RATE // 24) for cut in request['cuts'])
    with TemporaryDirectory(dir=media.config.data / 'tasks') as temporary:
        folder = Path(temporary)
        if 'story' in request:
            from .sound_design import render_beds
            return render_beds(row, context, engine, request, folder)
        master = folder / 'master.wav'
        if state['kind'] == 'voiceover':
            recordings = generate_speech(row, context, engine, request, master, folder)
            title = 'Озвучка'
        else:
            generate_ambience(row, context, engine, request['native'], master, frames, folder)
            recordings = {}
            title = 'Атмосфера'
        context.patch(dict(phase='rendering', progress='Нарезаем общую дорожку по монтажным склейкам'))
        material = save_wav(media, owner, master, title + ' всего таймлайна')
        clips = {}
        with wave.open(str(media.path(owner, ref(material))), 'rb') as source:
            offset = 0
            for cut in request['cuts']:
                length = cut['frames'] * (RATE // 24)
                scene_id = cut['id']
                if scene_id in state['timelineScenes'] and (state['kind'] == 'audio' or scene_id in recordings):
                    source.setpos(offset)
                    path = folder / 'cut.wav'
                    with wave.open(str(path), 'wb') as target:
                        initialize_wav(target)
                        copy_frames(source, target, length, context.check)
                    clips[scene_id] = save_wav(media, owner, path, title + ' сцены')
                offset += length
        return dict(master=material, clips=clips, recordings=recordings)


def apply_timeline_audio(workspace, parent, result):
    from .studio import apply_result

    project = next((item for item in workspace['projects'] if item['id'] == parent['projectId']), None)
    request = parent['request']
    durations = {cut['id']: cut['frames'] / 24 for cut in request['cuts']}
    change = result.get('reason') or input_change(project, request)
    matches = not result.get('stale') and not change
    if not matches:
        summary = 'Запись сохранена в очереди' if result.get('master') else 'Сборка дорожки остановлена'
        parent.update(status='stale', progress=' '.join((summary + '.', change)).strip())
    if not result.get('master'):
        return []
    parent.update(output=result['master'], duration=parent['spec']['seconds'])
    children = []
    for candidate in request['children']:
        scene_id = candidate['sceneId']
        role = candidate['spec'].get('audioRole', 'ambience')
        ident = str(uuid.uuid5(uuid.UUID(parent['id']), scene_id + '/' + role if 'layers' in result else scene_id))
        child = dict(candidate, id=ident, timelineParent=parent['id'], batchId=parent.get('batchId'),
                     status=parent['status'], phase='done', time=parent['time'], finishedAt=parent['finishedAt'])
        child.pop('quote', None)
        child['spec'] = dict(child['spec'], seconds=durations[scene_id])
        clip = (result['layers'][role] if 'layers' in result else result['clips']).get(scene_id)
        if child['kind'] == 'voiceover':
            voice = result['recordings'].get(scene_id)
            if matches:
                archived = apply_result(workspace, child, dict(track=clip, voiceover=voice or {}, silent=not clip))
                if archived:
                    children.append(archived)
            elif voice:
                child.update(output=clip, duration=voice['seconds'], recording=dict(voice, track=clip))
        elif clip:
            if matches:
                apply_result(workspace, child, {'sound': {'media': ref(clip), 'durationMs': round(durations[scene_id] * 1000)}})
            else:
                child.update(output=clip, duration=durations[scene_id])
        elif matches and 'layers' in result:
            scene = next(s for s in project['scenes'] if s['id'] == scene_id)
            scene['mix'][role].update(url='', name='', offset=0)
            child.update(progress='По сценарию здесь пауза', appliedAt=now())
        children.append(child)
    if matches:
        parent['appliedAt'] = now()
    return children
