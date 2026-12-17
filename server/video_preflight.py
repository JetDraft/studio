"""Video duration checks and suggestions that leave spoken lines intact."""
import math

from .store import blocks_generation
from .studio import audio_lane_muted, bound_looks, fingerprint, frame_appearance, key, ref, style_image
from .video_models import RUNPOD_H3_TEMPLATES
from .voiceover import scene_has_dialogue, speech_inputs


def source_seconds(scene, mode):
    return scene['source']['duration'] if mode in ('video', 'audio') and scene.get('source') else scene['seconds']


def keyframes_include_appearance(scene, request, required_images, required_style, history):
    # Authored keyframes can themselves be the assigned image. Generated frames carry
    # their inputs across project exports. Older frames can be verified from the queue.
    frames = {key(item['media']) for item in request['images'] if 'media' in item}
    pending = {item['fromJob'] for item in request['images'] if 'fromJob' in item}
    missing = set(required_images) - frames
    style_ready = not required_style
    if not missing and style_ready:
        return True
    appearances = [record for k in [*scene['keys'].values(), *scene.get('middleKeys', [])]
                   if k.get('image') in frames and (record := k.get('appearance')) and record['image'] == k['image']]
    appearances.extend(frame_appearance(job) for job in history if job['kind'] == 'image' and
                       (job.get('output') in frames or job.get('id') in pending))
    for appearance in appearances:
        missing.difference_update(appearance.get('refs', []))
        style_ready |= appearance.get('style') == required_style
    return not missing and style_ready


def visual_delivery(project, scene, spec, request, model, history, styles):
    style = scene.get('style') or project.get('style')
    style = style if style != 'model-default' else None
    result = {}
    if model.get('referenceImageRoles') or model.get('templateId', model['id']) in RUNPOD_H3_TEMPLATES:
        result['keyframeCount'] = len(request['images'])
    if not spec['refs'] and not style:
        return result
    if style:
        result['visualStyle'] = next((item['name'] for item in styles if item['id'] == style), style)
    direct = {key(item['media']) for item in request.get('visualReferences', [])}
    missing = set(spec['refs']) - direct
    if spec['refs']:
        result.update(visualReferenceCount=len(spec['refs']), visualDelivery='keyframes' if missing else 'references',
                      visualSubjects=[v['name'] for v, _ in bound_looks(project, scene)])
        if missing:
            result['separateReferenceCount'] = len(direct)
        if 'timedReferences' in spec:
            names = [r['label'] for r in scene.get('frameReferences', []) if r['target'] == 'scene']
            result['visualSubjects'] = list(dict.fromkeys([*result['visualSubjects'], *names,
                *(r['label'] for r in spec['timedReferences'])]))
    # Image-only transfers and audio models without a prompt take their style from the frame.
    uses_style_text = request['prompt'] and not model.get('referenceOnly') and model['provider'] != 'local'
    frame_style = style if not uses_style_text and not style_image(project, style) else None
    if (missing or frame_style) and model.get('maxImages') == 0:
        result['reason'] = 'Для назначенных визуальных материалов выберите модель с поддержкой изображений.'
    elif (missing or frame_style) and not keyframes_include_appearance(scene, request, missing, frame_style, history):
        result.update(needsVisualKeyframe=True,
                      reason='Этой модели нужен ключевой кадр, подготовленный с назначенными образами и стилем. '
                             'Сгенерируйте его в редакторе кадра или выберите модель с отдельными референсами.')
    return result


def voice_snapshot(project, scene):
    layer = scene['mix']['voice']
    voice = scene.get('voiceover')
    # Old jobs retain a snapshot of the previous workspace format until they finish.
    inputs = [layer['url'], layer.get('offset', 0), layer['muted'] or not layer['gain'], voice,
              fingerprint(speech_inputs(project, scene)) if (voice or {}).get('synthesis') or layer.get('approvedInput') else None]
    if layer.get('approvedInput'):
        inputs.append(layer['approvedInput'])
    return fingerprint(inputs)


def reference_clip(scene):
    if scene.get('motionSource') in ('clay', 'outline'):
        return (scene.get('motionGuide') or {}).get(scene['motionSource'])
    return (scene.get('videoReference') or scene.get('source') or
            next((take for take in scene['takes'] if take['id'] == scene['takeId']), None))


def clip_input(clip):
    return dict(video=ref(clip['url']), startMs=round(clip['start'] * 1000),
                endMs=round((clip['start'] + clip['duration']) * 1000))


def audio_input_muted(project, scene, role):
    group = 'voice' if role == 'voice' else 'effects'
    muted = project.get('audioMuted', {})
    fader = scene.get('audioLanes', {}).get(group, {})
    layer = scene['mix'][role]
    return bool(audio_lane_muted(muted, group) or fader.get('muted') or not fader.get('gain', 1) or
                layer['muted'] or not layer['gain'] or (role == 'origin' and muted.get('source')))


def origin_recording(project, scene, audio_length):
    origin = scene['mix']['origin']
    clip = scene.get('source')
    if audio_input_muted(project, scene, 'origin'):
        return None
    if origin['url']:
        start = origin.get('offset', 0)
        end = min(audio_length(origin['url']), start + scene['seconds'])
        material = dict(audio=ref(origin['url']), startMs=round(start * 1000), endMs=round(end * 1000))
    elif clip and (scene.get('dialogue') or {}).get('status') != 'no_audio' and audio_length(clip['url']):
        material = clip_input(clip)
    else:
        return None
    if (length := material['endMs'] - material['startMs']) > 0:
        return dict(seconds=length / 1000, lines=[], audio=material)


def generation_input_snapshot(project, scene, work_mode, *, with_origin=True, use_audio=None):
    inputs = [project.get('workMode')]
    if 'reshoot' in project:
        inputs.append('reshoot from keyframes')
    # None marks existing jobs signed before generation had an audio reference switch.
    if use_audio is not False and work_mode not in ('photo-video-prompt', 'photo-prompt'):
        inputs.append(voice_snapshot(project, scene))
        if use_audio:
            inputs.append(audio_input_muted(project, scene, 'voice'))
        if with_origin:
            inputs.extend((scene['mix']['origin'], scene.get('source'), project.get('audioMuted', {}).get('source')))
            if use_audio:
                inputs.append(audio_input_muted(project, scene, 'origin'))
    if 'video' in work_mode:
        inputs.append(reference_clip(scene))
        if scene.get('motionSource') in ('clay', 'outline'):
            from .motion_guide import previous_key, source_key
            inputs.append([scene['motionSource'], source_key(project, scene)])
            if 'previousShot' in (scene.get('motionGuide') or {}):
                inputs.append(previous_key(project, scene))
    return fingerprint(inputs)


def video_voice(project, scene, history, mode, audio_length, *, speech_first, use_origin=False, use_audio=True):
    if mode == 'audio':
        return None, ('Включите исходную дорожку для модели, которая работает по звуку.'
                      if not use_audio or audio_input_muted(project, scene, 'origin') else '')
    if not use_audio:
        return None, 'Включите аудиореференс или выберите модель с необязательным аудио.' if mode == 'voice' else ''
    if mode not in ('frames', 'voice', 'reference'):
        if speech_first and project['mode'] == 'create' and (scene_has_dialogue(scene) or scene['mix']['voice']['url']):
            return None, 'Для озвучки сцены выберите вход «Начальный кадр и готовая озвучка» или «Описание и ключевые кадры».'
        return None, ''
    layer = scene['mix']['voice']
    track = layer['url']
    voice = scene.get('voiceover') or {}
    source_signature = fingerprint(speech_inputs(project, scene))
    silent = any(job['kind'] == 'voiceover' and job.get('voiceSilent') and
                 job['inputSignature'] == source_signature for job in history)
    required = mode == 'voice' or (speech_first and scene_has_dialogue(scene) and not silent)
    if audio_input_muted(project, scene, 'voice'):
        return None, 'Включите дорожку «Речь» для этой модели.' if mode == 'voice' else ''
    if use_origin and not track:
        if origin := origin_recording(project, scene, audio_length):
            return origin, ''
    if not track:
        if required and any(job['kind'] == 'voiceover' and blocks_generation(job) for job in history):
            return None, 'Дождитесь готовой озвучки.'
        return None, 'Сначала сгенерируйте речь или загрузите запись на дорожку «Речь».' if required else ''
    assigned = track == voice.get('track') and voice.get('lines')
    length = voice['seconds'] if assigned else audio_length(track)
    offset = layer.get('offset', 0)
    end = offset + length if assigned else length
    if end <= offset or round((end - offset) * 1000) < 1:
        return None, 'В дорожке «Речь» нет доступной записи.' if required else ''
    lines = voice['lines'] if assigned else []
    return dict(seconds=round(end - offset, 3), lines=lines,
                audio=dict(audio=ref(track), startMs=round(offset * 1000), endMs=round(end * 1000))), ''


def duration_limit(model):
    return max(model['durations']) if model.get('durations') else model.get('maxSeconds', 86400)


def suggested_cut(scene, model, length, *, allow_silent=False):
    maximum = duration_limit(model)
    minimum = min(model['durations']) if model.get('durations') else model.get('minSeconds', .1)
    if length <= maximum:
        return None
    parts = math.ceil(length / maximum)
    start = max(minimum, length - (parts - 1) * maximum)
    end = min(maximum, length - (parts - 1) * minimum)
    target = length / parts
    fps = 1 if model.get('integerSeconds') else 24
    if end < start:
        return None
    scale = length / scene['seconds']
    dialogue = sorted((cue['start'] * scale, cue['end'] * scale)
                      for cue in (scene.get('dialogue') or {}).get('cues', []))
    if not dialogue and not allow_silent:
        return None
    gaps = []
    previous = 0
    for first, last in dialogue:
        if first > previous:
            gaps.append((previous, first))
        previous = max(previous, last)
    gaps.append((previous, length))
    times = []
    for first, last in gaps:
        left = math.ceil(max(start, first) * fps - 1e-6)
        right = math.floor(min(end, last) * fps + 1e-6)
        if right < left:
            continue
        if allowed := model.get('durations'):
            times.extend(t for t in allowed if left / fps <= t <= right / fps and
                         (parts > 2 or round(length - t, 4) in allowed))
        else:
            times.append(max(left, min(right, round(target * fps))) / fps)
    return round(min(times, key=lambda t: abs(t - target)), 3) if times else None
