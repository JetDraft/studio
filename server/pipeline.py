"""Server-owned import of a source video into the native editing timeline."""
import csv
import hashlib
import json
import shutil
from fractions import Fraction
from pathlib import Path

from PIL import Image

from .dialogue import scene_dialogue, speech_summary, transcript
from .media import inspect, process
from .prompts import (LOCAL_VISION_MODEL, LOCAL_VISION_OVERVIEW, LOCAL_VISION_SHOT, LOCAL_VISION_SPEECH,
                      LOCAL_VISION_SYSTEM, prompt_text)
from .store import uid
from .studio import fingerprint


def read_json(path):
    return path.read_text(encoding='utf-8-sig')


def layer(gain):
    return dict(url='', name='', gain=gain, muted=False)


def scene(name, start, seconds, source, frames, description):
    return dict(id=uid(), name=name, revision=1, seconds=seconds, script=description,
                source=dict(url=source, poster=frames[0]['image'], start=start, duration=seconds),
                frames=frames, sketch='', style='', bindings={}, keys={
                    'first': dict(image='', sketch=''), 'last': dict(image='', sketch='')},
                takes=[], takeId='', mix={k: layer(v) for k, v in
                (('origin', .8), ('voice', 1), ('ambience', .55), ('music', .35))})


def descriptions(config, runtime, output, manifest, context, speech):
    defaults = dict(system=LOCAL_VISION_SYSTEM, overview=LOCAL_VISION_OVERVIEW, shot=LOCAL_VISION_SHOT, speech=LOCAL_VISION_SPEECH)
    worker = getattr(context, 'worker', None)
    settings = worker.vault.read(context.row['owner']) if worker else {}
    instructions = {name: prompt_text(settings, 'vision-' + name, default, LOCAL_VISION_MODEL) for name, default in defaults.items()}
    prompt_signature = fingerprint(instructions) if instructions != defaults else None
    signature = [(s['shot'], s['start_frame'], s['end_frame_exclusive']) for s in manifest['shots']]
    cache_path = output / 'descriptions.json'
    candidates = [cache_path, *(Path(x['descriptions']) for x in runtime.get('knownImports', []) if x.get('descriptions'))]
    for path in candidates:
        if not path.is_file():
            continue
        doc = json.loads(read_json(path))
        plans = doc.get('plans', [])
        boundaries = [(v['shot']['shot'], v['shot']['start_frame'], v['shot']['end_frame_exclusive']) for v in plans]
        if (doc.get('source_sha256') == manifest['source_sha256'] and doc.get('promptSignature') == prompt_signature
                and boundaries == signature and all(v.get('analysis', {}).get('text') for v in plans)):
            if path != cache_path:
                shutil.copyfile(path, cache_path)
            return {v['shot']['shot']: v['analysis']['text'] for v in plans}, path != cache_path
    if not runtime.get('visionRuntime'):
        raise ValueError('Для описания планов подключите локальную Qwen3-VL в runtime.json.')
    context.patch(dict(phase='describing', progress='Qwen3-VL описывает планы'))
    if speech:
        cues = {s['shot']: scene_dialogue(speech, s['start_s'], s['end_s'] - s['start_s'])['cues'] for s in manifest['shots']}
        (output / 'dialogue.json').write_text(json.dumps(cues, ensure_ascii=False), encoding='utf-8')
    prompts_file = output / 'vision-prompts.json'
    prompts_file.write_text(json.dumps(dict(instructions, signature=prompt_signature,
                                            customSystem=instructions['system'] != defaults['system']), ensure_ascii=False), encoding='utf-8')
    process([runtime['analysisPython'], str(config.root / 'server/vision_task.py'), '--root', str(output),
             '--runtime', runtime['visionRuntime'], '--prompts', str(prompts_file)], check=context.check, timeout=86400)
    result = json.loads(read_json(cache_path))
    return {v['shot']['shot']: v['analysis']['text'] for v in result['plans']}, False


def analyze(row, context, media):
    request = row['value']['request']
    if 'sources' not in request:
        return analyze_source(row, context, media, request)

    sources = request['sources']
    scenes = []
    for index, source in enumerate(sources, 1):
        context.patch(dict(phase='storyboard', progress=f"Видео {index} из {len(sources)} · {source['name']}"))
        try:
            result = analyze_source(row, context, media, request | source)
        except InterruptedError:
            raise
        except (OSError, RuntimeError, TimeoutError, ValueError) as error:
            raise ValueError(f"{source['name']} · {error}") from error
        scenes.extend(result['scenes'])

    analysis = dict(planCount=len(scenes), method='FFmpeg')
    dialogue = [s['dialogue'] for s in scenes if 'dialogue' in s]
    if dialogue:
        ready = sum(d['status'] == 'ready' for d in dialogue)
        summary = dict(status='ready' if ready else dialogue[0]['status'],
                       message=f'Речь распознана в {ready} из {len(dialogue)} роликов.')
        analysis['speech'] = speech_summary(summary, scenes)
    return dict(scenes=scenes, analysis=analysis)


def analyze_source(row, context, media, request):
    config = media.config
    owner = row['owner']
    runtime = media.runtime_for(owner)
    source = media.path(owner, request['media'])
    source_key = 'srv:' + request['media']['assetId']
    task = config.data / 'tasks' / row['id']
    task.mkdir(exist_ok=True)
    output = task / 'analysis'
    info = inspect(source)
    if not info['width'] or not info['durationMs']:
        raise ValueError('В файле отсутствует видеодорожка.')
    with source.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    speech = None
    if request.get('transcribe', True):
        try:
            speech = transcript(media, owner, request['media'], info, digest, context, request.get('speechLanguage','auto'))
        except (OSError, RuntimeError, TimeoutError, ValueError) as error:
            if isinstance(error, InterruptedError):
                raise
            speech = dict(status='error', phrases=[], message='Сбой распознавания речи. Можно повторить в сценарии сцены.')
    def with_speech(scenes, analysis):
        for item in scenes:
            item['source']['hasAudio'] = info['hasAudio']
        if speech is not None:
            for item in scenes:
                item['dialogue'] = scene_dialogue(speech, item['source']['start'], item['source']['duration'])
            analysis['speech'] = speech_summary(speech, scenes)
        return dict(scenes=scenes, analysis=analysis)
    if not request.get('split', True):
        frames = []
        duration = info['durationMs'] / 1000
        try:
            frame_length = float(1 / Fraction(info['fps']))
        except (TypeError, ValueError, ZeroDivisionError):
            frame_length = .06
        last_at = max(0, duration - max(.06, frame_length))
        for t in sorted({0, min(duration / 2, last_at), last_at}):
            ref = media.poster(owner, source, t * 1000, context.check)
            frames.append(dict(at=t, image='srv:' + ref['assetId']))
        scenes = [scene(request.get('name') or 'Исходное видео', 0, duration, source_key, frames, '')]
        return with_speech(scenes, dict(planCount=1, sourceSha256=digest, method='FFmpeg', source=info))
    manifest_file = output / 'manifest.json'
    if not manifest_file.exists() or json.loads(read_json(manifest_file)).get('status') != 'complete':
        if not runtime.get('analysisPython') or not runtime.get('splitterRoot'):
            raise ValueError('Подключите локальный TransNetV2 либо выберите импорт одним планом.')
        if output.exists():
            output.rename(task / ('incomplete-' + uid()))
        context.patch(dict(phase='splitting', progress='PyAV и TransNetV2 · разбор и проверка PNG'))
        process([runtime['analysisPython'], str(Path(runtime['splitterRoot']) / 'split_video.py'), str(source),
                 '--output', str(output), '--threshold', '0.5', '--device', runtime.get('analysisDevice', 'auto')],
                check=context.check, timeout=7200)
    manifest = json.loads(read_json(manifest_file))
    if manifest.get('status') != 'complete' or manifest.get('source_sha256') != digest:
        raise ValueError('Раскадровка не соответствует загруженному видео.')
    notes, cached = descriptions(config, runtime, output, manifest, context, speech) if request.get('describe', True) else ({}, False)
    with (output / 'frames.csv').open(encoding='utf-8-sig', newline='') as stream:
        records = {int(item['frame']): item for item in csv.DictReader(stream)}
    scenes = []
    for shot in manifest['shots']:
        context.check()
        count = shot['frame_count']
        first = shot['start_frame']
        context.patch(dict(phase='storyboard', progress=f"План {shot['shot']} из {len(manifest['shots'])}"))
        frames = []
        for index in sorted({first, first + (count - 1) // 2, first + count - 1}):
            record = records[index]
            target = media.temporary('.jpg')
            with Image.open(output / record['file']) as picture:
                picture.thumbnail((960, 720))
                picture.convert('RGB').save(target, quality=93)
            ref = media.save(owner, target, f'Кадр {index}.jpg', 'image/jpeg')
            frames.append(dict(at=max(0, float(record['time_s']) - shot['start_s']), image='srv:' + ref['assetId']))
        scene_doc = scene(f"План {shot['shot']:02d}", shot['start_s'], shot['end_s'] - shot['start_s'],
                          source_key, frames, notes.get(shot['shot'], ''))
        scenes.append(scene_doc)
    with media.store.connect() as db:
        db.execute("UPDATE media SET metadata=json_set(metadata,'$.frameAnalysis',?) WHERE id=? AND owner=? AND sha256=?",
                   (row['id'], request['media']['assetId'], owner, digest))
    return with_speech(scenes, dict(planCount=len(scenes), frameCount=len(records), sourceSha256=digest,
                source=info, descriptionsReused=cached, method='PyAV · TransNetV2' + (' · Qwen3-VL' if notes else ''),
                verified=manifest.get('verification', {})))


def transcribe_existing(row, context, media):
    request = row['value']['request']
    owner, ref = row['owner'], request['media']
    info = inspect(media.path(owner, ref))
    doc = transcript(media, owner, ref, info, media.record(owner, ref['assetId'])['sha256'], context, request.get('speechLanguage','auto'))
    if doc['status'] == 'unavailable':
        raise ValueError('Подключите локальную модель речи и повторите распознавание.')
    updates = {s['id']: scene_dialogue(doc, s['start'], s['duration']) for s in request['targets']}
    return dict(updates=updates, analysis=dict(planCount=len(updates), speech=speech_summary(doc, [dict(dialogue=v) for v in updates.values()])))
