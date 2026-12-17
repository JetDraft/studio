"""One instrumental bed for a project's complete edited timeline."""
import base64
import math
from secrets import randbits

from fastapi import HTTPException

from .media import check_generated_audio, ffmpeg, inspect_generated_audio
from .model_catalog import ACE_STEP, profile_for, profile_ready, role_id, snapshot_profile
from .store import blocks_generation, now
from .studio import fingerprint, key


def tempo(body):
    bpm = body.get('bpm', 90)
    if type(bpm) is not int or not 30 <= bpm <= 300:
        raise HTTPException(400, 'Темп музыки должен быть от 30 до 300 ударов в минуту.')
    return bpm


def plan_film_music(workspace, project, body, settings, config):
    from .providers import MUSIC_MODEL, audio_duration_ms, quote
    from .timeline_audio import layout

    cuts = layout(project)
    if not cuts or body.get('sceneIds') is not None or body.get('sceneId'):
        raise HTTPException(400, 'Сквозная музыка создаётся для всего монтажа.')
    if any(j['projectId'] == project['id'] and j.get('spec', {}).get('audioRole') == 'film-music'
           and blocks_generation(j) for j in workspace['jobs']):
        raise HTTPException(409, 'Музыка этого фильма уже в очереди.')
    model = body.get('model') or role_id(settings, 'film-music', ACE_STEP)
    profile = profile_for(settings, model) if isinstance(model, str) else None
    if not profile or profile['templateId'] not in (ACE_STEP, MUSIC_MODEL) or not profile_ready(settings, model):
        raise HTTPException(409, 'Подключите модель музыки фильма в настройках студии.')
    prompt, bpm = body.get('description', ''), tempo(body)
    if not isinstance(prompt, str) or not 0 < len(prompt.strip()) <= 2000:
        raise HTTPException(400, 'Опишите музыку в пределах 2 000 символов.')
    frames = sum(cut['frames'] for cut in cuts)
    seconds = frames / 24
    ace = profile['templateId'] == ACE_STEP
    native_ms = audio_duration_ms(profile['templateId'], math.ceil(seconds) * 1000)
    request = dict(model=model, prompt=prompt.strip(), durationMs=native_ms, audioRole='film-music',
                   cuts=cuts, filmFrames=frames, previousMusic=(project.get('musicBed') or {}).get('url', ''))
    if ace:
        request['bpm'] = bpm
    connection = snapshot_profile(settings, model)
    return dict(kind='audio', projectId=project['id'], sceneId='', revision=0,
                name=project['name'] + ' · музыка фильма', request=request, provider=connection['adapter'],
                modelProfile=connection, inputSignature=fingerprint(request), quote=quote('audio', request, settings, config.runtime),
                spec=dict(kind='audio', model=model, audioRole='film-music', seconds=seconds,
                          resolution=project['resolution'], script=request['prompt'], style='', start='', end='', refs=[]))


def prepare(providers, row, context, request):
    seconds, seed = request['durationMs'] / 1000, randbits(32)

    def node(name, **inputs):
        return dict(class_type=name, inputs=inputs)

    graph = {
        '1': node('UNETLoader', unet_name='acestep_v1.5_xl_turbo_bf16.safetensors', weight_dtype='default'),
        '2': node('DualCLIPLoader', clip_name1='qwen_0.6b_ace15.safetensors', clip_name2='qwen_4b_ace15.safetensors',
                  type='ace', device='default'),
        '3': node('VAELoader', vae_name='ace_1.5_vae.safetensors'),
        '4': node('TextEncodeAceStepAudio1.5', clip=['2', 0], tags='Instrumental film score, no vocals. ' + request['prompt'],
                  lyrics='[Instrumental]', seed=seed, bpm=request['bpm'], duration=seconds, timesignature='4', language='en',
                  keyscale='C major', generate_audio_codes=True, cfg_scale=2, temperature=.85, top_p=.9, top_k=0, min_p=0),
        '5': node('ConditioningZeroOut', conditioning=['4', 0]),
        '6': node('EmptyAceStep1.5LatentAudio', seconds=seconds, batch_size=1),
        '7': node('ModelSamplingAuraFlow', model=['1', 0], shift=3),
        '8': node('KSampler', model=['7', 0], seed=seed, positive=['4', 0], negative=['5', 0], latent_image=['6', 0],
                  steps=8, cfg=1., sampler_name='euler', scheduler='simple', denoise=1.),
        '9': node('VAEDecodeAudio', samples=['8', 0], vae=['3', 0]),
        '10': node('SaveAudioMP3', audio=['9', 0], filename_prefix='audio/kontrplan', quality='128k'),
    }
    return dict(input=dict(workflow=graph), policy=dict(executionTimeout=900000, ttl=3600000))


def result_bytes(output):
    items = [item for item in output.get('files', []) if isinstance(item, dict) and item.get('kind') == 'audio'
             and str(item.get('filename', '')).lower().endswith('.mp3')]
    data = items[0].get('data') if len(items) == 1 else None
    if not isinstance(data, str) or not data or len(data) > 9_400_000:
        raise ValueError('Воркер ACE-Step не вернул MP3 допустимого размера.')
    return base64.b64decode(data, validate=True)


def finish_recording(media, row, context, path):
    request = context.state()['request']
    inspect_generated_audio(path, context, minimum_ms=request['durationMs'] * .8)
    target = request['filmFrames'] / 24 if 'filmFrames' in request else request['durationMs'] / 1000
    output = media.temporary('.mp3')
    try:
        ffmpeg(['-stream_loop', '-1', '-i', path, '-map', '0:a:0', '-t', target, '-ar', '48000', '-ac', 2,
                '-c:a', 'libmp3lame', '-b:a', '192k', output], check=context.check)
        metadata = check_generated_audio(output, 'music', context, minimum_ms=round(target * 1000) - 24)
        material = media.save(row['owner'], output, 'Музыка фильма.mp3', 'audio/mpeg', metadata)
        return dict(sound=dict(media=material, durationMs=round(target * 1000)))
    finally:
        output.unlink(missing_ok=True)


def apply(project, job, result):
    from .timeline_audio import layout

    request = job['request']
    sound = result['sound']
    job.update(output=key(sound['media']), duration=sound['durationMs'] / 1000)
    previous = (project or {}).get('musicBed') or {}
    if not project or layout(project) != request['cuts'] or previous.get('url', '') != request['previousMusic']:
        job['status'] = 'stale'
        return
    project['musicBed'] = dict(gain=.35, fadeIn=.4, fadeOut=.6) | previous | dict(
        url=job['output'], name='Музыка фильма', duration=job['duration'])
    job['appliedAt'] = now()
