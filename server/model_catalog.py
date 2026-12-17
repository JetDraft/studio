"""Persisted provider connections, model profiles and assignments.

Code templates describe supported APIs. Profiles are independent of those
templates and have stable IDs used by projects and jobs.
"""
import re
from copy import deepcopy
from functools import lru_cache
from hashlib import sha256
from itertools import chain

from .video_models import RUNPOD_BF16, RUNPOD_H3, RUNPOD_H3_TEMPLATES, RUNPOD_LTX, photo_reference_input
from .voice_catalog import (ESPEECH_REFERENCE_ROLE, REFERENCE_SPEECH_MODEL, RUNWARE_REFERENCE_MODEL, RUNPOD_CHATTERBOX_MODEL,
                            RUNPOD_ESPEECH_MODEL, RUNPOD_ESPEECH_PROVIDER, RUNPOD_MINIMAX_MODEL, RUNPOD_QWEN_MODEL,
                            RUNPOD_SPEECH_MODELS, RUNWARE_SPEECH_MODEL, SPEECH_MODEL, SPEECH_MODELS, VOICE_DESIGN_MODELS)


VERSION = 1
LEGACY_KEYS = ('openai', 'openrouter', 'fal', 'runware', 'vidu')
RUNPOD_ENDPOINT = re.compile(r'https://api\.runpod\.ai/v2/[a-zA-Z0-9_-]{1,100}')
RUNPOD_BF16_PROVIDER = 'runpod-bf16'
RUNPOD_FLUX3_PROVIDER = 'runpod-flux3'
MIRELO_MODEL = 'mirelo:1@1'
ACE_PROVIDER = 'runpod-ace-step'
ACE_STEP = 'runpod/ace-step-1.5-xl-turbo'
RUNPOD_SPEECH_ENDPOINTS = {provider: 'https://api.runpod.ai/v2/' + model.removeprefix('runpod/')
                           for model, provider in RUNPOD_SPEECH_MODELS.items() if model != RUNPOD_QWEN_MODEL}
RUNPOD_PRESETS = {RUNPOD_BF16_PROVIDER: 'Runpod · RTX PRO 6000', RUNPOD_FLUX3_PROVIDER: 'Runpod · FLUX.3', ACE_PROVIDER: 'Runpod · ACE-Step',
                  RUNPOD_ESPEECH_PROVIDER: 'Runpod · E-Speech',
                  **{provider: 'Runpod · ' + SPEECH_MODELS[model][0] for model, provider in RUNPOD_SPEECH_MODELS.items()}}
BALANCE_ADAPTERS = ('openai', 'vidu', 'runware', 'runpod', 'fal')
RUNPOD_SHARED_BALANCE = {'runpod', RUNPOD_SPEECH_MODELS[RUNPOD_CHATTERBOX_MODEL]}
DEFAULT_FIELDS = ('imageModel', 'imageQuality', 'videoModel', 'textModel')
EFFORTS = ('auto', 'none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max')
DEFAULT_GPT = 'gpt-6.3-astra'
GPT_PREFIXES = {'openai': '', 'openrouter': 'openai/'}
GPT_MODELS = {
    DEFAULT_GPT: ('GPT-6.3 Astra', ('auto', *EFFORTS[3:])),
    'gpt-6.2-sol': ('GPT-6.2 Sol', ('auto', *EFFORTS[3:])),
    'gpt-6.2-astra': ('GPT-6.2 Astra', ('auto', *EFFORTS[3:])),
    'gpt-6-luna': ('GPT-6 Luna', ('auto', 'none', *EFFORTS[3:])),
}
ADAPTERS = {
    'openai': dict(label='OpenAI · Responses и Images', url='https://api.openai.com/v1', kinds=['text', 'image']),
    'openrouter': dict(label='OpenRouter · Responses', url='https://openrouter.ai/api/v1', kinds=['text']),
    'anthropic': dict(label='Anthropic · Messages', url='https://api.anthropic.com/v1', kinds=['text']),
    'openai-chat': dict(label='Сервер · OpenAI Chat Completions', url='', kinds=['text'], optionalKey=True),
    'fal': dict(label='fal.ai', url='https://queue.fal.run', kinds=['video', 'audio', 'text'], fixedUrl=True),
    'runware': dict(label='Runware', url='https://api.runware.ai/v1', kinds=['video', 'audio'], fixedUrl=True),
    'runpod': dict(label='Runpod Serverless', url='', kinds=['video', 'image', 'audio']),
    'vidu': dict(label='Vidu', url='https://api.vidu.com', kinds=['video'], fixedUrl=True),
    'comfyui': dict(label='ComfyUI', url='', kinds=['video'], optionalKey=True),
    'local': dict(label='Локальный runtime', url='', kinds=['video', 'analysis'], managed=True),
}
PROVIDER_NAMES = dict(openai='OpenAI', openrouter='OpenRouter', anthropic='Anthropic', fal='fal.ai',
                      runware='Runware', runpod='Runpod', vidu='Vidu', comfyui='ComfyUI', local='Локальная обработка')
ASSIGNMENTS = {
    'assistant': dict(label='Основной помощник', kind='text', tools=True),
    'voice-director': dict(label='Разбор диалога и подбор голосов', kind='text'),
    'sound-director': dict(label='Звуковая партитура', kind='text'),
    'speaker-coverage': dict(label='Говорящие в видеодубле', kind='text', vision=True),
    'picture-timing': dict(label='Интервалы речи по кадрам', kind='text', vision=True),
    'picture-faces': dict(label='Проверка лица говорящего', kind='text', vision=True),
    'frame-composition': dict(label='Фигуры и предметы исходного кадра', kind='text', vision=True),
    'look-image': dict(label='Кадры и референсы', kind='image'),
    'video-default': dict(label='Видеомодель новых проектов', kind='video', projectDefault=True),
    'speech': dict(label='Синтез речи', kind='audio', role='dialogue'),
    'effects': dict(label='Атмосфера и эффекты', kind='audio', role='effects'),
    'film-music': dict(label='Музыка фильма', kind='audio', role='film-music'),
    'music': dict(label='Музыка по сюжету', kind='audio', role='music'),
    'voice-reference': dict(label='Речь по образцу', kind='audio', role='reference'),
    ESPEECH_REFERENCE_ROLE: dict(label='Русская речь по образцу', kind='audio', role=ESPEECH_REFERENCE_ROLE),
    'voice-design': dict(label='Создание пробы голоса', kind='audio', role='voice-design'),
    'lip-sync': dict(label='Синхронизация губ', kind='video', role='lip-sync'),
    'splitter': dict(label='Поиск склеек', kind='analysis', host=True),
    'local-vision': dict(label='Описание планов', kind='analysis', host=True),
    'transcription': dict(label='Локальное распознавание речи', kind='analysis', host=True),
    'sync-review': dict(label='Локальная проверка артикуляции', kind='analysis', host=True),
}
HOST_FIELDS = ('analysisPython', 'splitterRoot', 'analysisDevice', 'visionRuntime', 'speechPython', 'speechModel',
               'japaneseSpeechModel', 'speechDevice', 'speechCompute', 'syncCheckModel', 'syncCheckPython', 'comfyUrl', 'comfyWorkflow')
TEXT_ADAPTERS = ('openai', 'openrouter', 'anthropic', 'openai-chat', 'fal')
SERVICE_IDS = dict(splitter='local/transnetv2', **{'local-vision': 'local/qwen3-vl', 'transcription': 'local/faster-whisper',
                                                  'sync-review': 'local/sync-review'})
HOST_MODEL_KEYS = {'splitter': 'splitterRoot', 'local-vision': 'visionRuntime',
                   'transcription': 'speechModel', 'sync-review': 'syncCheckModel'}
DEFAULT_DIRECTORS = dict.fromkeys(('voice-director', 'sound-director'), 'fal/text-director') | dict.fromkeys(
    ('speaker-coverage', 'picture-timing', 'picture-faces'), 'fal/vision-director')
IMAGE_QUALITY = ('auto', 'low', 'medium', 'high')


def text_id(provider, native):
    return 'text-' + sha256((provider + '\0' + native).encode()).hexdigest()[:24]


def text_profile(provider, native, label=None, **params):
    canonical = native.removeprefix('openai/')
    known = GPT_MODELS.get(canonical)
    options = dict(tools=True, vision=True, maxTokens=32000 if known else 16000,
                   efforts=list(known[1] if known else EFFORTS))
    options.update(params)
    return model_profile(text_id(provider, native), 'text', provider, native, label or (known[0] if known else native),
                         'assistant', options)


def model_profile(id_, kind, provider, native, label, template, params):
    return dict(id=id_, kind=kind, providerId=provider, nativeId=native, label=label, templateId=template,
                params=deepcopy(params), enabled=True)


@lru_cache(maxsize=1)
def builtin_models():
    # Imported lazily. The catalogue also serves compatibility callers of providers.py.
    from .providers import builtin_registry
    from .runpod_image import FLUX3
    from .voice_catalog import REFERENCE_SPEECH_MODEL, VOICE_DESIGN_MODELS

    records = {}
    for kind, items in builtin_registry({}).items():
        for item in items:
            identifier, provider = item['id'], item['provider']
            params = {key: value for key, value in item.items()
                      if key not in ('id', 'provider', 'nativeId', 'label', 'configured', 'selectionLimit')}
            template = 'openai-image' if kind == 'image' and provider == 'openai' else identifier
            connection = (RUNPOD_BF16_PROVIDER if identifier in RUNPOD_BF16 else
                          RUNPOD_FLUX3_PROVIDER if identifier == FLUX3 else ACE_PROVIDER if identifier == ACE_STEP else
                          RUNPOD_SPEECH_MODELS.get(identifier, provider))
            records[identifier] = model_profile(identifier, kind, connection, item.get('nativeId', identifier), item['label'], template, params)
    for provider, prefix in GPT_PREFIXES.items():
        for name in GPT_MODELS:
            model = text_profile(provider, prefix + name)
            records[model['id']] = model
    for vision, identifier in ((False, 'fal/text-director'), (True, 'fal/vision-director')):
        records[identifier] = model_profile(identifier, 'text', 'fal', 'openai/gpt-4.1-mini',
            'GPT-4.1 mini · ' + ('изображения' if vision else 'текст'), identifier,
            dict(tools=False, vision=vision, maxTokens=12000, efforts=['auto'], route='openrouter/router/vision' if vision else 'openrouter/router'))
    records[REFERENCE_SPEECH_MODEL] = model_profile(REFERENCE_SPEECH_MODEL, 'audio', 'fal', REFERENCE_SPEECH_MODEL,
                                                    'Chatterbox Multilingual', REFERENCE_SPEECH_MODEL, dict(role='reference', internal=True))
    records[RUNWARE_REFERENCE_MODEL] = model_profile(RUNWARE_REFERENCE_MODEL, 'audio', 'runware', RUNWARE_REFERENCE_MODEL,
        'Qwen3 TTS · по образцу', RUNWARE_REFERENCE_MODEL, dict(role='reference', internal=True, per1000=.015))
    records[RUNPOD_ESPEECH_MODEL] = model_profile(RUNPOD_ESPEECH_MODEL, 'audio', RUNPOD_ESPEECH_PROVIDER, RUNPOD_ESPEECH_MODEL,
        'E-Speech TTS 1 RL-V2', RUNPOD_ESPEECH_MODEL, dict(role=ESPEECH_REFERENCE_ROLE, internal=True, languages=['ru']))
    for provider, (native, rate) in VOICE_DESIGN_MODELS.items():
        records[native] = model_profile(native, 'audio', provider, native, 'Qwen3 TTS Voice Design', native,
                                       dict(role='voice-design', internal=True, per1000=rate))
    records['fal-ai/sync-lipsync/v3'] = model_profile('fal-ai/sync-lipsync/v3', 'video', 'fal', 'fal-ai/sync-lipsync/v3',
        'Sync-3', 'fal-ai/sync-lipsync/v3', dict(role='lip-sync', internal=True))
    for assignment, identifier in SERVICE_IDS.items():
        records[identifier] = model_profile(identifier, 'analysis', 'local', identifier.removeprefix('local/'),
                                             ASSIGNMENTS[assignment]['label'], identifier, dict(hostRole=assignment))
    return records


def default_assistant(provider='openai'):
    return text_id(provider, GPT_PREFIXES[provider] + DEFAULT_GPT)


def runpod_preset(provider):
    return dict(id=provider, adapter='runpod', label=RUNPOD_PRESETS[provider],
                baseUrl=RUNPOD_SPEECH_ENDPOINTS.get(provider, ''), enabled=True)


def fresh(runtime):
    providers = {key: dict(id=key, adapter=key, label=label, baseUrl=ADAPTERS[key]['url'], enabled=True)
                 for key, label in PROVIDER_NAMES.items()}
    providers.update({provider: runpod_preset(provider) for provider in RUNPOD_PRESETS})
    if runtime.get('comfyUrl'):
        providers['comfyui']['baseUrl'] = runtime['comfyUrl'].rstrip('/')
    return dict(version=VERSION, revision=0, providers=providers, models=deepcopy(builtin_models()),
                assignments={'assistant': default_assistant(), **DEFAULT_DIRECTORS, **SERVICE_IDS},
                defaults={}, prompts={}, host={field: runtime[field] for field in HOST_FIELDS if field in runtime},
                legacy={})


def apply_legacy(document, settings):
    """Translate writes from the original settings API and legacy imports."""
    for provider in LEGACY_KEYS:
        if provider + 'Key' in settings:
            record = document['providers'].setdefault(provider, dict(id=provider, adapter=provider,
                label=PROVIDER_NAMES[provider], baseUrl=ADAPTERS[provider]['url'], enabled=True))
            record['key'] = settings[provider + 'Key']
    if settings.get('openaiBase') and 'openai' in document['providers']:
        document['providers']['openai']['imageBaseUrl'] = settings['openaiBase'].rstrip('/')
    for name in ('videoModel', 'imageQuality', 'textModel', 'assistantEffort'):
        if name in settings:
            document['defaults'][name] = settings[name]
    requested = settings.get('imageModel')
    for identifier in [*settings.get('customImageModels', []), requested]:
        if identifier and identifier not in document['models']:
            document['models'][identifier] = model_profile(identifier, 'image', 'openai', identifier, identifier, 'openai-image', {})
    if 'imageModel' in settings:
        save_assignment(document, 'look-image', requested)
    if 'videoModel' in settings and document['models'].get(settings['videoModel'], {}).get('kind') == 'video':
        save_assignment(document, 'video-default', settings['videoModel'])
    if 'assistantModel' in settings or 'assistantProvider' in settings:
        provider = settings.get('assistantProvider') or 'openai'
        native = settings.get('assistantModel')
        if provider in ('openai', 'openrouter'):
            if native:
                profile = text_profile(provider, native)
                document['models'].setdefault(profile['id'], profile)
                save_assignment(document, 'assistant', profile['id'])
            else:
                save_assignment(document, 'assistant', default_assistant(provider))
            if 'assistantEffort' not in settings:
                document['defaults'].pop('assistantEffort', None)
    if 'promptOverrides' in settings:
        document['prompts'] = settings['promptOverrides']
    known = {*[provider + 'Key' for provider in LEGACY_KEYS], *DEFAULT_FIELDS, 'assistantEffort', 'assistantProvider',
             'assistantModel', 'promptOverrides', 'customImageModels', 'openaiBase', '_studio'}
    document['legacy'].update({key: value for key, value in settings.items() if key not in known})
    return document


def migrate(raw, runtime):
    if 'providers' in raw and 'models' in raw:
        if raw.get('version') != VERSION:
            raise ValueError('Версия каталога настроек требует обновления студии.')
        host = {field: runtime[field] for field in HOST_FIELDS if field in runtime}
        document = raw if raw.get('host') == host else raw | {'host': host}
        # Prepend new profiles so automatic roles scanning in reverse keep their
        # existing fallback. Keep saved choices, edits and deletion markers intact.
        additions = {}
        for provider in GPT_PREFIXES:
            connection = document['providers'].get(provider)
            identifier = default_assistant(provider)
            if (connection and connection.get('adapter') == provider and not connection.get('deleted')
                    and identifier not in document['models']):
                additions[identifier] = deepcopy(builtin_models()[identifier])
        if additions:
            document = document | {'models': additions | document['models']}
        if 'runpod' not in raw['providers'] and not any(
                model['providerId'] == 'runpod' for model in raw['models'].values()):
            providers = dict(raw['providers'], runpod=dict(id='runpod', adapter='runpod', label='Runpod',
                                                          baseUrl='', enabled=True))
            models = dict(raw['models'])
            for identifier, model in builtin_models().items():
                if model['providerId'] == 'runpod':
                    models.setdefault(identifier, deepcopy(model))
            document = document | {'providers': providers, 'models': models}
        for provider in RUNPOD_PRESETS:
            if provider in document['providers'] or any(
                    model['providerId'] == provider for model in document['models'].values()):
                continue
            providers = document['providers'] | {provider: runpod_preset(provider)}
            models = dict(document['models'])
            for identifier, model in builtin_models().items():
                if model['providerId'] == provider:
                    models.setdefault(identifier, deepcopy(model))
            document = document | {'providers': providers, 'models': models}
        for identifier in (MIRELO_MODEL, RUNWARE_REFERENCE_MODEL):
            if 'runware' in document['providers'] and identifier not in document['models']:
                document = document | {'models': document['models'] | {identifier: deepcopy(builtin_models()[identifier])}}
        video_updates = {}
        for identifier, model in document['models'].items():
            template = model['templateId']
            if model['kind'] != 'video':
                continue
            current = model['params']
            params = current.copy()
            label = model['label']
            if template in RUNPOD_H3_TEMPLATES:
                # H3 uses separate nodes for timed guides and appearance images.
                params.pop('combinedImageLimit', None)
                defaults = builtin_models()[template]['params']
                if tuple(params.get('referenceFields') or ()) != tuple(defaults['referenceFields']):
                    params['referenceFields'] = list(defaults['referenceFields'])
                params['referenceSetsDuration'] = defaults['referenceSetsDuration']
                params['audioReferenceWithoutFrames'] = defaults['audioReferenceWithoutFrames']
                if 'text-to-video' not in params['modes']:
                    params['modes'] = [*params['modes'], 'text-to-video']
                params.setdefault('videoBounds', list(defaults['videoBounds']))
                for mode in ('photo-video-prompt', 'photo-audio-video-prompt'):
                    if mode not in params['workModes']:
                        params['workModes'] = [*params['workModes'], mode]
            if template in ('minimax:h3@max-refs', 'minimax:h3@0-refs'):
                params['referenceImageRoles'] = True
                if current.get('combinedImageLimit') == 8:
                    params['combinedImageLimit'] = 9
                    if identifier == template:
                        for field in ('maxImages', 'visualRefs'):
                            if current.get(field) == 8:
                                params[field] = 9
            if template == 'minimax/h3-max/reference-to-video':
                params.pop('combinedImageLimit', None)
            if template == RUNPOD_H3:
                defaults = builtin_models()[template]['params']
                if identifier == RUNPOD_H3 and 'referenceFields' not in current and current['maxImages'] == 2:
                    params['maxImages'] = defaults['maxImages']
                for field in ('visualRefs', 'referenceAudioSetsMinimum', 'audioBounds'):
                    params.setdefault(field, defaults[field])
                if 'reference-to-video' not in params['modes']:
                    params['modes'] = [*params['modes'], 'reference-to-video']
                if 'photo-audio-prompt' not in params['workModes']:
                    params['workModes'] = [*params['workModes'], 'photo-audio-prompt']
                if identifier == RUNPOD_H3 and label == 'MiniMax H3 · кадры':
                    label = builtin_models()[template]['label']
            if photo_reference_input(params) and 'photo-prompt' not in params['workModes']:
                params['workModes'] = [*params['workModes'], 'photo-prompt']
            if template in RUNPOD_BF16:
                # Older profiles had one frame and no lastFrame capability.
                frame_limit = 2 if not current.get('lastFrame') and current.get('maxImages') == 1 else min(current['maxImages'], 2)
                params.update(maxImages=frame_limit, lastFrame=True, visualRefs=0)
            if template == RUNPOD_LTX:
                params.update(endOnlyMode='native', audioReferenceWithoutFrames=True,
                              modes=list(dict.fromkeys([*current['modes'], 'text-to-video'])),
                              workModes=list(dict.fromkeys([*current['workModes'], 'photo-audio'])))
            if params != current or label != model['label']:
                video_updates[identifier] = dict(model, params=params, label=label)
        if video_updates:
            document = document | {'models': document['models'] | video_updates}
        return document
    return apply_legacy(fresh(runtime), raw)


def compatibility(document):
    result = {**document['legacy'], **document['defaults'], 'promptOverrides': document['prompts'], '_studio': document}
    for provider in LEGACY_KEYS:
        connection = document['providers'].get(provider) or {}
        if connection.get('enabled') and connection.get('key'):
            result[provider + 'Key'] = connection['key']
    connection = document['providers'].get('openai') or {}
    if connection.get('imageBaseUrl') or connection.get('baseUrl') != ADAPTERS['openai']['url']:
        result['openaiBase'] = connection.get('imageBaseUrl') or connection.get('baseUrl')
    model = document['models'].get(role_id(result, 'assistant') or assigned_id(result, 'assistant'))
    if model:
        result.update(assistantProvider=model['providerId'], assistantModel=model['nativeId'])
    # The compatibility fields are computed. The encrypted catalogue remains the authority.
    result['imageModel'] = role_id(result, 'look-image') or assigned_id(result, 'look-image')
    preferred_video = role_id(result, 'video-default') or result.get('videoModel')
    if preferred_video in document['models'] and not model_enabled(document, document['models'][preferred_video]):
        preferred_video = None
    result['videoModel'] = preferred_video
    result['customImageModels'] = [model['id'] for model in document['models'].values()
                                   if model['kind'] == 'image' and model_enabled(document, model)
                                   and model['id'] not in builtin_models()]
    return result


def connection_ready(record, runtime=None):
    if not record or not record.get('enabled'):
        return False
    adapter = record['adapter']
    if adapter == 'local':
        return True
    if adapter == 'comfyui':
        return bool(record['baseUrl'] and (record.get('workflow') or (runtime or {}).get('comfyWorkflow')))
    if adapter == 'runpod':
        return bool(record.get('key') and RUNPOD_ENDPOINT.fullmatch(record['baseUrl']))
    return bool(record['baseUrl'] and (record.get('key') or ADAPTERS[adapter].get('optionalKey')))


def provider_connection(document, identifier, credential_provider_id=None):
    providers = document.get('providers', {})
    connection = providers.get(identifier)
    if connection and connection.get('enabled') and not connection.get('key'):
        sources = ()
        if identifier in (RUNPOD_SPEECH_MODELS[RUNPOD_QWEN_MODEL], RUNPOD_ESPEECH_PROVIDER, ACE_PROVIDER):
            shared = (RUNPOD_SPEECH_MODELS[RUNPOD_MINIMAX_MODEL], 'runpod')
            sources = (credential_provider_id,) if credential_provider_id in shared else shared
        elif identifier in RUNPOD_SPEECH_ENDPOINTS:
            sources = (RUNPOD_SPEECH_MODELS[RUNPOD_MINIMAX_MODEL], 'runpod')
        for source_id in sources:
            source = providers.get(source_id, {})
            if source.get('enabled') and source.get('key'):
                return dict(connection, key=source['key'], credentialProviderId=source_id)
    return connection


def balance_groups(document):
    connections = sorted(
        (provider_connection(document, item['id']) for item in document['providers'].values()
         if item.get('enabled') and item['adapter'] in BALANCE_ADAPTERS),
        key=lambda row: (BALANCE_ADAPTERS.index(row['adapter']), row['id'] != row['adapter'], row['id']),
    )
    shared_keys = {item['key'] for item in connections
                   if item['id'] in RUNPOD_SHARED_BALANCE and connection_ready(item)}
    groups = {}
    for item in connections:
        group = ('provider', item['id'])
        if item['adapter'] == 'runpod':
            if item['id'] in RUNPOD_SHARED_BALANCE or item.get('key') in shared_keys:
                group = ('runpod', 'shared')
            elif connection_ready(item):
                group = ('runpod-key', item['key'])
        groups.setdefault(group, []).append(item)
    return groups.values()


def balance_row(group):
    connection = group[0]
    adapter = connection['adapter']
    return dict(id=connection['id'], adapter=adapter, label=connection['label'],
                configured=any(connection_ready(item) for item in group), remaining=None,
                unit='credits' if adapter == 'vidu' else 'USD')


def model_enabled(document, model):
    provider = model and document['providers'].get(model['providerId'])
    return bool(provider and provider.get('enabled') and model.get('enabled') and not model.get('deleted'))


def model_ready(document, model, runtime=None):
    return model_enabled(document, model) and connection_ready(provider_connection(document, model['providerId']), runtime)


def enabled_runtime(document, runtime):
    if not document or not runtime:
        return runtime
    disabled = {key for role, key in HOST_MODEL_KEYS.items()
                if not model_enabled(document, document['models'].get(SERVICE_IDS[role]))}
    return {key: value for key, value in runtime.items() if key not in disabled}


def runtime_models(document, runtime):
    host = enabled_runtime(document, runtime)
    splitter = bool(host.get('analysisPython') and host.get('splitterRoot'))
    return {
        'splitter': splitter,
        'local-vision': splitter and bool(host.get('visionRuntime')),
        'transcription': bool((host.get('speechPython') or host.get('analysisPython')) and host.get('speechModel')),
        'sync-review': bool(host.get('syncCheckModel') and host.get('syncCheckPython')),
    }


def compatible_assignment(role, model, provider):
    spec = ASSIGNMENTS[role]
    if model['kind'] != spec['kind']:
        return False
    params = model['params']
    if spec.get('projectDefault') and (params.get('internal') or provider['adapter'] in ('comfyui', 'local')):
        return False
    if role == 'film-music':
        return params.get('role') in ('film-music', 'music')
    if role == 'music' and model['templateId'] == ACE_STEP:
        return True
    if role == 'voice-design' and provider['adapter'] == 'runpod' and model['templateId'] == RUNPOD_QWEN_MODEL:
        return True
    return (role != 'speech' or params.get('speechFirst')) and (not spec.get('tools') or params.get('tools')) and (not spec.get('vision') or params.get('vision')) and (
        not spec.get('role') or params.get('role') == spec['role'])


def save_assignment(document, role, identifier):
    assignments = document['assignments']
    previous = assignments.get(role)
    if previous == identifier:
        return
    if previous:
        history = document.setdefault('assignmentHistory', {})
        history[role] = [previous, *(item for item in history.get(role, ()) if item != previous)]
    if identifier:
        assignments[role] = identifier
    else:
        assignments.pop(role, None)


def generation_catalog(document, runtime):
    from .providers import AUDIO_LIMITS_MS
    from .video_models import model_audio_contract, selection_limit

    result = dict(video=[], image=[], audio=[])
    for entry in document['models'].values():
        kind = entry['kind']
        provider = document['providers'].get(entry['providerId'])
        if kind not in result or not model_enabled(document, entry) or entry['params'].get('internal'):
            continue
        params = entry['params']
        model = dict(params, id=entry['id'], label=entry['label'], provider=provider['adapter'],
                     providerId=provider['id'], providerLabel=provider['label'],
                     configured=model_ready(document, entry, runtime), templateId=entry['templateId'])
        if kind == 'audio' and compatible_assignment('music', entry, provider):
            model['storyMusic'] = True
        if kind == 'audio' and entry['templateId'] in AUDIO_LIMITS_MS:
            low, high = AUDIO_LIMITS_MS[entry['templateId']]
            model.update(minSeconds=low / 1000, maxSeconds=high / 1000)
        if entry['nativeId'] != entry['templateId'] and kind != 'image':
            model['nativeId'] = entry['nativeId']
        if kind == 'video':
            model['selectionLimit'] = selection_limit(model)
            if audio := model_audio_contract(model):
                model['modelAudio'] = audio
        result[kind].append(model)
    image = role_id({'_studio': document}, 'look-image') or document['assignments'].get('look-image')
    result['image'].sort(key=lambda item: item['id'] != image)
    result['audio'].sort(key=lambda item: item['provider'] != 'runpod')
    positions = {identifier: position for position, identifier in enumerate(builtin_models())}
    result['video'].sort(key=lambda item: (positions.get(item['id'], len(positions)), item['id']))
    return result


def profile_for(settings, identifier):
    return settings.get('_studio', {}).get('models', {}).get(identifier)


def connected_model(settings, identifier):
    document = settings.get('_studio')
    model = document and document['models'].get(identifier)
    provider = model and provider_connection(document, model['providerId'])
    return model, provider


def assigned_model(settings, role):
    return connected_model(settings, role_id(settings, role))


def assigned_id(settings, role):
    default = default_assistant() if role == 'assistant' else DEFAULT_DIRECTORS.get(role)
    document = settings.get('_studio')
    if not document:
        return default
    identifier = document['assignments'].get(role, default)
    return identifier if model_enabled(document, document['models'].get(identifier)) else None


def role_id(settings, role, fallback=None, *, matches=None, runtime=None):
    """Choose a configured model without changing the saved preference."""
    from .providers import AMBIENCE_MODEL, MUSIC_MODEL

    document = settings.get('_studio')
    if not document:
        return assigned_id(settings, role) or fallback
    preferred = document['assignments'].get(role)
    defaults = {
        **{key: (identifier,) for key, identifier in DEFAULT_DIRECTORS.items()},
        'assistant': (default_assistant(),),
        'frame-composition': (document['assignments'].get('assistant'), default_assistant(), 'fal/vision-director'),
        'look-image': ('gpt-image-2',),
        'speech': (RUNWARE_SPEECH_MODEL, SPEECH_MODEL),
        'voice-reference': (REFERENCE_SPEECH_MODEL,),
        ESPEECH_REFERENCE_ROLE: (RUNPOD_ESPEECH_MODEL,),
        'voice-design': tuple(model for model, _ in VOICE_DESIGN_MODELS.values()),
        'effects': (AMBIENCE_MODEL,),
        'music': (MUSIC_MODEL,),
        'film-music': (ACE_STEP, MUSIC_MODEL),
        'lip-sync': ('fal-ai/sync-lipsync/v3',),
    }.get(role, ())
    history = document.get('assignmentHistory', {}).get(role, ())
    models = document['models']
    runpod = [identifier for identifier, model in models.items() if model['kind'] == ASSIGNMENTS[role]['kind']
              and document['providers'].get(model['providerId'], {}).get('adapter') == 'runpod']
    first = {'speech': RUNPOD_MINIMAX_MODEL, 'video-default': RUNPOD_H3}.get(role)
    runpod.sort(key=lambda identifier: identifier != first)
    if role == 'video-default' and not preferred:
        # When RunPod is unavailable the project planner chooses for the specific work mode.
        candidates = runpod
    else:
        standard = (*runpod, fallback, *defaults)
        candidates = chain((preferred, *history, *standard) if preferred else (*standard, *history), reversed(models))
    for identifier in candidates:
        model = models.get(identifier)
        # An automatic storyboard must not start a GPU for each musical cue just
        # because the author connected a provider for the single full-film bed.
        if role == 'music' and model and model['templateId'] == ACE_STEP and identifier != preferred:
            continue
        if (model_ready(document, model, runtime) and compatible_assignment(role, model, document['providers'][model['providerId']])
                and (matches is None or matches(model))):
            return identifier
    return fallback if role == 'video-default' and not preferred else None


def role_ready(settings, role, fallback=None, runtime=None):
    document = settings.get('_studio')
    if not document:
        model = builtin_models().get(fallback or DEFAULT_DIRECTORS.get(role))
        return bool(model and settings.get(model['providerId'] + 'Key'))
    entry = document['models'].get(role_id(settings, role, fallback, runtime=runtime))
    return model_ready(document, entry, runtime)


def profile_ready(settings, identifier, runtime=None):
    document = settings.get('_studio')
    if not document:
        entry = builtin_models().get(identifier)
        return bool(entry and settings.get(entry['providerId'] + 'Key'))
    return model_ready(document, document['models'].get(identifier), runtime)


def snapshot_profile(settings, identifier):
    entry, provider = connected_model(settings, identifier)
    if not entry or not provider:
        return None
    endpoint = (provider.get('imageBaseUrl') or provider['baseUrl']) if entry['kind'] == 'image' else provider['baseUrl']
    profile = dict(id=entry['id'], providerId=provider['id'], adapter=provider['adapter'], endpoint=endpoint,
                   nativeId=entry['nativeId'], templateId=entry['templateId'], params=deepcopy(entry['params']))
    if credential := provider.get('credentialProviderId'):
        profile['credentialProviderId'] = credential
    return profile


def capture_job_profiles(job, settings):
    from .providers import AMBIENCE_MODEL, MUSIC_MODEL

    kind = job['kind']
    if kind not in ('voiceover', 'audio') and not job.get('spec', {}).get('voiceSync'):
        return
    request = job['request']
    roles = {}
    if kind == 'voiceover':
        first_child = (request.get('children') or [{}])[0]
        synthesis = request.get('synthesis') or first_child.get('request', {}).get('synthesis') or {}
        roles.update({'voice-director': role_id(settings, 'voice-director'),
                      'speech': synthesis.get('profileId') or synthesis.get('model') or SPEECH_MODEL,
                      'voice-reference': role_id(settings, 'voice-reference', REFERENCE_SPEECH_MODEL),
                      ESPEECH_REFERENCE_ROLE: role_id(settings, ESPEECH_REFERENCE_ROLE)})
    if kind == 'audio' and not job.get('modelProfile'):
        roles.update({'sound-director': role_id(settings, 'sound-director'),
                      'effects': role_id(settings, 'effects', AMBIENCE_MODEL),
                      'music': role_id(settings, 'music', MUSIC_MODEL)})
    if job.get('spec', {}).get('voiceSync') or kind == 'voiceover':
        roles.update({role: role_id(settings, role) for role in ('speaker-coverage', 'picture-timing', 'picture-faces')})
        roles['lip-sync'] = role_id(settings, 'lip-sync', 'fal-ai/sync-lipsync/v3')
    profiles = {role: snapshot_profile(settings, identifier) for role, identifier in roles.items()}
    if any(profiles.values()):
        job['inferenceProfiles'] = {role: profile for role, profile in profiles.items() if profile}
