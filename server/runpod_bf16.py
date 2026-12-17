"""Native ComfyUI graphs for the BF16 Runpod worker."""

import math
import re

from .media import film_size
from .video_models import RUNPOD_LTX, RUNPOD_WAN, WAN_3_FRAME_SIZES


LTX_FPS = 24
NEGATIVE = 'unstable frame, inconsistent face, flicker, warped hands, oversharpening, subtitles, watermark'


def frame_count(duration_ms, fps, stride):
    return stride * math.ceil((duration_ms * fps / 1000 - 1) / stride) + 1


def ltx_audio_ms(duration_ms):
    return round(frame_count(duration_ms, LTX_FPS, 8) * 1000 / LTX_FPS)


def workflow(template, request, images, audio, seed):
    size = film_size(request['resolution'], request.get('aspectRatio'))
    graph = {}

    def node(class_type, **inputs):
        identifier = str(len(graph) + 1)
        graph[identifier] = dict(class_type=class_type, inputs=inputs)
        return [identifier, 0]

    if len(images) > 2 or request.get('endOnly') and len(images) != 1:
        raise ValueError('Выберите начальный и конечный кадры или один ключевой кадр.')
    opening = node('LoadImage', image=images[0]) if images and not request.get('endOnly') else None
    closing = node('LoadImage', image=images[-1]) if len(images) == 2 or request.get('endOnly') else None
    if template == RUNPOD_WAN:
        if not opening:
            raise ValueError('Добавьте начальный кадр для Wan 2.2 I2V.')
        if audio:
            raise ValueError('Wan 2.2 I2V принимает кадры и текст. Запись речи воспроизводится с таймлайна.')
        frames = frame_count(request['durationMs'], 16, 4)
        pixels = wan(node, request, opening, closing, frames, seed)
        # Wan is silent. Fit all 4n+1 samples, including the closing pose, to the shot.
        fps = frames * 1000 / request['durationMs']
        sound = None
    elif template == RUNPOD_LTX:
        pixels, sound = ltx(node, request, size, opening, closing, audio, seed)
        fps = LTX_FPS
    else:
        raise ValueError('Неизвестный профиль видеомодели Runpod.')
    scaled = node('ImageScale', image=pixels, upscale_method='lanczos', width=size[0], height=size[1], crop='center')
    inputs = dict(images=scaled, fps=fps, bit_depth=8)
    if sound:
        inputs['audio'] = sound
    video = node('CreateVideo', **inputs)
    node('SaveVideo', video=video, filename_prefix='video/kontrplan', format='mp4', codec='h264')
    return graph, list(size)


def wan(node, request, opening, closing, frames, seed):
    encoder = node('CLIPLoader', clip_name='umt5_xxl_bf16.safetensors', type='wan', device='default')
    vae = node('VAELoader', vae_name='Wan2_1_VAE_bf16.safetensors')
    positive = node('CLIPTextEncode', text=request['prompt'], clip=encoder)
    flaws = 'flicker, inconsistent faces, warped hands, watermark'
    if not re.search(r'(?i)\b(?:subtitles?|captions?|title cards?|титр\w*|субтитр\w*)\b', request['prompt']):
        flaws += ', superimposed text, subtitles, intertitles, title cards'
    negative = node('CLIPTextEncode', text=flaws, clip=encoder)
    width, height = WAN_3_FRAME_SIZES[request['resolution']]
    if request.get('aspectRatio') == '9:16':
        width, height = height, width
    conditioning = dict(positive=positive, negative=negative, vae=vae, width=width, height=height,
                        length=frames, batch_size=1, start_image=opening)
    conditioned = (node('WanFirstLastFrameToVideo', **conditioning, end_image=closing) if closing
                   else node('WanImageToVideo', **conditioning))
    # The I2V experts switch at sigma 0.9. With 40 evenly spaced pre-shift steps
    # this includes indices 0..10 at shift 3 (480p), or 0..14 at shift 5 (720p).
    shift, split = (3.0, 11) if request['resolution'] == '480p' else (5.0, 15)
    params = dict(positive=conditioned, negative=[conditioned[0], 1], noise_seed=seed,
                  steps=40, cfg=3.5, sampler_name='euler', scheduler='simple')
    high = node('UNETLoader', unet_name='Wan2_2-I2V-A14B-HIGH_bf16.safetensors', weight_dtype='default')
    high = node('ModelSamplingSD3', model=high, shift=shift)
    noisy = node('KSamplerAdvanced', model=high, latent_image=[conditioned[0], 2], add_noise='enable',
                 start_at_step=0, end_at_step=split, return_with_leftover_noise='enable', **params)
    low = node('UNETLoader', unet_name='Wan2_2-I2V-A14B-LOW_bf16.safetensors', weight_dtype='default')
    low = node('ModelSamplingSD3', model=low, shift=shift)
    samples = node('KSamplerAdvanced', model=low, latent_image=noisy, add_noise='disable',
                   start_at_step=split, end_at_step=40, return_with_leftover_noise='disable', **params)
    return node('VAEDecodeTiled', samples=samples, vae=vae, tile_size=512, overlap=64, temporal_size=64, temporal_overlap=8)


def ltx(node, request, size, opening, closing, audio, seed):
    model = node('UNETLoader', unet_name='ltx-2.5-22b-dev-transformer-bf16.safetensors', weight_dtype='default')
    clip = node('CLIPLoader', clip_name='gemma4-12b-with-proj-ltx-2.5-bf16.safetensors', type='ltxv', device='default')
    vae = node('VAELoader', vae_name='ltx-2.5-video-vae-bf16.safetensors')
    audio_vae = node('VAELoader', vae_name='ltx-2.5-audio-vae-bf16.safetensors')
    positive = node('CLIPTextEncode', text=request['prompt'], clip=clip)
    negative = node('CLIPTextEncode', text=NEGATIVE, clip=clip)
    text = node('LTXVConditioning', positive=positive, negative=negative, frame_rate=LTX_FPS)
    # A closing guide uses the single-stage full-resolution path. Two-stage I2V
    # starts at half resolution. Round the long side from the aligned short side.
    divisor = 1 if closing else 2
    short = round(min(size) / divisor / 32) * 32
    long = round(short * 16 / 9 / 32) * 32
    width, height = (short, long) if size[0] < size[1] else (long, short)
    frames = frame_count(request['durationMs'], LTX_FPS, 8)
    output_frames = max(1, round(request['durationMs'] * LTX_FPS / 1000))
    initial = node('LTXVPreprocess', image=opening, img_compression=18) if opening else None
    picture = node('EmptyLTXVLatentVideo', width=width, height=height, length=frames, batch_size=1)
    sigmas = node('LTXVScheduler', steps=30, max_shift=2.05, base_shift=0.95, stretch=True, terminal=0.1, latent=picture)
    positive, negative = text, [text[0], 1]
    if closing:
        final = node('LTXVPreprocess', image=closing, img_compression=18)
        for image, index in ((initial, 0), (final, output_frames - 1)):
            if image:
                guide = node('LTXVAddGuide', positive=positive, negative=negative, vae=vae, latent=picture,
                             image=image, frame_idx=index, strength=0.7)
                positive, negative, picture = guide, [guide[0], 1], [guide[0], 2]
    elif initial:
        picture = node('LTXVImgToVideoInplace', vae=vae, image=initial, latent=picture, strength=0.7, bypass=False)
    if audio:
        recording = node('LoadAudio', audio=audio)
        encoded = node('LTXVAudioVAEEncode', audio=recording, audio_vae=audio_vae)
        silence_mask = node('SolidMask', value=0.0, width=256, height=256)
        audio_latent = node('SetLatentNoiseMask', samples=encoded, mask=silence_mask)
    else:
        audio_latent = node('LTXVEmptyLatentAudio', audio_vae=audio_vae, frames_number=frames, frame_rate=LTX_FPS, batch_size=1)
    combined = node('LTXVConcatAVLatent', video_latent=picture, audio_latent=audio_latent)
    guider = node('LTXVDualCFGGuider', model=model, positive=positive, negative=negative,
                  video_cfg=3.0, audio_cfg=1.0 if audio else 7.0)
    noise = node('RandomNoise', noise_seed=seed)
    sampler = node('KSamplerSelect', sampler_name='euler')
    sampled = node('SamplerCustomAdvanced', noise=noise, guider=guider, sampler=sampler, sigmas=sigmas, latent_image=combined)
    separated = node('LTXVSeparateAVLatent', av_latent=sampled)

    if closing:
        crop = node('LTXVCropGuides', positive=positive, negative=negative, latent=separated)
        picture = [crop[0], 2]
    else:
        upscaler = node('LatentUpscaleModelLoader', model_name='ltx-2.5-latent-spatial-upscaler-x2-bf16-1.0.safetensors')
        picture = node('LTXVLatentUpsampler', samples=separated, upscale_model=upscaler, vae=vae)
        if initial:
            picture = node('LTXVImgToVideoInplace', vae=vae, image=opening, latent=picture, strength=1.0, bypass=False)
        combined = node('LTXVConcatAVLatent', video_latent=picture, audio_latent=audio_latent if audio else [separated[0], 1])
        refiner = node('LoraLoaderModelOnly', model=model, lora_name='ltx-2.5-22b-distilled-lora-450-bf16.safetensors', strength_model=1.0)
        guider = node('CFGGuider', model=refiner, positive=positive, negative=negative, cfg=1.0)
        sigmas = node('ManualSigmas', sigmas='0.909375, 0.725, 0.421875, 0.0')
        sampler = node('KSamplerSelect', sampler_name='euler_ancestral')
        sampled = node('SamplerCustomAdvanced', noise=noise, guider=guider, sampler=sampler, sigmas=sigmas, latent_image=combined)
        separated = node('LTXVSeparateAVLatent', av_latent=sampled)
        picture = separated
    decoded = node('VAEDecodeTiled', samples=picture, vae=vae, tile_size=512, overlap=64, temporal_size=64, temporal_overlap=8)
    if output_frames < frames:
        decoded = node('ImageFromBatch', image=decoded, batch_index=0, length=output_frames)
    # The supplied speech remains on the studio's Speech track. Only generated sound belongs to the take.
    sound = None
    if not audio and request.get('audio') is not False:
        sound = node('LTXVAudioVAEDecode', samples=[separated[0], 1], audio_vae=audio_vae)
        sound = node('TrimAudioDuration', audio=sound, start_index=0.0, duration=output_frames / LTX_FPS)
    return decoded, sound
