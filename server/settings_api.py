"""Owner-scoped management of connections, models and their studio roles."""
import ipaddress
import json
import math
import re
from contextlib import closing
from copy import deepcopy
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from .model_catalog import (ADAPTERS, ASSIGNMENTS, EFFORTS, IMAGE_QUALITY, RUNPOD_ENDPOINT, RUNPOD_PRESETS, builtin_models,
                            compatible_assignment, connection_ready, model_enabled, model_profile, model_ready,
                            provider_connection, role_id, runtime_models, save_assignment, text_profile)
from .store import rejected_voice_description, uid, unconfirmed_submission
from .video_models import RUNPOD_BF16


EDITABLE_PARAMETERS = {
    'video': ('minSeconds', 'maxSeconds', 'maxSecondsByResolution', 'durations', 'resolutions', 'maxImages', 'promptLimit', 'rate', 'rates',
              'minBillable', 'inputImageRate', 'visualRefs', 'sendResolution', 'sendAspectRatio', 'noPrompt'),
    'audio': ('rate', 'perMinute', 'per1000'),
    'image': ('quality',),
    'text': ('tools', 'vision', 'maxTokens', 'efforts', 'temperature'),
}


class Edit(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: int = Field(ge=0)


class EnabledEdit(Edit):
    enabled: StrictBool


class ConnectionEdit(Edit):
    adapter: str
    label: str = Field(min_length=1, max_length=100)
    baseUrl: str = Field('', max_length=500)
    imageBaseUrl: str | None = Field(None, max_length=500)
    key: str | None = Field(None, max_length=4096)
    enabled: bool | None = None
    workflow: dict | None = None


class ModelEdit(Edit):
    label: str = Field(min_length=1, max_length=160)
    providerId: str
    nativeId: str = Field(pattern=r'^[\w][\w.:/@+~-]{0,179}$')
    kind: str
    templateId: str | None = None
    sourceId: str | None = None
    enabled: bool | None = None
    params: dict = Field(default_factory=dict)


class AssignmentEdit(Edit):
    assignments: dict[str, str | None] = Field(default_factory=dict, description='Map changed role IDs to profile IDs. Each selected profile must list the role in assignmentRoles. A null value restores automatic selection.')
    assistantEffort: str | None = None
    imageQuality: str | None = None


class StudioProvider(BaseModel):
    model_config = ConfigDict(extra='allow')
    id: str
    adapter: str = Field(description='Platform shared by this connection and its model profiles.')
    label: str
    enabled: bool
    configured: bool
    hasKey: bool = Field(description='Whether this connection stores its own key. Some RunPod connections share credentials.')


class StudioModel(BaseModel):
    model_config = ConfigDict(extra='allow')
    id: str
    label: str
    kind: str
    providerId: str
    templateId: str
    enabled: bool
    configured: bool
    assignmentRoles: list[str] = Field(description='Assignable studio roles supported by this enabled profile and connection. Check configured separately before generation.')


class StudioSettingsView(BaseModel):
    model_config = ConfigDict(extra='allow')
    revision: int = Field(description='Use the current revision on the next settings write.')
    providers: list[StudioProvider]
    models: list[StudioModel]
    roles: dict[str, dict]
    assignments: dict[str, str] = Field(description='Saved profile IDs by role.')
    effectiveAssignments: dict[str, str] = Field(description='Configured profiles currently selected for non-host roles, including automatic choices and fallbacks.')
    defaults: dict


def require_name(value):
    if not value.strip():
        raise HTTPException(422, 'Введите название.')
    return value.strip()


def local_host(hostname):
    if hostname == 'localhost' or hostname.endswith('.local'):
        return True
    try:
        ip = ipaddress.ip_address(hostname)
    except ValueError:
        return False
    if ip.is_loopback:
        return True
    private_ranges = ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', 'fc00::/7')
    return any(ip in ipaddress.ip_network(prefix) for prefix in private_ranges)


def endpoint(value, adapter):
    options = ADAPTERS[adapter]
    if options.get('fixedUrl'):
        return options['url']
    value = value.strip().rstrip('/') or options['url']
    if adapter == 'runpod':
        if not value or RUNPOD_ENDPOINT.fullmatch(value):
            return value
        raise HTTPException(422, 'Введите URL endpoint Runpod в формате https://api.runpod.ai/v2/ENDPOINT_ID.')
    try:
        parsed = urlsplit(value)
        if (not parsed.hostname or parsed.username is not None or parsed.query or parsed.fragment
                or parsed.port == 0 or any(char.isspace() or char in '\\' for char in value)):
            raise ValueError
        if parsed.scheme == 'https':
            return value
        if adapter in ('openai-chat', 'comfyui') and parsed.scheme == 'http' and local_host(parsed.hostname):
            return value
    except ValueError:
        pass
    raise HTTPException(422, 'Укажите базовый URL по HTTPS или HTTP-адрес локального сервера.')


def settings_view(document, config):
    providers = {}
    for id_, item in document['providers'].items():
        providers[id_] = {k: v for k, v in item.items() if k not in ('key',)}
        providers[id_].update(configured=connection_ready(provider_connection(document, id_), config.runtime),
                               hasKey=bool(item.get('key')),
                               managed=bool(ADAPTERS[item['adapter']].get('managed')))
    availability = runtime_models(document, config.runtime)
    models = [dict(model, assignmentRoles=[role for role, spec in ASSIGNMENTS.items() if not spec.get('host') and
                                           compatible_assignment(role, model, document['providers'][model['providerId']])]
                   if model_enabled(document, model) else [],
                   configured=availability.get(model['params'].get('hostRole'), False)
                   if model['kind'] == 'analysis' else model_ready(document, model, config.runtime))
              for model in document['models'].values() if not model.get('deleted')]
    effective = {role: identifier for role, spec in ASSIGNMENTS.items() if not spec.get('host')
                 and (identifier := role_id({'_studio': document}, role, runtime=config.runtime))}
    return dict(revision=document['revision'], providers=list(providers.values()), models=models, adapters=ADAPTERS,
                roles=ASSIGNMENTS, assignments=document['assignments'], effectiveAssignments=effective, defaults=document['defaults'],
                editableParameters=EDITABLE_PARAMETERS,
                templates=[dict(id=record['id'], label=record['label'], kind=record['kind'],
                                nativeId=record['nativeId'],
                                adapter='runpod' if record['providerId'] in RUNPOD_PRESETS else record['providerId'],
                                templateId=record['templateId'])
                           for record in builtin_models().values() if record['kind'] in ('video', 'audio')
                           or record['providerId'] == 'fal' and record['kind'] == 'text'],
                hostAvailable=availability, hostSettings=document['host'])


def job_connections(job):
    profiles = [value for value in (job.get('modelProfile'), job.get('assistantProfile'), job.get('stepProfile'),
                *(job.get('inferenceProfiles') or {}).values()) if isinstance(value, dict)]
    connections = {profile['providerId'] for profile in profiles if profile.get('providerId')}
    connections.update(profile['credentialProviderId'] for profile in profiles if profile.get('credentialProviderId'))
    # Legacy jobs use the original provider ID. Multi-step audio also consults fal.ai.
    if not job.get('modelProfile') and job.get('provider'):
        connections.add(job['provider'])
    if not job.get('assistantProfile') and job.get('assistantProvider'):
        connections.add(job['assistantProvider'])
    if job.get('kind') in ('voiceover', 'audio'):
        connections.add('fal')
    return connections


def protect_jobs(db, account, *, provider=None, model=None, disabling=False):
    query = "SELECT document FROM jobs WHERE owner=? AND state IN ('queued','running','error','cancelled')"
    with closing(db.execute(query, (account,))) as rows:
        for row in rows:
            job = json.loads(row['document'])
            active = job['status'] in ('queued', 'running')
            if not active:
                if rejected_voice_description(job):
                    continue
                remote = job.get('providerTaskId') or job.get('runwareTaskUUID')
                if disabling and not remote:
                    continue
                if not (unconfirmed_submission(job) or job.get('providerTaskId') and not job.get('providerTerminalError')
                        and job['status'] == 'error' and job.get('submissionState') in ('accepted', 'completed')):
                    continue
            recovery = 'Откройте связанное задание в очереди, чтобы проверить отправку или возобновить получение результата.'
            if provider and provider in job_connections(job):
                raise HTTPException(409, 'Подключение используется в очереди. Завершите или остановите связанные задания.'
                                    if active else 'Подключение нужно для незавершённого запроса. ' + recovery)
            if not model:
                continue
            identifiers = {job.get('spec', {}).get('model'), job.get('request', {}).get('model'),
                           (job.get('assistantProfile') or {}).get('id'), (job.get('modelProfile') or {}).get('id'),
                           (job.get('stepProfile') or {}).get('id')}
            identifiers.update(profile['id'] for profile in (job.get('inferenceProfiles') or {}).values() if profile)
            if model in identifiers:
                raise HTTPException(409, 'Модель используется в очереди. Завершите или остановите связанные задания.'
                                    if active else 'Модель нужна для незавершённого запроса. ' + recovery)


def valid_parameters(kind, original, changes):
    allowed = EDITABLE_PARAMETERS[kind]
    if set(changes) - set(allowed):
        raise HTTPException(422, 'Есть параметры, которые не поддерживает этот тип модели.')
    values = {**original, **changes}

    def number(item, low, high):
        return type(item) in (int, float) and math.isfinite(item) and low <= item <= high

    if kind == 'text':
        if (any(type(values.get(field)) is not bool for field in ('tools', 'vision'))
                or type(values.get('maxTokens')) is not int or not 64 <= values['maxTokens'] <= 128000
                or not isinstance(values.get('efforts'), list) or not values['efforts']
                or any(e not in EFFORTS for e in values['efforts'])
                or ('temperature' in values and not number(values['temperature'], 0, 2))):
            raise HTTPException(422, 'Проверьте возможности, лимит ответа и усилие модели.')
    elif kind == 'image':
        if values.get('quality', 'medium') not in IMAGE_QUALITY:
            raise HTTPException(422, 'Выберите качество изображения.')
    else:
        for field in ('rate', 'per1000', 'perMinute', 'inputImageRate', 'minBillable'):
            if field in values and not number(values[field], 0, 1000000):
                raise HTTPException(422, 'Тариф и порог тарификации должны быть неотрицательными числами.')
        if kind == 'video' and not original.get('internal'):
            sizes = values['resolutions']
            durations = values.get('durations')
            if (not isinstance(sizes, (list, tuple)) or not sizes or any(size not in original['resolutions'] for size in sizes)
                    or any(field in values and not number(values[field], .001, 86400) for field in ('minSeconds', 'maxSeconds'))
                    or values.get('minSeconds', 0) > values.get('maxSeconds', 86400)
                    or durations is not None and (not isinstance(durations, (list, tuple)) or not durations
                        or any(not number(item, .001, 86400) for item in durations))
                    or any(field in changes and (type(changes[field]) is not int or not 0 <= changes[field] <= limit)
                           for field, limit in (('maxImages', 30), ('visualRefs', 30), ('promptLimit', 120000)))
                    or any(field in changes and type(changes[field]) is not bool
                           for field in ('sendResolution', 'sendAspectRatio', 'noPrompt'))
                    or ('rates' in changes and (not isinstance(values['rates'], dict)
                        or any(key not in sizes or not number(value, 0, 1000000) for key, value in values['rates'].items())))):
                raise HTTPException(422, 'Проверьте разрешения, лимиты входов и длительности модели.')
            limits = values.get('maxSecondsByResolution', {})
            minimum = min(durations) if durations else values.get('minSeconds', .001)
            maximum = min(max(durations), values.get('maxSeconds', 86400)) if durations else values.get('maxSeconds', 86400)
            if not isinstance(limits, dict) or any(
                    size not in sizes or not number(limit, minimum, maximum)
                    or values.get('integerSeconds') and limit != int(limit) for size, limit in limits.items()):
                raise HTTPException(422, 'Лимит длительности для разрешения должен входить в диапазон модели.')
    return values


def attach(app, owner, store, vault):
    base = '/api/studio/settings'
    view_response = {200: {'model': StudioSettingsView}}

    def view(document):
        return settings_view(document, store.config)

    def read(account, db, revision):
        document = vault.catalog(account, db)
        if document['revision'] != revision:
            raise HTTPException(409, 'Настройки изменились. Загрузите актуальную версию.')
        return document

    @app.get(base, responses=view_response, description='Browser owner session. Read connection readiness, assignmentRoles, saved preferences and effective profiles.')
    def load(account=Depends(owner)):
        return view(vault.catalog(account))

    def change_enabled(account, identifier, body, collection):
        with store.transaction() as db:
            document = read(account, db, body.revision)
            record = document[collection].get(identifier)
            is_provider = collection == 'providers'
            if not record or record.get('deleted'):
                raise HTTPException(404, 'Подключение не найдено.' if is_provider else 'Модель не найдена.')
            if record['enabled'] != body.enabled:
                if not body.enabled:
                    protection = {'provider' if is_provider else 'model': identifier}
                    protect_jobs(db, account, disabling=True, **protection)
                record['enabled'] = body.enabled
                vault.save_catalog(account, document, db)
        return view(document)

    def connection(account, identifier, body):
        adapter = body.adapter
        if adapter not in ADAPTERS or ADAPTERS[adapter].get('managed'):
            raise HTTPException(422, 'Выберите поддерживаемый тип подключения.')
        with store.transaction() as db:
            document = read(account, db, body.revision)
            providers = document['providers']
            original = providers.get(identifier) if identifier else None
            if identifier and not original:
                raise HTTPException(404, 'Подключение уже удалено.')
            if original and original['adapter'] != adapter:
                raise HTTPException(422, 'Для другого типа API создайте отдельное подключение.')
            url = endpoint(body.baseUrl, adapter)
            identifier = identifier or (adapter if adapter not in providers and adapter != 'openai-chat' else 'p-' + uid())
            state = dict(original or {}, id=identifier, adapter=adapter, label=require_name(body.label), baseUrl=url)
            if body.enabled is not None:
                state['enabled'] = body.enabled
            else:
                state.setdefault('enabled', True)
            if adapter == 'openai' and body.imageBaseUrl is not None:
                state['imageBaseUrl'] = endpoint(body.imageBaseUrl, adapter) if body.imageBaseUrl.strip() else ''
            if body.key is not None:
                if any(ord(char) < 32 or ord(char) > 126 for char in body.key):
                    raise HTTPException(422, 'Ключ содержит недопустимые символы.')
                if body.key.strip():
                    state['key'] = body.key.strip()
                else:
                    state.pop('key', None)
            if adapter == 'comfyui' and body.workflow is not None:
                if not body.workflow or len(json.dumps(body.workflow)) > 800000:
                    raise HTTPException(422, 'Загрузите workflow в формате API ComfyUI до 800 КБ.')
                state['workflow'] = body.workflow
            elif body.workflow is not None:
                raise HTTPException(422, 'Workflow доступен для подключения ComfyUI.')
            elif adapter == 'comfyui' and 'workflow' in body.model_fields_set:
                state.pop('workflow', None)
            if original:
                if any(original.get(key) != state.get(key) for key in ('baseUrl', 'imageBaseUrl', 'key', 'workflow')):
                    protect_jobs(db, account, provider=identifier)
                elif original['enabled'] and not state['enabled']:
                    protect_jobs(db, account, provider=identifier, disabling=True)
            providers[identifier] = state
            vault.save_catalog(account, document, db)
        return view(document)

    @app.post(base + '/providers', responses=view_response)
    def create_provider(body: ConnectionEdit, account=Depends(owner)):
        return connection(account, None, body)

    @app.put(base + '/providers/{identifier}', responses=view_response)
    def update_provider(identifier: str, body: ConnectionEdit, account=Depends(owner)):
        return connection(account, identifier, body)

    @app.patch(base + '/providers/{identifier}', responses=view_response)
    def set_provider_enabled(identifier: str, body: EnabledEdit, account=Depends(owner)):
        return change_enabled(account, identifier, body, 'providers')

    @app.delete(base + '/providers/{identifier}', responses=view_response)
    def delete_provider(identifier: str, revision: int, account=Depends(owner)):
        with store.transaction() as db:
            document = read(account, db, revision)
            if identifier not in document['providers'] or ADAPTERS[document['providers'][identifier]['adapter']].get('managed'):
                raise HTTPException(404, 'Удаляемое подключение не найдено.')
            protect_jobs(db, account, provider=identifier)
            document['providers'].pop(identifier)
            vault.save_catalog(account, document, db)
        return view(document)

    def model(account, identifier, body):
        with store.transaction() as db:
            document = read(account, db, body.revision)
            provider = document['providers'].get(body.providerId)
            models = document['models']
            original = models.get(identifier) if identifier else None
            if identifier and (not original or original.get('deleted')):
                raise HTTPException(404, 'Модель уже удалена.')
            if not provider or body.kind not in EDITABLE_PARAMETERS or body.kind not in ADAPTERS[provider['adapter']]['kinds']:
                raise HTTPException(422, 'Подключение не поддерживает этот тип модели.')
            if not original and not provider['enabled']:
                raise HTTPException(422, 'Включите подключение перед добавлением модели.')
            if any(part in ('', '.', '..') for part in body.nativeId.split('/')):
                raise HTTPException(422, 'Проверьте ID модели у провайдера.')
            source = original or models.get(body.sourceId) or builtin_models().get(body.templateId)
            if source:
                old_provider = document['providers'].get(source['providerId'])
                template = builtin_models().get(source['templateId'])
                adapter = old_provider['adapter'] if old_provider else template and template['providerId']
                portable_text = source['templateId'] == 'assistant' and body.kind == 'text' and provider['adapter'] != 'fal'
                if source['kind'] != body.kind or (adapter and adapter != provider['adapter'] and not portable_text):
                    raise HTTPException(422, 'Выберите шаблон с совместимым типом API.')
                template_id = source['templateId']
                previous_params = deepcopy(source['params'])
            elif body.kind == 'text' and provider['adapter'] != 'fal':
                template_id = 'assistant'
                previous_params = text_profile(provider['id'], body.nativeId)['params']
                if provider['adapter'] in ('anthropic', 'openai-chat'):
                    previous_params.update(efforts=['auto'])
            elif body.kind == 'image' and provider['adapter'] == 'openai':
                template_id, previous_params = 'openai-image', {}
            else:
                raise HTTPException(422, 'Выберите шаблон для запросов к провайдеру.')
            if body.kind == 'text' and provider['adapter'] == 'fal' and template_id not in ('fal/text-director', 'fal/vision-director'):
                raise HTTPException(422, 'Выберите профиль текстового агента fal.ai.')
            if original and original['providerId'] != body.providerId:
                raise HTTPException(422, 'Скопируйте модель, чтобы использовать её в другом подключении.')
            if any(item['id'] != identifier and not item.get('deleted') and
                    (item['providerId'], item['kind'], item['nativeId'], item['templateId']) ==
                    (provider['id'], body.kind, body.nativeId, template_id) for item in models.values()):
                raise HTTPException(409, 'Такой профиль модели уже есть у этого провайдера.')
            params = valid_parameters(body.kind, previous_params, body.params)
            if template_id in RUNPOD_BF16 and (params['maxImages'] > 2 or params.get('visualRefs')):
                raise HTTPException(422, 'Профиль принимает до двух ключевых кадров. Референсы внешности применяются к кадрам.')
            if body.kind == 'text' and provider['adapter'] in ('anthropic', 'openai-chat', 'fal'):
                params['efforts'] = ['auto']
            if body.kind == 'text' and provider['adapter'] == 'fal':
                params['tools'] = False
            record = model_profile(identifier or 'm-' + uid(), body.kind, provider['id'], body.nativeId,
                                   require_name(body.label), template_id, params)
            record['enabled'] = body.enabled if body.enabled is not None else (original or {}).get('enabled', True)
            if original:
                if any(original.get(key) != record.get(key) for key in ('nativeId', 'params')):
                    protect_jobs(db, account, model=identifier)
                elif original['enabled'] and not record['enabled']:
                    protect_jobs(db, account, model=identifier, disabling=True)
            models[record['id']] = record
            vault.save_catalog(account, document, db)
        return view(document)

    @app.post(base + '/models', responses=view_response)
    def create_model(body: ModelEdit, account=Depends(owner)):
        return model(account, None, body)

    @app.put(base + '/models/{identifier:path}', responses=view_response)
    def update_model(identifier: str, body: ModelEdit, account=Depends(owner)):
        return model(account, identifier, body)

    @app.patch(base + '/models/{identifier:path}', responses=view_response)
    def set_model_enabled(identifier: str, body: EnabledEdit, account=Depends(owner)):
        return change_enabled(account, identifier, body, 'models')

    @app.delete(base + '/models/{identifier:path}', responses=view_response)
    def delete_model(identifier: str, revision: int, account=Depends(owner)):
        with store.transaction() as db:
            document = read(account, db, revision)
            record = document['models'].get(identifier)
            if not record or record['kind'] == 'analysis' or record.get('deleted'):
                raise HTTPException(404, 'Удаляемая модель не найдена.')
            protect_jobs(db, account, model=identifier)
            record.update(enabled=False, deleted=True)
            vault.save_catalog(account, document, db)
        return view(document)

    @app.put(base + '/assignments', responses=view_response,
             description='Browser owner session. Apply the supplied roles with the current revision. Read effectiveAssignments in the response.')
    def save_assignments(body: AssignmentEdit, account=Depends(owner)):
        with store.transaction() as db:
            document = read(account, db, body.revision)
            assignments = document['assignments']
            for role, identifier in body.assignments.items():
                if role not in ASSIGNMENTS or ASSIGNMENTS[role].get('host'):
                    raise HTTPException(422, 'Выберите назначение студии.')
                if identifier:
                    record = document['models'].get(identifier)
                    connection = record and document['providers'].get(record['providerId'])
                    if not model_enabled(document, record) or not compatible_assignment(role, record, connection):
                        raise HTTPException(422, 'Модель не поддерживает это назначение.')
                save_assignment(document, role, identifier)
            if 'look-image' in body.assignments:
                workspace = store.workspace(account, db, include_jobs=False)['workspace']
                if selected := assignments.get('look-image'):
                    workspace['prefs']['imageModel'] = selected
                else:
                    workspace['prefs'].pop('imageModel', None)
                store.write_workspace(account, workspace, db)
            if body.imageQuality is not None:
                if body.imageQuality not in IMAGE_QUALITY:
                    raise HTTPException(422, 'Выберите качество кадров.')
                document['defaults']['imageQuality'] = body.imageQuality
            assistant = document['models'].get(assignments.get('assistant'))
            if body.assistantEffort is not None:
                if not assistant or body.assistantEffort not in assistant['params'].get('efforts', ()):
                    raise HTTPException(422, 'Выберите поддерживаемое усилие рассуждений.')
                document['defaults']['assistantEffort'] = body.assistantEffort
            elif 'assistant' in body.assignments:
                document['defaults'].pop('assistantEffort', None)
            vault.save_catalog(account, document, db)
        return view(document)
