"""FLUX.3 Image Klein workflow for the studio's Runpod image endpoint."""

import base64
import binascii
from io import BytesIO
from secrets import randbits

from PIL import Image

from .store import uid


FLUX3 = 'runpod/flux-3-image-klein'
FLUX3_MAX_REFERENCES = 10


def workflow(request, names, seed):
    quality = request.get('quality', 'medium')
    aspect = request.get('aspectRatio')
    sizes = ({'low': (1024, 576), 'medium': (1280, 720), 'high': (1536, 864)} if aspect else
             {'low': (960, 640), 'medium': (1296, 864), 'high': (1536, 1024)})
    width, height = sizes.get(quality, sizes['medium'])
    if aspect == '9:16':
        width, height = height, width

    def node(class_type, **inputs):
        return dict(class_type=class_type, inputs=inputs)

    graph = {
        '1': node('UNETLoader', unet_name='flux3-image-klein-int8-convrot.safetensors', weight_dtype='default'),
        '2': node('CLIPLoader', clip_name='qwen3vl_4b_int8_convrot.safetensors', type='flux3', device='default'),
        '3': node('VAELoader', vae_name='flux2-vae.safetensors'),
        '4': node('CLIPTextEncode', clip=['2', 0], text=request['prompt']),
        '5': node('ConditioningZeroOut', conditioning=['4', 0]),
        '6': node('EmptyFlux2LatentImage', width=width, height=height, batch_size=1),
        '7': node('KSampler', model=['1', 0], positive=['4', 0], negative=['5', 0], latent_image=['6', 0],
                  seed=seed, steps=16, cfg=1.0, sampler_name='euler', scheduler='simple', denoise=1.0),
        '8': node('VAEDecode', samples=['7', 0], vae=['3', 0]),
        '9': node('SaveImage', images=['8', 0], filename_prefix='kontrplan-flux3'),
    }
    if names:
        references = dict(positive=['4', 0], negative=['5', 0], vae=['3', 0], resolution='keep resolution')
        for index, name in enumerate(names):
            loader = str(21 + index)
            graph[loader] = node('LoadImage', image=name)
            references[f'images.image{index}'] = [loader, 0]
        graph['11'] = node('ReferenceMultiLatent', **references)
        graph['7']['inputs'].update(positive=['11', 0], negative=['11', 1])
    return graph


def prepare(providers, row, context, request):
    context.patch(dict(phase='preparing'))
    request = providers.image_request(row, context, request, max_images=FLUX3_MAX_REFERENCES)
    images = request.get('images', [])
    if len(images) > FLUX3_MAX_REFERENCES:
        raise ValueError(f'FLUX.3 принимает до {FLUX3_MAX_REFERENCES} изображений вместе с начальным кадром.')
    files = []
    for image in images:
        context.check()
        picture = providers.frame_picture(row['owner'], request, image)
        files.append(dict(name=f'flux3-reference-{uid()}.jpg', image=base64.b64encode(picture).decode('ascii')))
    graph = workflow(request, [file['name'] for file in files], randbits(32))
    return dict(input=dict(workflow=graph, images=files), policy=dict(executionTimeout=180_000, ttl=3_600_000))


def result_bytes(output):
    images = output.get('images')
    if not isinstance(images, list) or len(images) != 1 or not isinstance(images[0], dict):
        raise ValueError('Воркер FLUX.3 должен вернуть один кадр.')
    encoded = images[0].get('image')
    if not isinstance(encoded, str) or len(encoded) > 9_200_000:
        raise ValueError('В ответе FLUX.3 нет изображения допустимого размера.')
    try:
        data = base64.b64decode(encoded, validate=True)
        with Image.open(BytesIO(data)) as image:
            if image.format != 'PNG':
                raise ValueError('Воркер FLUX.3 вернул изображение в неверном формате.')
            image.verify()
    except (binascii.Error, OSError, SyntaxError) as error:
        raise ValueError('Воркер FLUX.3 вернул повреждённое изображение.') from error
    return data
