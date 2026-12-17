"""Video input contracts used by the planner and provider adapters."""

RESOLUTIONS = ('360p', '480p', '540p', '720p', '768p', '1080p', '1440p', '2160p')
HD = ('720p', '1080p')
DEFAULT_WORK_MODE = 'photo-audio-prompt'
WORK_MODES = {
    'photo-prompt': 'frames',
    'photo-audio': 'voice',
    'photo-audio-prompt': 'voice',
    'photo-video-prompt': 'reference',
    'photo-audio-video-prompt': 'reference',
}
UHD = ('720p', '1080p', '2160p')
WAN = ('480p', '720p', '1080p')
WAN_3_FRAME_SIZES = {'480p': (832, 480), '720p': (1280, 720), '1080p': (1920, 1080)}
H3 = ('480p', '768p')
H3_FRAME_SIZES = {'480p': (832, 480), '768p': (1344, 768)}
FLUX_VIDEO_FRAME_SIZES = {'720p': (1280, 704), '1080p': (1920, 1088)}
SEEDANCE_2_FRAME_SIZES = {'480p': (864, 496)}
H3_PROMPT_SETTINGS = {'promptExpansion': 'disabled'}
RUNPOD_H3 = 'runpod/minimax-h3'
RUNPOD_H3_REFERENCES = 'runpod/minimax-h3/references'
RUNPOD_H3_TEMPLATES = (RUNPOD_H3, RUNPOD_H3_REFERENCES)
H3_REFERENCE_FIELDS = ('ref_images', 'ref_videos', 'ref_audios')
RUNPOD_WAN = 'runpod/wan-2.2-i2v-a14b'
RUNPOD_LTX = 'runpod/ltx-2.5-dev-22b'
RUNPOD_BF16 = (RUNPOD_WAN, RUNPOD_LTX)
BF16_GPU = dict(name='RTX PRO 6000 Blackwell', vramGb=96, precision='BF16', usdPerHour=3.69)
LTX_AUDIO_MODEL = 'lightricks:ltx@2.3-audio'
LTX_AUDIO_FPS = 25
FAL_EDIT_PREFIX = 'Edit @Video1. '
FAL_EDIT_REFERENCE = '\nMatch the target appearance of @Image1 throughout the clip.'


def fal_edit_reference(count):
    if count <= 1:
        return FAL_EDIT_REFERENCE if count else ''
    markers = ', '.join(f'@Image{i + 1}' for i in range(count))
    return f'\nUse {markers} as appearance references throughout the clip.'


def video(provider, identifier, label, sizes, seconds, *, frames=2, modes=('frames-to-video',),
          prompt_limit=None, rates=None, whole_seconds=True, **options):
    item = dict(id=identifier, label=label, provider=provider, modes=list(modes),
                resolutions=list(sizes), maxImages=frames, unit='credits' if provider == 'vidu' else 'USD', **options)
    if isinstance(seconds, list):
        item['durations'] = seconds
    else:
        item['minSeconds'], item['maxSeconds'] = seconds
        item.setdefault('integerSeconds', whole_seconds and 'frames-to-video' in modes)
    if prompt_limit:
        item['promptLimit'] = prompt_limit
    if rates:
        item['rates'] = dict(zip(sizes, rates, strict=True))
    return item


def runware(*args, **kwargs):
    return video('runware', *args, **kwargs)


def fal(*args, **kwargs):
    return video('fal', *args, **kwargs)


# Runware's supported first/last, first-only, source-video and audio-driven contracts.
# Resolution aliases are applied only at the provider boundary. The editor stores heights.
FEATURED = [
    video('vidu', 'viduq3-pro', 'Vidu Q3 Pro', HD, (1, 16), lastFrame=True, prompt_limit=20000, rates=(20, 24)),
    video('vidu', 'viduq3-pro-fast', 'Vidu Q3 Pro Fast', HD, (1, 16), lastFrame=True, prompt_limit=20000, rates=(12, 16)),
    runware('bytedance:seedance@2.5', 'Seedance 2.5', (*WAN, '2160p'), (4, 30), prompt_limit=50000,
            rates=(.1025, .2304, .61354, .92129)),
    runware('klingai:kling-video@4.0', 'Kling Video 4.0', HD, (3, 30), prompt_limit=26000,
            nonAsciiLimit=11000, visualRefs=8, referenceVideoResolution='720p', rates=(.157, .235)),
    runware('minimax:h3@max', 'MiniMax H3 Max', H3, (5, 15), prompt_limit=7000, sizesByResolution=H3_FRAME_SIZES,
            runwareSettings=H3_PROMPT_SETTINGS, rates=(.05, .08)),
    runware('bfl:flux@3-video', 'FLUX 3 Video', HD, (5, 20), sizesByResolution=FLUX_VIDEO_FRAME_SIZES, rates=(.17, .29)),
    runware('alibaba:wan@3.0', 'Wan 3.0', WAN, (2, 30), prompt_limit=20000,
            rates=(.05, .10, .20), sizing='dimensions', sizesByResolution=WAN_3_FRAME_SIZES),
    runware('alibaba:wan@3.0-prime', 'Wan 3.0 Prime', WAN, (2, 30), prompt_limit=20000,
            rates=(.068, .14, .28), sizing='dimensions', sizesByResolution=WAN_3_FRAME_SIZES),
    runware('google:3@2', 'Google Veo 3.1', UHD, [4, 6, 8], prompt_limit=3000, rates=(.4, .4, .6)),
    runware('google:3@3', 'Google Veo 3.1 Fast', UHD, [4, 6, 8], prompt_limit=3000, rates=(.15, .15, .35)),
    runware('prunaai:p-video@2-pro', 'Pruna P-Video-2-Pro', H3, (5, 15), prompt_limit=10000,
            runwareSettings={'mode': 'quality'}, sizesByResolution=H3_FRAME_SIZES, visualRefs=7, rates=(.04, .075)),
    runware('prunaai:p-video@2', 'Pruna P-Video-2', HD, (1, 20), prompt_limit=2048,
            sizesByResolution=FLUX_VIDEO_FRAME_SIZES, rates=(.025, .05)),
    runware('xai:grok-imagine@video-1.5', 'Grok Imagine Video 1.5', WAN, (1, 15), frames=1,
            prompt_limit=64000, sizesByResolution={'480p': (848, 480), '1080p': (1904, 1072)},
            rates=(.08, .14, .25), inputImageRate=.01),
    runware('runway:1@2', 'Runway Gen-4.5', ('720p',), [5, 8, 10], frames=1, prompt_limit=1000,
            sizing='runway-aspect', rates=(.12,)),
    runware('heygen:video@1.0', 'HeyGen Video 1.0', ('480p', '768p', '1080p', '1440p'), (5, 30),
            frames=1, prompt_limit=32000,
            sizesByResolution=H3_FRAME_SIZES | {'1080p': (1890, 1080), '1440p': (2856, 1632)},
            rates=(.02, .036, .10, .10)),
    runware('minimax:h3@0', 'MiniMax H3', ('768p', '1440p'), (4, 15), prompt_limit=7000,
            sizesByResolution=H3_FRAME_SIZES, runwareSettings=H3_PROMPT_SETTINGS, rates=(.08, .13)),
    runware('minimax:h3@max-turbo', 'MiniMax H3 Max Turbo', H3, (5, 15), prompt_limit=7000,
            sizesByResolution=H3_FRAME_SIZES, runwareSettings=H3_PROMPT_SETTINGS, rates=(.025, .04)),
    runware('klingai:kling-video@3-4k', 'Kling Video 3.0 4K', ('2160p',), (3, 15), sizing='fixed',
            prompt_limit=2500, rates=(.42,)),
    runware('klingai:kling-video@3-pro', 'Kling Video 3.0 Pro', ('1080p',), (3, 15), sizing='fixed',
            prompt_limit=2500, rates=(.112,)),
    runware('klingai:kling-video@3.0-turbo', 'Kling Video 3.0 Turbo', HD, (3, 15), frames=1,
            prompt_limit=2500, rates=(.112, .14)),
    runware('lightricks:ltx@2.3', 'LTX 2.3', HD, (1, 20), sizing='ltx-aspect',
            prompt_limit=10000, whole_seconds=False, runwareSettings={'enhancePrompt': False}, rates=(.04,.08)),
    runware('bytedance:seedance@2.0', 'Seedance 2.0', (*WAN, '2160p'), (4, 15), prompt_limit=10000,
            sizesByResolution=SEEDANCE_2_FRAME_SIZES, rates=(.07, .16, .40, .8559)),
    runware('bytedance:seedance@2.0-fast', 'Seedance 2.0 Fast', ('480p', '720p'), (4, 15),
            prompt_limit=10000, sizesByResolution=SEEDANCE_2_FRAME_SIZES, rates=(.06, .13)),
    runware('alibaba:happyhorse@1.1', 'HappyHorse 1.1', HD, (3, 15), frames=1,
            prompt_limit=2500, visualRefs=9, rates=(.14, .18)),
    runware('pixverse:1@8', 'PixVerse V6', ('360p', '540p', '720p', '1080p'), (1, 15), prompt_limit=5000),
    runware('bfl:flux@video-edit-fast', 'FLUX Video Edit [fast]', ('720p',), (.7, 15),
            frames=0, modes=('video-to-video',), sizing='fixed', prompt_limit=4096, rates=(.03,)),
    runware('prunaai:p-video@2-pro-replace', 'Pruna P-Video-2-Pro Replace',
            ('480p', '768p', '1080p', '1440p', '2160p'), (1, 120), frames=1, modes=('video-to-video',),
            sourceImages='referenceImages', visualRefs=1, prompt_limit=4000, rates=(.05, .10, .12, .14, .18)),
    runware('prunaai:p-video@2-audio', 'Pruna P-Video-2 · по аудио', HD, (1, 20), modes=('audio-to-video',),
            nativeId='prunaai:p-video@2', prompt_limit=2048, whole_seconds=False, rates=(.025, .05)),
    runware('prunaai:p-video@2-pro-avatar', 'Pruna P-Video-2-Pro Avatar',
            ('480p', '768p', '1080p', '1440p', '2160p'), (1, 180), frames=1, modes=('audio-to-video',),
            sourceImages='image', whole_seconds=False, audioMaxByResolution={'2160p': 125}, rates=(.02, .04, .06, .08, .12)),
    # At 25 fps, 497 frames is the last valid LTX frame count within Runware's 20-second limit.
    runware(LTX_AUDIO_MODEL, 'LTX 2.3 · по аудио', HD, (1, 19.88), frames=1, modes=('audio-to-video',),
            nativeId='lightricks:ltx@2.3', sizing='ltx-aspect', speechOnly=True, sendAudioDuration=True,
            prompt_limit=10000, rates=(.04, .08), runwareSettings={'enhancePrompt': False}),
    fal('fal-ai/kling-video/v1/pro/ai-avatar', 'Kling AI Avatar Pro', ('1080p',), (2, 300),
        frames=1, modes=('audio-to-video',), sourceImages='image', speechOnly=True, whole_seconds=False, rates=(.115,)),
    fal('fal-ai/kling-video/v1/standard/ai-avatar', 'Kling AI Avatar Standard', ('720p',), (2, 300),
        frames=1, modes=('audio-to-video',), speechOnly=True, rates=(.0562,)),
    fal('minimax/h3-max/lip-sync/image-to-video', 'MiniMax H3 Max Lip Sync', ('480p', '768p', '1080p', '1440p'), (5, 900),
        frames=1, modes=('audio-to-video',), speechOnly=True, noPrompt=True, sendResolution=True,
        rates=(.05, .08, .16, .32)),
    fal('fal-ai/bytedance/omnihuman/v1.5', 'OmniHuman 1.5', HD, (1, 60),
        frames=1, modes=('audio-to-video',), speechOnly=True, sendResolution=True,
        audioMaxByResolution={'720p': 59.999, '1080p': 29.999}, rates=(.16, .16)),
    fal('fal-ai/ltx-2.3/audio-to-video', 'LTX 2.3 Audio-to-Video', ('1080p',), (2, 10),
        frames=1, modes=('audio-to-video',), speechOnly=True, sendAspectRatio=True, rates=(.10,)),
    fal('fal-ai/wan/v2.7/image-to-video-audio', 'Wan 2.7 · по аудио', HD, (2, 15),
        frames=1, modes=('reference-to-video',), nativeId='fal-ai/wan/v2.7/image-to-video',
        referenceFields=('image_url', None, 'audio_url'), audioBounds=(2, 30), prompt_limit=5000,
        integerSeconds=True, referenceMarker='', falSettings={'enable_prompt_expansion': False}),
    fal('bytedance/seedance-2.0/fast/reference-to-video', 'Seedance 2.0 Fast · референсы', ('480p', '720p'), (4, 15),
        frames=9, modes=('reference-to-video',), referenceFields=('image_urls', 'video_urls', 'audio_urls'),
        audioBounds=(2, 15), videoBounds=(2, 15), referenceMarker='at', durationFormat='string',
        integerSeconds=True, sendAspectRatio=True),
    fal('bytedance/seedance-2.5/flash/reference-to-video', 'Seedance 2.5 Flash · референсы', ('480p', '720p'), (4, 30),
        frames=10, modes=('reference-to-video',), referenceFields=('image_urls', 'video_urls', 'audio_urls'),
        audioBounds=(1.8, 30.2), videoBounds=(1.8, 30.2), referenceMarker='at', durationFormat='string',
        integerSeconds=True, sendAspectRatio=True, falSettings={'task': 'reference'}),
    fal('fal-ai/wan/v2.7/reference-to-video', 'Wan 2.7 · фото и видео', HD, (2, 10),
        frames=8, modes=('reference-to-video',), referenceFields=('reference_image_urls', 'reference_video_urls', None),
        videoBounds=(2, 15), referenceMarker='', prompt_limit=5000, integerSeconds=True, sendAspectRatio=True),
    video('vidu', 'viduq4-preview-audio', 'Vidu Q4 Preview · аудиореференс', ('540p', '720p', '1080p'), (3, 16),
          frames=15, modes=('reference-to-video',), nativeId='viduq4-preview', referenceFields=('images', None, 'sounds'),
          referenceMarker='vidu', referenceFrames=True, visualRefs=13, audioBounds=(3, 12), integerSeconds=True,
          prompt_limit=20000, rates=(9, 19, 24)),
    fal('minimax/h3-max/reference-to-video', 'MiniMax H3 Max · референсы', ('480p', '768p', '1080p'), (.92, 15),
        frames=9, modes=('reference-to-video',), referenceFields=('reference_image_urls', 'reference_video_urls', 'reference_audio_urls'),
        audioBounds=(2, 15), videoBounds=(2, 15), referenceMarker='plain',
        referenceImageRoles=True, referenceOpeningField='image_url', sendAspectRatio=True,
        falSettings={'prompt_expansion_mode': 'disabled'}),
    fal('kling/v4/image-to-video', 'Kling 4.0', HD, (3, 30), prompt_limit=26000,
        startField='start_image_url', endField='end_image_url', sendResolution=True),
    fal('kling/v4/flash/image-to-video', 'Kling 4.0 Flash', ('720p',), (3, 20), frames=1, prompt_limit=26000,
        startField='start_image_url', sendResolution=True),
    fal('minimax/h3-max/image-to-video', 'MiniMax H3 Max', ('480p', '768p', '1080p'), (.92, 15),
        prompt_limit=50000, endField='end_image_url', sendResolution=True, whole_seconds=False,
        falSettings={'prompt_expansion_mode':'disabled'}),
    fal('fal-ai/kling-video/v3/pro/image-to-video', 'Kling 3.0 Pro', ('1080p',), (3, 15), prompt_limit=2500,
        startField='start_image_url', endField='end_image_url', durationFormat='string'),
    fal('fal-ai/veo3.1/first-last-frame-to-video', 'Google Veo 3.1', UHD, [4, 6, 8], prompt_limit=20000,
        startField='first_frame_url', endField='last_frame_url', lastFrame=True, durationFormat='seconds',
        sendResolution=True, sendAspectRatio=True),
    fal('fal-ai/veo3.1/fast/first-last-frame-to-video', 'Google Veo 3.1 Fast', UHD, [4, 6, 8], prompt_limit=20000,
        startField='first_frame_url', endField='last_frame_url', lastFrame=True, durationFormat='seconds',
        sendResolution=True, sendAspectRatio=True),
    fal('fal-ai/wan/v2.7/image-to-video', 'Wan 2.7', HD, (2, 15), prompt_limit=5000,
        endField='end_image_url', sendResolution=True, falSettings={'enable_prompt_expansion': False}),
]

VIDEO_MODELS = [
    video('vidu', 'viduq3-turbo', 'Vidu Q3 Turbo', ('540p', '720p', '1080p'), (1, 16), lastFrame=True, prompt_limit=20000,
          rates=(8, 12, 14), endOnlyMinSeconds=3, referenceRates={'540p': 4, '720p': 10, '1080p': 14}),
    {'id': 'vidu-s2-editing', 'provider': 'vidu', 'label': 'Vidu S2 Editing', 'modes': ['video-to-video'], 'resolutions': ['540p'], 'minSeconds': 3, 'maxSeconds': 600, 'maxImages': 1, 'rate': 1, 'unit': 'credits', 'referenceOnly': True},
    {'id': 'viduq4-preview', 'provider': 'vidu', 'label': 'Vidu Q4 Preview · референсы', 'modes': ['frames-to-video'], 'resolutions': ['540p', '720p', '1080p'], 'minSeconds': 3, 'maxSeconds': 16, 'integerSeconds': True, 'maxImages': 15, 'referenceFrames': True, 'visualRefs': 13, 'promptLimit': 20000, 'rates': {'540p': 9, '720p': 19, '1080p': 24}, 'unit': 'credits'},
    *FEATURED,
    {'id': 'fal-ai/kling-video/o3/pro/video-to-video/edit', 'promptLimit': 2500, 'promptReserve': len(FAL_EDIT_PREFIX + fal_edit_reference(4)), 'provider': 'fal', 'label': 'Kling O3 Edit Pro', 'modes': ['video-to-video'], 'resolutions': ['720p'], 'minSeconds': 3, 'maxSeconds': 15, 'maxImages': 4, 'visualRefs': 4, 'combinedImageLimit': 4, 'rate': .14, 'unit': 'USD'},
    {'id': 'fal-ai/kling-video/v2.5-turbo/pro/image-to-video', 'endField': 'tail_image_url', 'durationFormat': 'string', 'promptLimit': 2500, 'provider': 'fal', 'label': 'Kling 2.5 Turbo Pro', 'modes': ['frames-to-video'], 'resolutions': ['1080p'], 'durations': [5, 10], 'maxImages': 2, 'rate': .07, 'unit': 'USD', 'lastFrame': True},
    {'id': 'luma:ray@3.2-edit', 'nativeId': 'luma:ray@3.2', 'provider': 'runware', 'label': 'Luma Ray 3.2 · правки', 'modes': ['video-to-video'], 'resolutions': ['540p', '720p', '1080p'], 'minSeconds': 1, 'maxSeconds': 18, 'minBillable': 5, 'maxImages': 1, 'rates': {'540p': .144, '720p': .216, '1080p': .432}, 'unit': 'USD'},
    {'id': 'luma:ray@3.2', 'provider': 'runware', 'label': 'Luma Ray 3.2 · кадры', 'modes': ['frames-to-video'], 'resolutions': ['540p', '720p', '1080p'], 'durations': [5], 'maxImages': 2, 'rates': {'540p': .03, '720p': .06, '1080p': .24}, 'unit': 'USD', 'lastFrame': True},
    video('runpod', RUNPOD_H3, 'MiniMax H3', H3, (5, 15), frames=8, visualRefs=9,
          modes=('frames-to-video', 'text-to-video', 'reference-to-video'), lastFrame=True, endOnlyMode='native',
          referenceFields=H3_REFERENCE_FIELDS, audioReferenceWithoutFrames=True, referenceAudioSetsMinimum=True,
          audioBounds=(.001, 15),
          referenceSetsDuration=True, videoBounds=(5, 15),
          prompt_limit=6000),
    video('runpod', RUNPOD_H3_REFERENCES, 'MiniMax H3 · референсы', H3, (5, 15),
          frames=9, modes=('reference-to-video', 'text-to-video'), integerSeconds=True, prompt_limit=6000,
          referenceFields=H3_REFERENCE_FIELDS, audioReferenceWithoutFrames=True, referenceAudioSetsMinimum=True,
          audioBounds=(.001, 15),
          referenceSetsDuration=True, videoBounds=(5, 15)),
    video('runpod', RUNPOD_WAN, 'Wan 2.2 I2V A14B · BF16', ('720p', '480p'), (1, 5),
          lastFrame=True, visualRefs=0, whole_seconds=False, gpu=BF16_GPU),
    video('runpod', RUNPOD_LTX, 'LTX‑2.5 Dev 22B · BF16', ('720p', '480p'), (1, 10),
          lastFrame=True, endOnlyMode='native', visualRefs=0, whole_seconds=False,
          modes=('frames-to-video', 'reference-to-video', 'text-to-video'), gpu=BF16_GPU,
          referenceFields=('image', None, 'audio'), audioReferenceWithoutFrames=True, referenceAudioSetsMinimum=True,
          fixedReferenceAudio=True, audioBounds=(0.1, 10)),
    {'id': 'local/animatic', 'provider': 'local', 'label': 'Локальный аниматик · FFmpeg', 'modes': ['frames-to-video', 'video-to-video'], 'resolutions': ['540p', '720p', '1080p'], 'minSeconds': .1, 'maxSeconds': 86400, 'maxImages': 1, 'rate': 0, 'unit': 'USD'},
    {'id': 'local/comfyui', 'provider': 'comfyui', 'label': 'Локальная модель · ComfyUI', 'modes': ['frames-to-video', 'text-to-video'], 'resolutions': ['540p', '720p', '1080p'], 'minSeconds': 1, 'maxSeconds': 60, 'maxImages': 2, 'lastFrame': True, 'rate': 0, 'unit': 'USD'},
]

# Sparse inputs have separate provider contracts. A paired-frame endpoint does not
# necessarily accept an ending image by itself.
for model in VIDEO_MODELS:
    if 'frames-to-video' not in model['modes']:
        continue
    ident = model['id']
    if model['provider'] == 'fal':
        model['textEndpoint'] = (ident.rsplit('/', 1)[0] if 'first-last-frame-to-video' in ident
                                 else ident.replace('image-to-video', 'text-to-video'))
    if (model['provider'] == 'fal' or ident in ('viduq3-turbo', 'viduq3-pro') or
            model['provider'] == 'runware' and ident != 'heygen:video@1.0'):
        model['modes'].append('text-to-video')
    if ident == 'minimax/h3-max/image-to-video':
        model['endOnlyMode'] = 'native'
    elif ident in ('viduq3-turbo', 'viduq4-preview'):
        model['endOnlyMode'] = 'reference'
    if ident == 'klingai:kling-video@4.0':
        model['motionReference'] = True

# Runware's reference inputs use distinct fields from the first/last frame API.
# Keep separate rows because the frame and reference payloads have different limits.
RUNWARE_REFERENCES = {
    'bytedance:seedance@2.5': (8, (2, 30), (2, 30), 'at', None),
    'bytedance:seedance@2.0': (8, (2, 15), (2, 15), 'at', None),
    'bytedance:seedance@2.0-fast': (8, (2, 15), (2, 15), 'at', None),
    'minimax:h3@max': (9, (2, 15), (2, 15), 'plain', None),
    'minimax:h3@0': (9, (2, 15), (2, 15), 'plain', 15),
    'alibaba:wan@3.0': (8, (1, 15), (1, 15), 'plain', 30),
    'alibaba:wan@3.0-prime': (8, (1, 15), (1, 15), 'plain', 30),
    'prunaai:p-video@2-pro': (8, (.1, 15), (2, 15), 'path', None),
    'heygen:video@1.0': (8, None, None, 'angle', None),
    'klingai:kling-video@4.0': (8, None, (3, 30), 'kling', None),
    'klingai:kling-video@3-pro': (1, None, (3, 30), '', None),
    'pixverse:1@8': (7, None, (1, 15), '', None),
}
VIDEO_ONLY_REFERENCES = {'klingai:kling-video@4.0', 'klingai:kling-video@3-pro', 'pixverse:1@8'}
for original in tuple(VIDEO_MODELS):
    if (limits := RUNWARE_REFERENCES.get(original['id'])) is None:
        continue
    count, audio, source, marker, combined = limits
    additions = dict(id=original['id'] + '-refs', nativeId=original['id'], label=original['label'] + ' · референсы',
                     modes=['reference-to-video'], maxImages=count, referenceMarker=marker,
                     referenceFields=('referenceImages', 'referenceVideos', None if original['id'] in VIDEO_ONLY_REFERENCES else 'referenceAudios'),
                     audioBounds=audio, videoBounds=source)
    if combined:
        additions['combinedSeconds'] = combined
    if original['id'] not in ('klingai:kling-video@3-pro', 'pixverse:1@8'):
        additions['sizing'] = 'dimensions'
    if original['id'] == 'prunaai:p-video@2-pro':
        additions['runwareSettings'] = {'mode': 'speed', 'promptUpsampling': 'off'}
    if original['id'] in ('minimax:h3@max', 'minimax:h3@0'):
        additions['referenceImageRoles'] = True
    if original['id'] == 'heygen:video@1.0':
        additions['maxSeconds'] = 15
    if original['id'] in ('klingai:kling-video@3-pro', 'pixverse:1@8'):
        additions.update(referenceSetsDuration=True, referenceVideoRequired=True, maxSeconds=source[1], integerSeconds=False)
    if original['id'] == 'klingai:kling-video@3-pro':
        additions['runwareProviderSettings'] = {'klingai': {'characterOrientation': 'video', 'keepOriginalSound': False}}
    variant = original | additions
    for field in ('rates', 'referenceRates', 'visualRefs', 'lastFrame', 'endOnlyMode', 'textEndpoint', 'motionReference'):
        variant.pop(field, None)
    VIDEO_MODELS.append(variant)

MODEL_AUDIO_FIELDS = {
    'audio': ('viduq3-turbo', 'viduq3-pro', 'viduq3-pro-fast', 'viduq4-preview', 'viduq4-preview-audio'),
    'settings.audio': (
        'bytedance:seedance@2.5', 'bytedance:seedance@2.0', 'bytedance:seedance@2.0-fast',
        'alibaba:wan@3.0', 'alibaba:wan@3.0-prime', 'bfl:flux@3-video', 'prunaai:p-video@2', 'pixverse:1@8',
    ),
    'providerSettings.google.generateAudio': ('google:3@2', 'google:3@3'),
    'providerSettings.klingai.sound': ('klingai:kling-video@3-pro', 'klingai:kling-video@3-4k'),
    'generate_audio': (
        'bytedance/seedance-2.0/fast/reference-to-video', 'bytedance/seedance-2.5/flash/reference-to-video',
        'fal-ai/kling-video/v3/pro/image-to-video', 'fal-ai/veo3.1/first-last-frame-to-video',
        'fal-ai/veo3.1/fast/first-last-frame-to-video',
    ),
}
MODEL_AUDIO_OFF_BY_DEFAULT = {'klingai:kling-video@3-pro', 'klingai:kling-video@3-4k', 'pixverse:1@8'}
MODEL_AUDIO_IN_OUTPUT = {
    'minimax:h3@max', 'minimax:h3@0', 'minimax:h3@max-turbo', 'minimax/h3-max/image-to-video',
    'minimax/h3-max/reference-to-video', 'klingai:kling-video@4.0', 'klingai:kling-video@3.0-turbo',
    'kling/v4/image-to-video', 'kling/v4/flash/image-to-video', 'lightricks:ltx@2.3', 'heygen:video@1.0',
    'prunaai:p-video@2-pro', 'xai:grok-imagine@video-1.5', 'alibaba:happyhorse@1.1', 'bfl:flux@video-edit-fast',
    'fal-ai/wan/v2.7/image-to-video', 'fal-ai/wan/v2.7/reference-to-video',
}
AUDIO_RATES = {
    'google:3@2': (UHD, (.20, .20, .40), (.40, .40, .60)),
    'google:3@3': (UHD, (.08, .10, .25), (.10, .12, .30)),
    'fal-ai/veo3.1/first-last-frame-to-video': (UHD, (.20, .20, .40), (.40, .40, .60)),
    'fal-ai/veo3.1/fast/first-last-frame-to-video': (UHD, (.10, .10, .30), (.15, .15, .35)),
    'klingai:kling-video@3-pro': (('1080p',), (.112,), (.168,)),
    'fal-ai/kling-video/v3/pro/image-to-video': (('1080p',), (.112,), (.168,)),
    'pixverse:1@8': (('360p', '540p', '720p', '1080p'), (.025, .035, .045, .09), (.035, .045, .06, .115)),
}


def model_audio_contract(model):
    template = model.get('templateId', model['id'])
    # Motion Control follows a source video and only supports preserving its existing track.
    if template == 'klingai:kling-video@3-pro-refs':
        return None
    family = template.removesuffix('-refs')
    for field, templates in MODEL_AUDIO_FIELDS.items():
        if family in templates:
            return dict(field=field, default=family not in MODEL_AUDIO_OFF_BY_DEFAULT)
    if family in MODEL_AUDIO_IN_OUTPUT:
        return dict(default=True, outputOnly=True)
    if template == 'fal-ai/wan/v2.7/image-to-video-audio':
        return dict(default=True, outputOnly=True, withoutReference=True)
    if template in (*RUNPOD_H3_TEMPLATES, RUNPOD_LTX):
        return dict(default=True, withoutReference=True)
    return None


def video_audio_choice(model, work_mode, input_mode, requested, has_recording):
    if not (audio := model.get('modelAudio')):
        return None
    if audio.get('withoutReference') and (has_recording or work_mode == 'photo-audio'):
        return None
    if not work_mode and input_mode == 'frames' and model['provider'] == 'vidu':
        return not has_recording and requested is True
    return requested if isinstance(requested, bool) else audio['default']


def photo_reference_input(model):
    # These reference endpoints already accept images with optional audio in photo-audio-prompt.
    return bool(model.get('visualRefs') and model.get('referenceFields') and
                'photo-audio-prompt' in model.get('workModes', ()) and not model.get('referenceVideoRequired'))


for model in VIDEO_MODELS:
    modes = model['modes']
    if audio := model_audio_contract(model):
        model['modelAudio'] = audio
    fields = model.get('referenceFields')
    if fields and model['maxImages'] > 1 and model.get('visualRefs') != 0:
        model.setdefault('visualRefs', model['maxImages'])
        if model['id'] not in RUNPOD_H3_TEMPLATES and not model.get('referenceOpeningField'):
            model['combinedImageLimit'] = model['maxImages']
    work_modes = model['workModes'] = []
    if 'frames-to-video' in modes:
        work_modes.append('photo-prompt')
    if 'audio-to-video' in modes:
        if model.get('noPrompt') or model['id'] in (
                'fal-ai/kling-video/v1/pro/ai-avatar', 'fal-ai/kling-video/v1/standard/ai-avatar',
                'fal-ai/bytedance/omnihuman/v1.5', 'fal-ai/ltx-2.3/audio-to-video',
                'prunaai:p-video@2-pro-avatar'):
            work_modes.append('photo-audio')
        if not model.get('noPrompt'):
            work_modes.append('photo-audio-prompt')
    if fields and fields[2]:
        work_modes.append('photo-audio-prompt')
        if model.get('fixedReferenceAudio'):
            work_modes.append('photo-audio')
    if fields and fields[1]:
        work_modes.append('photo-video-prompt')
        if fields[2]:
            work_modes.append('photo-audio-video-prompt')
    elif 'video-to-video' in modes and model.get('maxImages') and model['id'] != 'local/animatic':
        work_modes.append('photo-video-prompt')
    if photo_reference_input(model) and 'photo-prompt' not in work_modes:
        work_modes.append('photo-prompt')

BY_ID = {m['id']: m for m in VIDEO_MODELS}


def video_model_choices(models):
    """Publish one author-facing H3 per connection while keeping historical profile IDs usable."""
    primary = next((m for m in models if m['id'] == RUNPOD_H3), None)
    legacy = next((m for m in models if m['id'] == RUNPOD_H3_REFERENCES), None)
    if not legacy:
        return models
    if primary and primary.get('providerId') == legacy.get('providerId') and primary['configured'] == legacy['configured']:
        return [m | {'aliases': [legacy['id']]} if m is primary else m for m in models if m is not legacy]
    return [m | {'label': 'MiniMax H3'} if m is legacy and m['label'] == BY_ID[RUNPOD_H3_REFERENCES]['label']
            else m for m in models]


def video_resolution(model, preferred):
    return preferred if preferred in model['resolutions'] else model['resolutions'][0]


def video_model_for_resolution(model, resolution):
    limit = model.get('maxSecondsByResolution', {}).get(resolution)
    if limit is None:
        return model
    constrained = dict(model, maxSeconds=min(model.get('maxSeconds', limit), limit))
    if model.get('durations'):
        constrained['durations'] = [value for value in model['durations'] if value <= limit]
    return constrained


def work_input(work_mode, model):
    if work_mode == 'photo-prompt' and 'reference-to-video' in model['modes'] and 'frames-to-video' not in model['modes']:
        return 'reference'
    if work_mode == 'photo-audio' and model.get('fixedReferenceAudio'):
        return 'reference'
    if model.get('referenceFields') and work_mode in ('photo-audio-prompt', 'photo-video-prompt', 'photo-audio-video-prompt'):
        return 'reference'
    if work_mode == 'photo-video-prompt':
        return 'video'
    return WORK_MODES.get(work_mode)


def accepts_text_without_frames(model, input_mode):
    return 'text-to-video' in model['modes'] and (
        input_mode == 'frames' or input_mode == 'reference' and model.get('audioReferenceWithoutFrames', False))


def project_video_model(identifier, mode, work_mode=None, catalog=None):
    if not isinstance(identifier, str):
        return None
    model = BY_ID.get(identifier) if catalog is None else next((entry for entry in catalog if
        entry['id'] == identifier or identifier in entry.get('aliases', ())), None)
    return model if supports_project_mode(model, mode, work_mode) else None


def supports_project_mode(model, mode, work_mode):
    if not model or model['provider'] in ('local', 'comfyui'):
        return False
    if work_mode:
        return work_mode in model['workModes']
    return ('reference-to-video' not in model['modes'] or model.get('templateId', model['id']) == RUNPOD_H3) and not model.get('noPrompt') and (
        mode == 'edit' or 'frames-to-video' in model['modes'])


def choose_project_video_model(catalog, mode, work_mode, preferred):
    models = [item for item in catalog if supports_project_mode(item, mode, work_mode)]
    configured = [item for item in models if item['configured']]
    candidates = configured or models
    if work_mode == DEFAULT_WORK_MODE:
        # The default film can have spoken scenes and scenes with effects alone.
        candidates = [item for item in candidates if work_input(work_mode, item) == 'reference'] or candidates
    selected = next((item for item in candidates if item['configured'] and
                     (item['id'] == preferred or preferred in item.get('aliases', ()))), None)
    return selected or next((item for item in candidates if item['provider'] == 'runpod'), next(iter(candidates), None))


def selection_limit(model, bound=0):
    count = model['maxImages']
    if model['provider'] == 'runware' and 'frames-to-video' in model['modes']:
        count += max(0, model.get('visualRefs', 0) - bound)
    if model.get('referenceFrames'):
        count -= bound
    if model.get('combinedImageLimit'):
        count = min(count, model['combinedImageLimit'] - bound)
    return max(0, min(8, count))


def required_frames(model, mode):
    if mode == 'text-to-video':
        return 0
    if mode == 'reference-to-video':
        return 1
    if mode == 'video-to-video':
        return int(bool(model.get('referenceOnly') or model.get('sourceImages') == 'referenceImages'))
    return 1
