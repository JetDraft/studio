"""Match a saved scene voice track to the visible mouth in a video take."""
import math
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID, uuid5

from fastapi import HTTPException

from .inference import scoped_credentials, step_model
from .media import ffmpeg, film_filter, inspect, retime_video
from .model_catalog import role_ready
from .store import blocks_generation
from .studio import fingerprint, ref
from .voiceover import COMPLETED_STEP, fal_step, render_voice_file, scene_take, voice_inputs_match
from .voice_picture import FPS, align_picture, character_looks, confirmed_face, generated_take, ground_picture_faces, picture_key, visible_line
from .speaker_coverage import coverage_options, fit_coverage, recorded_coverage
from .voice_review import compensate_lag, review_timing, tracked_lip_edits


ENDPOINT = 'fal-ai/sync-lipsync/v3'


def sync_inputs(scene, *, soundtrack=False):
    takes = scene['takes']
    if soundtrack:
        take = scene_take(scene, original=True) or scene.get('source') or scene_take(scene)
    else:
        take = next((t for t in takes if t['id'] == scene.get('previewTakeId')), None)
        take = take or scene_take(scene) or (takes[-1] if takes else None)
    layer = scene['mix']['voice']
    data = dict(take=take, track=layer['url'], offset=layer.get('offset', 0),
                voiceVersion=fingerprint(scene.get('voiceover')), revision=scene['revision'])
    if soundtrack:
        data['selection'] = scene['takeId']
        data['voiceEnabled'] = not layer['muted'] and bool(layer['gain'])
    return data


def make_sync_job(project, scene, data, delay, *, soundtrack=False):
    take = data['take']
    request = dict(data, delayMs=delay, audioReset=scene.get('audioReset', 0))
    if not delay and generated_take(take, scene.get('source')):
        request.update(pictureSync=True, groundFaces=True, fitPicture=True)
    if 'id' in take:
        request['parentVersion'] = take.get('version', scene['takes'].index(take) + 1)
    if soundtrack:
        request['soundtrack'] = True
    return dict(kind='video', projectId=project['id'], sceneId=scene['id'], provider='fal',
                name=scene['name'] + ' · синхронизация губ', revision=scene['revision'],
                inputSignature=fingerprint(data), request=request,
                spec=dict(kind='video', voiceSync=True, model='Sync-3', seconds=take['duration'],
                          resolution=project['resolution'], selection=scene['takeId'], start=take['poster'], end='',
                          script='', style='', refs=[]))


def install_synced_audio(scene, job, audio):
    track, seconds = audio['track'], audio['seconds']
    request = job['request']
    voice = scene.get('voiceover') or {}
    recording = None
    if voice.get('track') == request['track']:
        lines = audio.get('lines')
        if lines is None:
            shift = request['delayMs'] / 1000 - request['offset']
            lines = []
            for line in voice['lines']:
                start = round(line['start'] + shift, 4)
                end = min(seconds, round(line['end'] + shift, 4))
                if not 0 <= start < end:
                    lines = []
                    break
                shifted = {key: value for key, value in line.items() if key not in ('pictureFrames', 'face')}
                lines.append(dict(shifted, start=start, end=end))
        lines = [dict(line, end=min(seconds, line['end'])) for line in lines
                 if 0 <= line['start'] < min(seconds, line['end'])]
        if lines:
            recording = dict(voice, track=track, seconds=seconds, lines=lines)
            recording.pop('approved', None)
    if recording:
        scene['voiceover'] = recording
    else:
        scene.pop('voiceover', None)
    layer = scene['mix']['voice']
    layer.pop('approvedInput', None)
    layer.update(url=track, name='Озвучка после синхронизации', offset=0)
    version = dict(id=str(uuid5(UUID(job['id']), 'synced-audio')), kind='voiceover', projectId=job['projectId'],
                   sceneId=job['sceneId'], revision=scene['revision'], provider='local', status='done', phase='done',
                   name=scene['name'] + ' · озвучка после синхронизации', time=job['time'], finishedAt=job['finishedAt'],
                   appliedAt=job['finishedAt'], output=track, duration=seconds, request={},
                   spec=dict(kind='audio', model='Sync-3', seconds=seconds, resolution=job['spec']['resolution'],
                             start='', end='', script='', style='', refs=[]))
    if recording:
        version['recording'] = recording
    return version


def sync_job(workspace, project, body, settings, media, owner):
    if not role_ready(settings, 'lip-sync', ENDPOINT):
        raise HTTPException(409, 'Подключите fal.ai для синхронизации губ.')
    scene = next((s for s in project['scenes'] if s['id'] == body.get('sceneId')), None)
    if not scene:
        raise HTTPException(404, 'Сцена не найдена.')
    data = sync_inputs(scene)
    take, track = data['take'], data['track']
    if not take:
        raise HTTPException(409, 'Сначала выберите видеодубль.')
    voice = scene.get('voiceover') or {}
    if not track:
        raise HTTPException(409, 'Сначала подготовьте озвучку сцены.')
    if scene['mix']['voice']['muted'] or not scene['mix']['voice']['gain']:
        raise HTTPException(409, 'Включите «Речь» в «Сведении дорожек».')
    if take['id'] != body.get('takeId') or track != body.get('track'):
        raise HTTPException(409, 'Видео или озвучка изменились. Откройте видеодубль снова.')
    if take.get('audioDriven') and take.get('syncedVoice') == track:
        raise HTTPException(409, 'Этот дубль уже создан по выбранной озвучке.')
    lines = voice.get('lines', []) if voice.get('track') == track else []
    visible = [line for line in lines if visible_line(line)]
    if lines and not visible:
        raise HTTPException(409, 'В озвучке есть только голос за кадром.')
    delay = body.get('delayMs', 0)
    if type(delay) is not int or delay < 0:
        raise HTTPException(400, 'Укажите сдвиг озвучки в пределах дубля.')
    if any(j['projectId'] == project['id'] and scene['id'] in j.get('timelineScenes', {j.get('sceneId'): None})
           and j['kind'] in ('video', 'voiceover') and blocks_generation(j) for j in workspace['jobs']):
        raise HTTPException(409, 'Дождитесь завершения текущего задания видео или озвучки.')
    media.path(owner, ref(take['url']))
    recording = media.path(owner, ref(track))
    if lines:
        speech_end = max(min(line['end'], line['start'] + line['duration']) for line in visible)
    else:
        info = inspect(recording)
        speech_end = info['durationMs'] / 1000 - data['offset']
        if not info['hasAudio'] or speech_end <= 0:
            raise HTTPException(409, 'В дорожке «Речь» нет доступной записи.')
    if speech_end + delay / 1000 > take['duration'] + .001:
        raise HTTPException(409, 'Запись речи выходит за конец видеодубля.')
    job = make_sync_job(project, scene, data, delay)
    request = job['request']
    request['recordedTiming'] = True
    if not lines:
        for key in ('pictureSync', 'groundFaces', 'fitPicture'):
            request.pop(key, None)
        request['detectSpeaker'] = True
    elif len(visible) != len(lines):
        request.update(lipLines=visible, voiceSeconds=voice['seconds'])
    return job


def on_camera_lines(voice):
    return [line for line in voice.get('lines', []) if visible_line(line)]


def resolve_soundtrack_sync(row, context, engine, state):
    request = state['request']
    owner = row['owner']
    project, scene = engine.store.scene(owner, state['projectId'], state['sceneId'])
    data = sync_inputs(scene, soundtrack=True)
    if (any(data[key] != request[key] for key in ('take', 'selection', 'revision')) or
            scene.get('audioReset', 0) != request['audioReset']):
        return 'Сцена или выбранное видео изменились.'
    voice = scene.get('voiceover') or {}
    pending_voice = None
    if voice_job := request.get('voiceJob'):
        previous = engine.store.job(voice_job, owner)['value']
        if previous['status'] == 'error':
            raise ValueError('Синхронизация не выполнена. ' + (previous.get('error') or 'Не удалось подготовить озвучку.'))
        if previous['status'] != 'done':
            return 'Задание озвучки остановлено или входы сцены изменились.'
        if not previous.get('output'):
            if previous.get('voiceSilent'):
                return 'Нет реплик в кадре для синхронизации.'
            raise ValueError('Синхронизация не выполнена. Нет готовой записи нужной длительности.')
        pending_voice = previous.get('pendingVoice')
        if pending_voice:
            if not voice_inputs_match(project, scene, previous):
                return 'Входы для готовой озвучки изменились.'
            voice = pending_voice
        elif data['track'] != previous['output']:
            return 'Нужна готовая озвучка в микшере.'
    elif fingerprint(data) != state['inputSignature']:
        return 'Дорожка озвучки изменилась.'
    if not pending_voice and (not data['track'] or voice.get('track') != data['track'] or not data['voiceEnabled']):
        return 'Нужна включённая озвучка в микшере.'
    lines = on_camera_lines(voice)
    if not lines:
        return 'Нет реплик в кадре для синхронизации.'
    if not request.get('pictureSync') and any(
            min(line['end'], line['start'] + line['duration']) - data['offset'] > data['take']['duration'] + .001
            for line in lines):
        return 'Реплика выходит за конец видеодубля.'
    request = dict(request, **data)
    if pending_voice:
        request.update(track=pending_voice['track'], offset=0, usePendingVoice=True)
    request['detectSpeaker'] = (len({line['character'] for line in lines}) > 1 or
                                sum(v['kind'] == 'Персонаж' and v['id'] in scene['bindings'] for v in project['visuals']) > 1)
    if not pending_voice:
        request['recordedTiming'] = True
    if len(lines) != len(voice['lines']):
        request.update(lipLines=lines, voiceSeconds=voice['seconds'])
    context.patch(dict(request=request, inputSignature=fingerprint(data)))


def lip_edit_visible(original, processed, face, check, *, anchor=None, mouth_only=False):
    """Reject unchanged frames even when the provider delivers a valid MP4."""
    left, top, right, bottom = face
    size = 384
    x = round(left * size)
    y = round((top if mouth_only else top + (bottom - top) * .45) * size)
    w, h = round(right * size) - x, round(bottom * size) - y
    def pixels(path):
        return ffmpeg(['-i', path, '-map', '0:v:0', '-an', '-vf',
                       f'fps={FPS},scale={size}:{size},format=gray,crop={w}:{h}:{x}:{y}:exact=1',
                       '-threads', '1', '-pix_fmt', 'gray', '-f', 'rawvideo', 'pipe:1'], check=check)
    before, after = pixels(original), pixels(processed)
    area = w * h
    substantial = max(5, math.ceil(area * .035))
    changed = 0
    count = min(len(before), len(after)) // area
    first, last = (0, count) if anchor is None else (max(0, anchor - FPS // 3), min(count, anchor + FPS // 3 + 1))
    for frame in range(first, last):
        start = frame * area
        end = start + area
        if sum(abs(a - b) > 18 for a, b in zip(before[start:end], after[start:end])) >= substantial:
            changed += 1
            if changed >= 2:
                return True
    return False


def picture_segments(lines, duration, *, recorded=False):
    clips = []
    end_frame = 0
    for line in lines:
        if not visible_line(line):
            continue
        start, end = (round(line[k] * FPS) for k in ('start', 'end'))
        face = line.get('face') or {}
        frame, box = face.get('frame'), face.get('box')
        if (type(frame) is not int or not end_frame <= start <= frame < end <= round(duration * FPS) or
                not isinstance(box, list) or len(box) != 4 or
                not all(type(v) in (int, float) and 0 <= v <= 1 for v in box) or
                box[2] - box[0] < .035 or box[3] - box[1] < .035):
            return []
        if not recorded and line['duration'] > (end - start) / FPS * 1.18:
            raise ValueError(f'Реплика ({line["character"]}) не помещается в видимый интервал '
                             f'{start / FPS:.2f}–{end / FPS:.2f} с. Сократите текст или выберите более длинный дубль.')
        clips.append((start, end, frame - start, face))
        end_frame = end
    return clips


def conform_speaking_shots(source, lines, duration, output, check):
    """Retime confirmed views and the gaps between them without moving the scene cut."""
    total = round(duration * FPS)
    spans = []
    source_cursor = output_cursor = 0
    for line in lines:
        if not visible_line(line):
            continue
        start, end = (round(line[k] * FPS) for k in ('start', 'end'))
        first, last = line.get('pictureFrames', [start, end])
        spans.extend([(source_cursor, first, start - output_cursor), (first, last, end - start)])
        source_cursor, output_cursor = last, end
    spans.append((source_cursor, total, total - output_cursor))
    if all(last - first == length for first, last, length in spans):
        return source
    return retime_video(source, spans, total, output, check)


def stitch_picture(source, pieces, duration, wave, output, check):
    info = inspect(source)
    # Work in frames so multiple speaking intervals cannot move a cut.
    video_filter = film_filter(info['width'], info['height']) + f',fps={FPS},format=yuv420p'
    args, filters, labels = ['-i', source], [], []
    def append(index, start, end):
        label = f'[v{len(labels)}]'
        filters.append(f'[{index}:v]{video_filter},tpad=stop_mode=clone:stop_duration=0.1,'
                       f'trim=start_frame={start}:end_frame={end},setpts=PTS-STARTPTS{label}')
        labels.append(label)
    end_frame = 0
    for index, (start, end, path) in enumerate(pieces, 1):
        args.extend(['-i', path])
        if start > end_frame:
            append(0, end_frame, start)
        append(index, 0, end - start)
        end_frame = end
    if end_frame < round(duration * FPS):
        append(0, end_frame, round(duration * FPS))
    filters.append(''.join(labels) + f'concat=n={len(labels)}:v=1:a=0[out]')
    ffmpeg([*args, '-i', wave, '-filter_complex', ';'.join(filters), '-map', '[out]', '-map', f'{len(pieces) + 1}:a:0',
            '-t', duration, '-c:v', 'libx264', '-preset', 'fast', '-crf', '18', '-c:a', 'aac', '-b:a', '192k',
            '-movflags', '+faststart', output], check=check)


def generate_picture_sync(row, context, engine, state):
    request = state['request']
    take, owner, media = request['take'], row['owner'], engine.media
    review_enabled = bool(media.runtime_for(owner).get('syncCheckModel'))
    seconds = take['duration']
    recorded = bool(request.get('recordedTiming'))
    lines = state.get('pictureLines')
    if lines is None:
        project, scene = engine.store.scene(owner, state['projectId'], state['sceneId'])
        if fingerprint(sync_inputs(scene, soundtrack=request.get('soundtrack', False))) != state['inputSignature']:
            return {'syncSkipped': 'Видео или озвучка изменились.'}
        voice = (engine.store.job(request['voiceJob'], owner)['value']['pendingVoice']
                 if request.get('usePendingVoice') else scene['voiceover'])
        lines = voice['lines']
        if not on_camera_lines(voice):
            return {'syncSkipped': 'Нет реплик в кадре для синхронизации.'}
        grounded = all(confirmed_face(line.get('face') or {}) and line.get('pictureFrames') and
                       (not recorded or line['pictureFrames'] == [round(line[k] * FPS) for k in ('start', 'end')])
                       for line in on_camera_lines(voice))
        if request.get('fitPicture') and (voice.get('pictureTake') != picture_key(take) or not grounded):
            options = coverage_options(row, context, engine, take, lines, character_looks(project, scene), fal_step)
            try:
                lines = recorded_coverage(lines, options) if recorded else fit_coverage(lines, options, seconds)
            except ValueError:
                context.patch(dict(providerTerminalError=True))
                raise
            context.patch(dict(COMPLETED_STEP, pictureLines=lines, pictureGrounded=True))
        elif voice.get('pictureTake') != picture_key(take) or not picture_segments(lines, seconds, recorded=recorded):
            lines = align_picture(row, context, engine, take, lines, character_looks(project, scene), call=fal_step)
            context.patch(dict(COMPLETED_STEP, pictureLines=lines))
        else:
            context.patch(dict(pictureLines=lines, pictureGrounded=all(confirmed_face(line.get('face') or {}) for line in on_camera_lines(voice))))
    segments = picture_segments(lines, seconds, recorded=recorded)
    if not segments:
        raise ValueError('Не удалось подтвердить лицо говорящего и интервалы реплик.')
    if request.get('groundFaces') and not state.get('pictureGrounded') and not all(confirmed_face(face) for _, _, _, face in segments):
        project, scene = engine.store.scene(owner, state['projectId'], state['sceneId'])
        if fingerprint(sync_inputs(scene, soundtrack=request.get('soundtrack', False))) != state['inputSignature']:
            return {'syncSkipped': 'Видео или озвучка изменились.'}
        lines = ground_picture_faces(row, context, engine, take, lines, character_looks(project, scene), call=fal_step)
        context.patch(dict(COMPLETED_STEP, pictureLines=lines, pictureGrounded=True))
        segments = picture_segments(lines, seconds, recorded=recorded)

    context.patch(dict(phase='preparing', progress='Подготавливаем реплики и видео по интервалам'))
    base = media.path(owner, ref(take['url']))
    with TemporaryDirectory(dir=media.temporary('.tmp').parent) as directory:
        folder = Path(directory)
        source, audio = folder / 'take.mp4', folder / 'voice.wav'
        ffmpeg(['-ss', take['start'], '-i', base, '-map', '0:v:0', '-an', '-t', seconds,
                '-vf', f'fps={FPS},format=yuv420p', '-c:v', 'libx264', '-preset', 'fast', '-crf', '18', source], check=context.check)
        if recorded:
            track_path = media.path(owner, ref(request['track']))
            ffmpeg(['-ss', request['offset'], '-i', track_path, '-map', '0:a:0', '-af', 'apad', '-t', seconds,
                    '-ar', '48000', '-c:a', 'pcm_s16le', audio], check=context.check)
        else:
            source = conform_speaking_shots(source, lines, seconds, folder / 'timed.mp4', context.check)
            render_voice_file(media, owner, lines, seconds, audio, context.check)
        driver = audio
        spoken = [line for line in lines if visible_line(line)]
        if not recorded and len(spoken) != len(lines):
            driver = folder / 'on-camera.wav'
            render_voice_file(media, owner, spoken, seconds, driver, context.check)
        pieces = []
        finished = list(context.state().get('syncPieces', []))
        reviews = dict(context.state().get('syncReviews', {}))
        for index, (start, end, frame, face) in enumerate(segments):
            context.patch(dict(progress=f'Синхронизируем реплику {index + 1} из {len(segments)}'))
            length = (end - start) / FPS
            original, clip_audio = folder / f'before-{index}.mp4', folder / f'line-{index}.wav'
            if index < len(finished):
                result_url = finished[index]
            else:
                ffmpeg(['-ss', start / FPS, '-i', source, '-frames:v', end - start, '-an',
                        '-c:v', 'libx264', '-preset', 'fast', '-crf', '18', original], check=context.check)
                ffmpeg(['-ss', start / FPS, '-i', driver, '-t', length, '-ac', '1', '-ar', '48000', clip_audio], check=context.check)
                body = None
                endpoint = step_model(context, 'lip-sync', ENDPOINT)
                if not context.state().get('providerTaskId'):
                    _, scene = engine.store.scene(owner, state['projectId'], state['sceneId'])
                    if fingerprint(sync_inputs(scene, soundtrack=request.get('soundtrack', False))) != state['inputSignature']:
                        return {'syncSkipped': 'Видео или озвучка изменились.'}
                    info = inspect(original)
                    box = face['box']
                    point = face.get('point') or [(box[0] + box[2]) / 2, (box[1] + box[3]) / 2]
                    coords = [round(v * info[k]) for v, k in zip(point, ('width', 'height'))]
                    cfg = scoped_credentials(engine.vault.read(owner), context.state().get('stepProfile'))
                    body = dict(video_url=engine.fal_upload(cfg, original, 'video/mp4'),
                                audio_url=engine.fal_upload(cfg, clip_audio, 'audio/wav'), sync_mode='silence',
                                options=dict(active_speaker_detection=dict(frame_number=frame, coordinates=coords)))
                reply = fal_step(engine, row, context, f'sync-line-{index}', endpoint, body)
                result_url = reply['video']['url']
            processed = media.download(owner, result_url, 'video', context.check)
            piece = folder / f'after-{index}.mp4'
            processed.replace(piece)
            info = inspect(piece)
            if not info['hasVideo'] or abs(info['durationMs'] / 1000 - length) > .09:
                context.patch(dict(providerTerminalError=True))
                raise ValueError(f'Реплика {index + 1}: Sync-3 вернул видео другой длительности.')
            if index >= len(finished):
                mouth = face.get('mouth')
                context.patch(dict(progress=f'Проверяем губы и голос в реплике {index + 1}'))
                try:
                    report = review_timing(media.config, piece, clip_audio, face, frame, end-start, folder, context.check) if review_enabled else None
                    if report:
                        reviews[str(index)] = report
                    else:
                        samples = face.get('samples', [])
                        changed = (tracked_lip_edits(original, piece, samples, context.check) if len(samples) >= 2 else
                                   lip_edit_visible(original, piece, mouth or face['box'], context.check, anchor=frame, mouth_only=bool(mouth)))
                        if not changed:
                            raise ValueError(f'Реплика {index + 1}: Sync-3 не изменил область губ в нужном интервале. Дубль не установлен в монтаж.')
                except ValueError:
                    context.patch(dict(providerTerminalError=True, localSyncReview=True))
                    raise
                finished.append(result_url)
                context.patch(dict(COMPLETED_STEP, syncPieces=finished, syncReviews=reviews, localSyncReview=False))
            elif (report := reviews.get(str(index))) and abs(report['before']['lag']) > 1:
                corrected = folder / 'corrected.mp4'
                compensate_lag(piece, end-start, round(report['before']['lag'] * FPS / 25), corrected, context.check)
                corrected.replace(piece)
            pieces.append((start, end, piece))
        context.patch(dict(phase='downloading', progress='Собираем синхронизированный видеодубль'))
        output = folder / 'result.mp4'
        stitch_picture(source, pieces, seconds, audio, output, context.check)
        poster = media.poster(owner, output, check=context.check)
        asset = media.save(owner, output, 'Видео с синхронизацией губ.mp4', 'video/mp4', inspect(output))
        result = dict(take=dict(video=asset, poster=poster, durationMs=round(seconds * 1000), hasAudio=True, syncChecked=True,
                                pictureRetimed=source.name == 'timed.mp4'))
        if not recorded:
            from .timeline_audio import save_wav
            result['syncVoice'] = dict(track=save_wav(media, owner, audio, 'Озвучка после синхронизации'),
                                       seconds=seconds, lines=lines)
        return result


def generate_sync(row, context, engine):
    media, owner = engine.media, row['owner']
    state = context.state()
    remote = state.get('providerTaskId')
    if not remote and state.get('submissionAttempted'):
        raise ValueError('Исход отправки неизвестен. Возобновите задание по ID провайдера.')
    if state['request'].get('soundtrack') and not remote:
        if reason := resolve_soundtrack_sync(row, context, engine, state):
            return {'syncSkipped': reason}
        state = context.state()
    if state['request'].get('pictureSync'):
        return generate_picture_sync(row, context, engine, state)
    data = state['request']
    take = data['take']
    seconds = take['duration']
    voice = media.path(owner, ref(data['track']))
    audio = media.temporary('.wav')
    clip = media.temporary('.mp4')
    output = media.temporary('.mp4')
    processed = dialogue = driver = None
    def prepare_audio(source, target):
        ffmpeg(['-ss', data['offset'], '-i', source, '-map', '0:a:0', '-af', f"adelay={data['delayMs']}:all=1,apad",
                '-t', seconds, '-ar', '48000', '-c:a', 'pcm_s16le', target], check=context.check)
    try:
        context.patch(dict(phase='preparing', progress='Подготавливаем видеодубль и озвучку'))
        prepare_audio(voice, audio)
        body = None
        endpoint = step_model(context, 'lip-sync', ENDPOINT)
        if not remote:
            video = media.path(owner, ref(take['url']))
            ffmpeg(['-ss', take['start'], '-i', video, '-map', '0:v:0', '-an', '-t', seconds,
                    '-c:v', 'libx264', '-preset', 'fast', '-crf', '18', '-pix_fmt', 'yuv420p', clip], check=context.check)
            cfg = scoped_credentials(engine.vault.read(owner), context.state().get('stepProfile'))
            video_url = engine.fal_upload(cfg, clip, 'video/mp4')
            if data.get('lipLines'):
                driver = media.temporary('.wav')
                if data.get('recordedTiming'):
                    delay = data['delayMs'] / 1000
                    windows = '+'.join(f"between(t,{line['start'] + delay:.6f},{line['end'] + delay:.6f})"
                                       for line in data['lipLines'])
                    ffmpeg(['-i', audio, '-af', f"volume=0:enable='not({windows})'", '-c:a', 'pcm_s16le', driver], check=context.check)
                else:
                    dialogue = media.temporary('.wav')
                    render_voice_file(media, owner, data['lipLines'], data['voiceSeconds'], dialogue, context.check)
                    prepare_audio(dialogue, driver)
            context.check()
            body = dict(video_url=video_url, audio_url=engine.fal_upload(cfg, driver or audio, 'audio/wav'), sync_mode='silence')
            if data.get('detectSpeaker'):
                body['options'] = dict(active_speaker_detection=dict(auto_detect=True, v3=True))
        context.patch(dict(progress='Подгоняем движение губ под озвучку'))
        result = fal_step(engine, row, context, 'sync', endpoint, body)
        context.patch(dict(phase='downloading', progress='Сохраняем синхронизированный видеодубль'))
        processed = media.download(owner, result['video']['url'], 'video', context.check)
        info = inspect(processed)
        if not info['hasVideo'] or abs(info['durationMs'] / 1000 - seconds) > .09:
            context.patch(dict(providerTerminalError=True))
            raise ValueError('Синхронизированное видео не совпадает с длительностью дубля.')
        ffmpeg(['-i', processed, '-i', audio, '-map', '0:v:0', '-map', '1:a:0', '-t', seconds,
                '-c:v', 'copy', '-c:a', 'aac', '-b:a', '192k', '-movflags', '+faststart', output], check=context.check)
        poster = media.poster(owner, output, check=context.check)
        asset = media.save(owner, output, 'Видео с синхронизацией губ.mp4', 'video/mp4', inspect(output))
        result = dict(take=dict(video=asset, poster=poster, durationMs=round(seconds * 1000), hasAudio=True))
        if data['delayMs']:
            from .timeline_audio import save_wav
            result['syncVoice'] = dict(track=save_wav(media, owner, audio, 'Озвучка после синхронизации'), seconds=seconds)
        return result
    finally:
        for path in (audio, clip, output, processed, dialogue, driver):
            if path is not None:
                path.unlink(missing_ok=True)
