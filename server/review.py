"""Frame and waveform measurements. Interpretive checks are opt-in via the assistant."""
import base64
import math
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from .media import ffmpeg, inspect
from .studio import bound_looks, ref, shot_directions


def runs(mask, rate, minimum):
    edges = np.flatnonzero(np.diff(np.r_[False, mask, False].astype(int)))
    for start, stop in edges.reshape(-1, 2):
        if (stop-start)/rate >= minimum:
            yield round(float(start)/rate, 3), round(float(stop)/rate, 3)


def db(value):
    return round(20 * math.log10(max(1e-6, float(value))), 1)


def scan(path, duration, *, scene=None, check=lambda: None):
    # Keep the decoder and pixel buffers bounded even on a full-length export.
    if duration > 60:
        report = dict(seconds=duration, levels=[], points=[], partial=False)
        for start in range(0, math.ceil(duration), 60):
            check()
            plan = (scene or {}).get('direction') or {}
            beat = plan.get('at')
            segment = dict(direction=dict(plan, at=beat-start)) if beat is not None and start <= beat < start+60 else {}
            part = scan_part(path, min(60, duration-start), segment, check, start)
            report['levels'].extend(part['levels'])
            for key in ('peak', 'monoLoss'):
                if key in part:
                    report[key] = max(report.get(key, -120), part[key])
            for point in part['points']:
                point['at'] += start
                if 'end' in point:
                    point['end'] += start
                report['points'].append(point)
        if 'peak' in report and report['peak'] > -60:
            loudness(path, report, check)
        report['points'].sort(key=lambda point: point['at'])
        return report
    return scan_part(path, duration, scene, check, 0, full=True)


def loudness(path, result, check):
    meter = ffmpeg(['-i', path, '-vn', '-af', 'ebur128=metadata=1,ametadata=print:key=lavfi.r128.I:file=-',
                    '-f', 'null', '-'], check=check)
    if b'lavfi.r128.I=' in meter:
        value = float(meter.split(b'lavfi.r128.I=')[-1].splitlines()[0])
        if math.isfinite(value):
            result['lufs'] = round(value, 1)
            if value < -24 or value > -11:
                result['points'].append(dict(at=0, kind='sound', label='Проверьте громкость',
                                             tip='Сверьте с соседними сценами и проверьте выравнивание при выпуске.'))


def scan_part(path, duration, scene, check, start, full=False):
    seconds = duration
    args = ['-ss', start, '-i', path, '-t', seconds]
    points = []
    result = dict(seconds=seconds, partial=seconds < duration, levels=[], points=points)
    def add(at, kind, label, tip, end=None):
        points.append(dict(at=round(float(at), 3), kind=kind, label=label, tip=tip, **({'end': end} if end else {})))
    # Decoding a bounded low resolution stream keeps a long shot off the full-resolution analysis path.
    video = ffmpeg([*args, '-an', '-vf', 'fps=12,scale=96:54:flags=area,format=gray', '-f', 'rawvideo', '-'], check=check)
    frames = np.frombuffer(video, np.uint8).reshape((-1, 96 * 54))
    if len(frames):
        dark = (frames.mean(axis=1) < 7) & (frames.std(axis=1) < 6)
        for at, end in runs(dark, 12, .24):
            add(at, 'picture', 'Почти чёрный кадр', 'Проверьте затемнение. Случайный провал можно убрать подрезкой.', end)
        delta = np.abs(np.diff(frames.astype(np.int16), axis=0)).mean(axis=1)
        for at, end in runs((delta < .55) & ~dark[:-1], 12, 1):
            add(at, 'picture', 'Почти нет движения', 'Если пауза затянута, поставьте реакцию или деталь поверх звука.', end)
        for at, end in runs(delta > 48, 12, 0):
            add(at + 1/12, 'picture', 'Резкая смена изображения', 'Сверьте склейку, свет и положение героя на соседних кадрах.')
    levels = None
    if inspect(path)['hasAudio']:
        pcm = ffmpeg([*args, '-vn', '-ac', 2, '-ar', 48000, '-f', 'f32le', '-'], check=check)
        stereo = np.frombuffer(pcm, '<f4').reshape((-1, 2))
        if len(stereo) >= 2000:
            rms = float(np.sqrt(np.mean(stereo**2)))
            mono = float(np.sqrt(np.mean(stereo.mean(axis=1)**2)))
            blocks = stereo[:len(stereo)//2000*2000].reshape((-1, 4000))
            levels = np.sqrt(np.mean(blocks**2, axis=1))
            result.update(peak=db(np.abs(stereo).max()), monoLoss=round(db(rms)-db(mono), 1),
                          levels=[round(min(1., float(v)**.5*1.8), 3) for v in levels])
            if result['monoLoss'] > 5:
                add(0, 'sound', 'Звук теряется в моно', 'Послушайте в моно и проверьте, не дублируется ли дорожка.')
            if result['peak'] > -.5:
                add(int(np.abs(stereo).argmax())/96000, 'sound', 'Пик близок к 0 дБ', 'Снизьте уровень самой громкой дорожки.')
            for at, end in runs(levels < .001, 24, .8):
                add(at, 'sound', 'Тишина · %.2f с' % (end-at), 'Проверьте замысел паузы. При обрыве фона протяните атмосферу.', end)
            if full and rms > .001:
                loudness(path, result, check)
    elif scene:
        add(0, 'sound', 'Нет звуковой дорожки', 'Проверьте микшер и записи сцены.')
    plan = (scene or {}).get('direction') or {}
    if plan.get('at') is not None:
        at = plan['at']
        add(min(seconds, at), 'timing', plan.get('beat') or 'Акцент постановки',
            'Метка за границами плана.' if at >= duration else 'Сверьте движение, взгляд и звуковой акцент покадрово.')
        if at < seconds and plan.get('sound') and levels is not None and len(frames) > 1:
            def peak(signal, rate):
                left, right = max(0, round((at-.9)*rate)), min(len(signal), round((at+.9)*rate))
                window = signal[left:right]
                if len(window) and window.max() > max(1e-5, 2 * np.median(window)):
                    return (left + int(window.argmax())) / rate
            attack = peak(np.maximum(0, np.diff(levels, prepend=levels[0])), 24)
            motion = peak(np.r_[0, delta], 12)
            if attack is not None and motion is not None and abs(attack-motion) >= .15:
                add(attack, 'timing', 'Звук и движение',
                    f'Всплеск звука на {start+attack:.2f} с, максимум движения на {start+motion:.2f} с. '
                    'Проверьте совпадение событий перед сдвигом эффектов.')
    points.sort(key=lambda point: point['at'])
    result['points'] = points
    return result


def review_speech(config, path, scene, result):
    """Use the local face detector only for marked on-camera dialogue. Never guess among several faces."""
    from .voice_picture import visible_line, confirmed_face
    cues = (scene.get('voiceover') or {}).get('lines') or (scene.get('dialogue') or {}).get('cues', [])
    lines = [cue for cue in cues if cue.get('kind', 'speech') == 'speech' and cue.get('speaker') != 'off'
             and cue.get('character') and visible_line(cue)]
    if not lines:
        return
    from io import BytesIO
    from PIL import Image
    from .analysis.face_candidates import face_detector, detect_faces
    from .voice_review import measure_lips
    detector = face_detector()
    configured = all(config.runtime.get(key) for key in ('syncCheckModel', 'syncCheckPython'))
    shift = scene.get('voiceShift', 0)
    for line in lines:
        start = max(0, line['start'] + shift)
        end = min(result['seconds'], line['end'] + shift)
        if end - start < .25:
            continue
        middle = (start + end)/2
        pixels = ffmpeg(['-ss', middle, '-i', path, '-vf', 'scale=768:768:force_original_aspect_ratio=decrease',
                         '-frames:v', 1, '-c:v', 'mjpeg', '-f', 'image2pipe', '-'])
        if not pixels:
            continue
        with Image.open(BytesIO(pixels)) as image:
            faces = [face for face in detect_faces(detector, image) if confirmed_face(face)]
        tip = ''
        if len(faces) != 1:
            tip = ('В середине реплики не видно одного чёткого лица. Сверьте говорящего или используйте перебивку.'
                   if faces else 'Лицо в середине реплики не найдено. Проверьте, задумана ли речь за кадром.')
        elif not configured or end - start < 1:
            tip = 'Сверьте движение губ вручную. Для замера нужна локальная модель SyncNet и реплика от одной секунды.'
        else:
            with TemporaryDirectory(dir=config.data / 'tasks') as tmp:
                folder = Path(tmp)
                clip = folder / 'line.mp4'
                length = min(8, end - start)
                ffmpeg(['-ss', middle-length/2, '-i', path, '-t', length, '-vf', 'fps=24', '-c:v', 'libx264',
                        '-preset', 'veryfast', '-crf', 17, '-c:a', 'aac', clip])
                try:
                    metric = measure_lips(config, clip, clip, faces[0], round(length*12), folder, lambda: None)
                    if not metric or metric['confidence'] < 2 or metric['distance'] > 13 or abs(metric['lag']) >= metric['window']:
                        tip = 'Не удалось уверенно сопоставить речь и губы. Посмотрите фразу в замедлении.'
                    elif abs(metric['lag']) > 1:
                        side = 'позже' if metric['lag'] > 0 else 'раньше'
                        tip = f"Речь примерно на {abs(metric['lag'])*40} мс {side} движения губ. Сверьте сдвиг речи."
                    else:
                        result['aligned'] = result.get('aligned', 0) + 1
                except (ValueError, RuntimeError, OSError):
                    tip = 'Локальная проверка губ не дала результата. Посмотрите фразу в замедлении.'
        if tip:
            result['points'].append(dict(at=round(start,3), end=round(end,3), kind='timing',
                                         label='Реплика · ' + line['character'], tip=tip))
    result['points'].sort(key=lambda point: point['at'])


def inspect_cut(production, account, request, prepared):
    from .director import choose
    project, focus = production.store.scene(account, request.projectId, request.sceneId)
    scenes = project['scenes']
    index = scenes.index(focus)
    images = []
    for i in range(max(0, index-1), min(len(scenes), index+2)):
        scene = scenes[i]
        take_id = request.takeId if i == index and request.takeId else scene.get('takeId')
        if not take_id and i != index:
            continue
        take = choose(scene, take_id)
        path = production.media.path(account, ref(take['url']))
        end = max(0, take['duration']-1/24)
        times = [end] if i < index else [0] if i > index else [end*j/6 for j in range(7)]
        beat = request.at if request.at is not None else (scene.get('direction') or {}).get('at')
        if i == index and beat is not None:
            times += [max(0, min(end, beat + shift)) for shift in (-.25, -.08, 0, .08, .25)]
        for frame in sorted({round(t*24) for t in times}):
            at = frame/24
            jpeg = ffmpeg(['-ss', take['start']+at, '-i', path, '-frames:v', '1', '-vf',
                           'scale=760:760:force_original_aspect_ratio=decrease', '-c:v', 'mjpeg', '-q:v', 3, '-f', 'image2pipe', '-'])
            if jpeg:
                label = f"Shot {i+1}, take {take['id']}, local {at:.3f}s"
                prepared[label] = dict(type='input_image', image_url='data:image/jpeg;base64,' + base64.b64encode(jpeg).decode('ascii'), detail='high')
                images.append(dict(asset=label, available=True, sceneId=scene['id'], takeId=take['id'],
                                   at=round(at, 6), position='previous' if i < index else 'next' if i > index else 'focus'))
    opening, closing = shot_directions(focus)
    references = [dict(visualId=actor['id'], name=actor['name'], kind=actor['kind'], look=look['name'],
                       asset=look['image'], costume=(focus.get('direction') or {}).get('costumes', {}).get(actor['id']))
                  for actor, look in bound_looks(project, focus)]
    return dict(images=images, intent=project.get('intent'), references=references, opening=opening, closing=closing,
                direction=focus.get('direction'), script=focus['script'], dialogue=focus.get('dialogue'),
                note='Sampled picture, not continuous video or audio. Times are relative to each shot.')
