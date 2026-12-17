"""Runpod queue transport and the MiniMax H3 workflow for worker-comfyui."""
import base64
import binascii
import json
import math
import re
import shutil
import ssl
from pathlib import PurePosixPath
from secrets import randbits
from uuid import UUID, uuid5

import httpx
from fastapi import HTTPException

from . import film_music, runpod_bf16, runpod_image
from .store import now
from .video_models import H3_FRAME_SIZES, RUNPOD_BF16, RUNPOD_LTX


MAX_REQUEST_BYTES = 9_500_000
MAX_INLINE_VIDEO_BYTES = 7_000_000
EXECUTION_TIMEOUT = 720_000
JOB_TTL = 3_600_000
REMOTE_ID = re.compile(r'[A-Za-z0-9_-]{1,160}')


def workflow(request, images, audio=None, *, video=None, seed=None):
    references = request['mode'] == 'reference-to-video'
    timed = references and request.get('timedKeyframes')
    variant = 'ref2va' if references else 'fl2va'
    adapter = ('minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors' if references else
               'minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors')
    width, height = H3_FRAME_SIZES[request['resolution']]
    if request.get('aspectRatio') == '9:16':
        width, height = height, width

    def node(class_type, **inputs):
        return dict(class_type=class_type, inputs=inputs)

    # H3 rounds up to 17n + 5 frames. Anchor the closing composition inside the portion we keep.
    model_frames = math.ceil(request['durationMs'] * 24 / 1000)
    visible_frames = round(request['visibleDurationMs'] * 24 / 1000) if request.get('visibleDurationMs') else model_frames
    length = 17 * math.ceil((model_frames - 5) / 17) + 5
    conditioning = dict(clip=['2', 0], vae=['3', 0], prompt=request['prompt'],
                        width=width, height=height, length=length)
    graph = {
        '1': node('UNETLoader', unet_name=f'minimax_h3_{variant}_pruned_int8_convrot.safetensors', weight_dtype='default'),
        '2': node('CLIPLoader', clip_name='qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors', type='minimax', device='default'),
        '3': node('VAELoader', vae_name='minimax_h3_video_vae_int8_convrot.safetensors'),
        '4': node('VAELoader', vae_name='minimax_h3_audio_vae_fp32.safetensors'),
        '5': node('LoraLoaderModelOnly', model=['1', 0], lora_name=adapter, strength_model=1.0),
        '7': node('BasicGuider', model=['5', 0], conditioning=['6', 0]),
        '8': node('KSamplerSelect', sampler_name='res_multistep'),
        '9': node('BasicScheduler', model=['5', 0], scheduler='simple', steps=4 if references else 8, denoise=1.0),
        '10': node('RandomNoise', noise_seed=randbits(48) if seed is None else seed),
        '11': node('SamplerCustomAdvanced', noise=['10', 0], guider=['7', 0], sampler=['8', 0],
                   sigmas=['9', 0], latent_image=['6', 1]),
        '12': node('VAEDecode', samples=['11', 0], vae=['3', 0]),
        '14': node('CreateVideo', images=['12', 0], fps=24, bit_depth=8),
        '15': node('SaveVideo', video=['14', 0], filename_prefix='video/kontrplan', format='mp4', codec='h264'),
    }
    if request.get('audio') is not False:
        graph['13'] = node('VAEDecodeAudio', samples=['11', 0], vae=['4', 0])
        graph['14']['inputs']['audio'] = ['13', 0]
    guides = request['images'] if timed else []
    positive = ['6', 0]
    for index, name in enumerate(images):
        identifier = str(20 + index)
        graph[identifier] = node('LoadImage', image=name)
        if index < len(guides):
            guide = str(40 + index)
            frame = min(visible_frames - 1, round(guides[index]['at'] * 24))
            graph[guide] = node('MiniMaxH3AddGuide', positive=positive, latent=['6', 1], vae=['3', 0],
                                image=[identifier, 0], frame_idx=frame)
            positive = [guide, 0]
            continue
        field = (f'ref_images.ref_image_{index - len(guides)}' if references else
                 'last_frame' if request.get('endOnly') or index == 1 else 'first_frame')
        conditioning[field] = [identifier, 0]
        if field == 'last_frame' and length > visible_frames:
            graph['40'] = node('MiniMaxH3AddGuide', positive=positive, latent=['6', 1], vae=['3', 0],
                               image=[identifier, 0], frame_idx=visible_frames - 1)
            positive = ['40', 0]
    if references:
        conditioning.update(audio_vae=['4', 0], ref_image_size='match')
        if video:
            graph['16'] = node('LoadVideo', file=video)
            graph['17'] = node('GetVideoComponents', video=['16', 0])
            conditioning['ref_videos.ref_video_0'] = ['17', 0]
            if request.get('referenceVideoAudio'):
                conditioning['ref_video_audios.ref_video_audio_0'] = ['17', 1]
        # An explicitly timed composition may also be visible to Qwen as a Picture.
        # Appearance-only inputs never become Add Guide nodes.
        for item in request.get('keyframePictures', []):
            field = f"ref_images.ref_image_{item['picture'] - 1}"
            conditioning.setdefault(field, [str(20 + item['guide']), 0])
        if audio:
            graph['18'] = node('LoadAudio', audio=audio)
            conditioning['ref_audios.ref_audio_0'] = ['18', 0]
            if timed:
                graph['50'] = node('MiniMaxH3AddGuide', positive=positive, latent=['6', 1], audio_vae=['4', 0],
                                   audio=['18', 0], frame_idx=0)
                positive = ['50', 0]
    graph['6'] = node('MiniMaxH3ReferenceToVideo' if references else 'MiniMaxH3ImageToVideo', **conditioning)
    graph['7']['inputs']['conditioning'] = positive
    return graph, [width, height]


def prepare(providers, row, context, request):
    files = []
    owner = row['owner']
    aspect = request.get('aspectRatio', '16:9')
    template = context.state().get('modelProfile', {}).get('templateId', request['model'])
    bf16 = template in RUNPOD_BF16
    references = request['mode'] == 'reference-to-video' and not bf16
    timed = references and request.get('timedKeyframes')
    if bf16 and request.get('visualReferences'):
        raise ValueError('Примените отдельные референсы внешности при подготовке ключевых кадров.')
    for index, item in enumerate([*request.get('images', []), *request.get('visualReferences', [])]):
        context.check()
        # Preserve the composition's aspect for keyframes. Keep the full reference sheet.
        picture = providers.media.picture(owner, item['media'], aspect if not references or 'at' in item else None)
        files.append(dict(name=f'{row["id"]}-{index}.jpg', image=base64.b64encode(picture).decode('ascii')))
    names = [item['name'] for item in files]
    video_name = None
    if references and (material := request.get('referenceVideo')):
        motion_options = (dict(minimum=request['durationMs'] / 1000, limit_to_source=True)
                          if request.get('continuityMotion') else {})
        clip = providers.media.clip(owner, material, '480p', aspect_ratio=aspect,
                                    silent=not request.get('referenceVideoAudio'), check=context.check, **motion_options)
        try:
            video_name = f'{row["id"]}-reference.mp4'
            files.append(dict(name=video_name, image=base64.b64encode(clip.read_bytes()).decode('ascii')))
        finally:
            clip.unlink(missing_ok=True)
    audio_name = None
    if material := request.get('referenceAudio'):
        audio = providers.media.source_audio(owner, material, check=context.check, mp3=not (bf16 or timed),
                                             **({'pad_to_ms': runpod_bf16.ltx_audio_ms(request['durationMs'])}
                                                if template == RUNPOD_LTX else {'pad_to_ms': request['durationMs']}
                                                if timed else {}))
        try:
            audio_name = f'{row["id"]}{audio.suffix}'
            files.append(dict(name=audio_name, image=base64.b64encode(audio.read_bytes()).decode('ascii')))
        finally:
            audio.unlink(missing_ok=True)
    graph, size = (runpod_bf16.workflow(template, request, names, audio_name, randbits(48)) if bf16 else
                   workflow(request, names, audio_name, video=video_name))
    payload = dict(input=dict(workflow=graph, images=files),
                   policy=dict(executionTimeout=1_800_000 if bf16 else EXECUTION_TIMEOUT, ttl=JOB_TTL))
    context.patch(dict(expectedVideoSize=size, phase='preparing'))
    return payload


def accept(providers, row, context, identifier, status):
    changes = dict(providerTaskId=identifier, submissionState='accepted', phase='processing',
                   providerCheckedAt=now(), providerState=status)
    try:
        providers.store.patch_job(row['id'], changes, row['lease'])
    except (InterruptedError, HTTPException):
        # A stop can arrive while /run is accepting the request. Cancel that job as soon as its ID arrives.
        cancelled = providers.store.acknowledge_cancelled_runpod(row['id'], row['lease'], changes)
        if cancelled:
            from .app import settle_remote_cancel
            settle_remote_cancel(providers.store, providers, row['owner'], cancelled)
        raise InterruptedError('Задание остановлено') from None
    context.check()


def completed_video(response, context, staged):
    output = response.get('output')
    if not isinstance(output, dict) or output.get('error'):
        fail(context, 'COMPLETED', (output or {}).get('error') if isinstance(output, dict) else None)
    if isinstance(gpu := output.get('gpuName'), str) and gpu.strip():
        context.patch(dict(providerGpu=gpu.strip()[:120]))
    item = next((item for item in output.get('images') or [] if isinstance(item, dict)
                 and PurePosixPath(str(item.get('filename'))).suffix.lower() == '.mp4'), None)
    if not item or not isinstance(item.get('data'), str):
        fail(context, 'COMPLETED', 'В ответе воркера нет MP4.')
    if item.get('type') == 's3_url':
        context.patch(dict(outputUrl=item['data'], submissionState='completed'))
        return
    if item.get('type') != 'base64' or len(item['data']) > ((MAX_INLINE_VIDEO_BYTES + 2) // 3) * 4:
        fail(context, 'COMPLETED', 'Формат или размер результата воркера не поддерживается.')
    try:
        contents = base64.b64decode(item['data'], validate=True)
    except binascii.Error:
        fail(context, 'COMPLETED', 'Ответ воркера содержит повреждённый MP4.')
    stage_result(contents, context, staged)


def stage_result(contents, context, staged):
    temp = staged.with_suffix('.part')
    try:
        temp.write_bytes(contents)
        context.check()
        temp.replace(staged)
    finally:
        temp.unlink(missing_ok=True)
    context.patch(dict(submissionState='completed'))


def fail(context, status, message=None):
    context.patch(dict(providerTerminalError=True, providerState=status, providerCheckedAt=now()))
    description = 'Runpod завершил задание с ошибкой (' + status + ').'
    raise ValueError(description + (' ' + str(message)[:800] if message else ''))


def generate(providers, row, context, connection, *, request=None, music_step=None):
    state = context.state()
    image_job = state['kind'] == 'image'
    music_job = (request or state['request']).get('audioRole') in ('film-music', 'music')
    endpoint = connection['baseUrl']
    headers = {'Authorization': 'Bearer ' + connection['key']}
    remote = state.get('providerTaskId')
    submission = row
    if music_step:
        step_id = str(uuid5(UUID(row['id']), music_step))
        if remote and (state.get('provider') != 'runpod' or state.get('stepRequestId') != step_id):
            raise ValueError('Сохранённый запрос Runpod относится к другому фрагменту музыки.')
        context.patch(dict(provider='runpod', stepRequestId=step_id))
        submission = dict(row, id=step_id)
    if not remote:
        payload = None
        if not state.get('submissionAttempted'):
            prepare_job = film_music.prepare if music_job else runpod_image.prepare if image_job else prepare
            payload = prepare_job(providers, row, context, request or state['request'])
            if len(json.dumps(payload).encode()) > MAX_REQUEST_BYTES:
                raise ValueError('Референсы превышают лимит запроса Runpod. Сократите видео-референс или уменьшите размер изображений.')
        result = providers.paid(submission, context, 'POST', endpoint + '/run', headers=headers, timeout=45, json=payload)
        remote = result.get('id') if isinstance(result, dict) else None
        if not isinstance(remote, str) or not REMOTE_ID.fullmatch(remote):
            context.patch(dict(submissionState='uncertain'))
            raise ValueError('Runpod не подтвердил ID задачи. Проверьте историю по времени отправки.')
        accept(providers, row, context, remote, result.get('status', 'IN_QUEUE'))

    suffix = '.mp3' if music_job else '.png' if image_job else '.mp4'
    staged = providers.media.temporary(suffix).with_name('runpod-' + (submission['id'] if music_step else 'result') + suffix)
    failures = 0
    while True:
        state = context.check()
        if not image_job and not music_job and state.get('outputUrl'):
            return providers.download_result(row, context, state['outputUrl'], 'video')
        if staged.is_file():
            context.patch(dict(phase='downloading', submissionState='completed'))
            if music_step:
                # The score renderer normalizes and checkpoints the uncut source.
                return staged
            candidate = providers.media.temporary(suffix)
            try:
                shutil.copyfile(staged, candidate)
                if music_job:
                    output = film_music.finish_recording(providers.media, row, context, candidate)
                elif image_job:
                    output = {'image': providers.media.save(row['owner'], candidate, 'Опорный кадр FLUX.3.png', 'image/png')}
                else:
                    output = providers.video_result(row, context, candidate)
            finally:
                candidate.unlink(missing_ok=True)
            staged.unlink(missing_ok=True)
            return output
        try:
            response = providers.request('GET', endpoint + '/status/' + remote, headers=headers, check=context.check).json()
        except (httpx.TransportError, ssl.SSLError, RuntimeError) as error:
            code = getattr(error, 'provider_status', 0)
            if code and code < 500 and code not in (404, 408, 425, 429):
                raise
            failures += 1
            if code == 404 and state.get('submittedAt', 0) + JOB_TTL < now():
                fail(context, 'EXPIRED', 'Истёк срок хранения результата.')
            if failures >= 24:
                raise RuntimeError('Runpod временно недоступен. Возобновите получение по сохранённому ID.') from error
            context.patch(dict(phase='waiting', error='Нет ответа Runpod. Повторный опрос той же задачи.'))
        else:
            failures = 0
            if response.get('id') != remote:
                raise ValueError('Runpod вернул другую задачу.')
            status = response.get('status', '')
            if status == 'COMPLETED':
                context.patch(dict(providerState=status, providerCheckedAt=now(), error=None))
                if image_job or music_job:
                    output = response.get('output')
                    if not isinstance(output, dict) or output.get('error'):
                        fail(context, status, output.get('error') if isinstance(output, dict) else None)
                    try:
                        contents = film_music.result_bytes(output) if music_job else runpod_image.result_bytes(output)
                    except ValueError as error:
                        fail(context, status, str(error))
                    stage_result(contents, context, staged)
                else:
                    completed_video(response, context, staged)
                continue
            if status not in ('IN_QUEUE', 'IN_PROGRESS'):
                output = response.get('output')
                details = output.get('details') if isinstance(output, dict) else None
                message = ' '.join(item.strip() for item in details if isinstance(item, str)) if isinstance(details, list) else ''
                fail(context, str(status), message or response.get('error'))
            context.patch(dict(phase='processing', providerState=status, providerCheckedAt=now(), error=None))
        context.sleep(5)
