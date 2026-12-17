"""Versioned REST routes and credentials for production clients."""
import hashlib
import secrets
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field

from .directing import Direction, Intent
from .production import (ACTIONS, AspectRatio, FolderInput, Input, JobIds, JobInput, JobSubmission, ListJobs,
                         ListMedia, ListModels, NewProject, Resolution, VideoInputMode, WorkMode)
from .production_views import MediaPage
from .routes import project_in
from .store import now, uid
from .voice_catalog import RUNPOD_ESPEECH_MODEL

bearer = HTTPBearer(auto_error=False, scheme_name='ProductionToken')
DAY = 86400000


class CatalogQuery(ListModels):
    # GET clients can include unrelated query keys. Named actions validate their JSON arguments strictly.
    model_config = ConfigDict(extra='ignore')


class CatalogDefaults(BaseModel):
    imageModel: str | None = Field(None, description='Effective studio profile for generated frames and visual references.')
    videoModel: str | None = Field(None, description='Profile ID for the effective work mode. With configuredOnly=true this field is omitted if no compatible connection is configured.')
    workMode: WorkMode | None = Field(None, description='Requested preview mode, saved project mode, or photo-audio-prompt for a new project.')
    speechModel: str | None = Field(None, description='Ordinary synthesis profile. The plan checks the language and emotion of the target lines.')
    effectsModel: str | None = Field(None, description='Atmosphere and sound effects profile.')
    musicModel: str | None = Field(None, description='Score cues on the Effects track.')
    filmMusicModel: str | None = Field(None, description='Continuous instrumental film music profile for audio/film-music.')
    voiceReferenceModel: str | None = Field(None, description='Synthesis with an assigned character recording.')
    russianVoiceReferenceModel: str | None = Field(None, description='Russian reference speech. E-Speech uses a 1–15 second saved sample with an exact transcript and a line of up to 300 characters.')
    voiceDesignModel: str | None = Field(None, description='Default character audition profile for voice direction.')
    voicePresetModel: str | None = Field(None, description='Default character audition profile for an existing preset.')


class ModelAudio(BaseModel):
    default: bool
    field: str | None = None
    outputOnly: bool = False
    withoutReference: bool = Field(False, description='Model sound is selectable only without an input speech recording and outside photo-audio mode.')


class CatalogProfile(BaseModel):
    model_config = ConfigDict(extra='allow')
    id: str
    label: str
    provider: str = Field(description='Platform adapter, for example runpod or runware.')
    providerId: str = Field(description='Studio connection ID. Multiple RunPod endpoints can use the same adapter.')
    templateId: str
    configured: bool
    role: str | None = None
    storyMusic: bool | None = Field(None, description='Selectable via musicModel for story cues on the Effects track.')
    providerLabel: str | None = None
    aliases: list[str] | None = Field(None, description='Older IDs accepted for this profile.')
    workModes: list[WorkMode] | None = Field(None, description='Studio video workflows supported by this profile.')
    modes: list[str] | None = Field(None, description='Provider input contracts, such as frames-to-video and reference-to-video.')
    resolutions: list[Resolution] | None = None
    maxSecondsByResolution: dict[str, float] | None = Field(None, description='Profile duration caps in seconds for specific resolutions. Check scriptVideoLimits for the saved project and jobs/plan for the proposed run.')
    maxImages: int | None = Field(None, description='Image input limit for this profile. Video appearance references may have a separate allowance.')
    visualRefs: int | None = Field(None, description='Allowance for appearance references in the video contract.')
    selectionLimit: int | None = Field(None, description='Maximum number of selectable video keyframes before scene-specific limits apply.')
    referenceFields: tuple[str | None, str | None, str | None] | None = Field(None, description='Native field names for reference images, video and audio, in that order.')
    audioBounds: tuple[float, float] | None = Field(None, description='Minimum and maximum input audio duration, in seconds.')
    modelAudio: ModelAudio | None = Field(None, description='Sound generated with the video. Input speech is selected with useAudioReference.')


class VoiceSampleProfile(CatalogProfile):
    sampleMode: Literal['design', 'preset', 'reference']
    descriptionLimit: int = Field(description='Maximum voice direction length for a design audition, in characters.')


class VideoPlanSettings(BaseModel):
    modelId: str
    workMode: WorkMode
    inputMode: VideoInputMode
    aspectRatio: AspectRatio
    resolution: Resolution


class ScriptVideoLimits(BaseModel):
    modelId: str
    provider: str
    label: str
    aspectRatio: AspectRatio
    resolution: Resolution
    resolutions: list[Resolution]
    maxSeconds: float
    minSeconds: float | None = None
    durations: list[float] | None = None
    integerSeconds: bool | None = None
    workMode: WorkMode | None = None
    inputMode: VideoInputMode | None = None


class ModelCatalog(BaseModel):
    model_config = ConfigDict(extra='allow')
    catalog: dict[Literal['image', 'video', 'audio'], list[CatalogProfile]]
    defaults: CatalogDefaults
    rolesReady: dict[str, bool]
    voiceSampleModels: list[VoiceSampleProfile]
    voiceDesignDescriptionLimit: int
    voiceDesignLanguages: list[str]
    voiceLanguages: list[str]
    voicePresets: dict[str, list[str]]
    voicePresetGenders: dict[str, str]
    manualOnly: bool
    videoImport: bool
    speech: bool
    speechLanguages: list[str]
    analysis: dict[str, bool]
    timelineAudio: bool
    canRetryAudio: bool
    scriptVideoLimits: ScriptVideoLimits | None = Field(None, description='Selected video profile, input and shot durations for a project or an explicit workMode preview.')
    styles: list[dict[str, str]]


class SceneSummary(BaseModel):
    id: str
    name: str
    seconds: float
    revision: int = Field(description='Scene version to pass to update_scene and set_keyframe.')


class SceneSnapshot(SceneSummary):
    model_config = ConfigDict(extra='allow')
    script: str
    scriptFormat: Literal['action', 'screenplay'] | None = None
    direction: Direction | None = None
    bindings: dict[str, str] = Field(description='Project visual ID to look ID. Key direction.costumes by the bound character ID.')
    keys: dict[str, dict] = Field(description='The first and last keyframes, including their saved prompt, image and selection.')
    takeId: str
    takes: list[dict]


class ProjectSummary(BaseModel):
    model_config = ConfigDict(extra='allow')
    id: str
    name: str
    updatedAt: int = Field(description='Project version required for update_project.')
    aspectRatio: AspectRatio | None = None
    resolution: Resolution | None = None
    workMode: WorkMode | None = None
    videoModel: str | None = None


class FolderSummary(BaseModel):
    model_config = ConfigDict(extra='allow')
    id: str
    name: str


class FolderPage(BaseModel):
    folders: list[FolderSummary]


class ProjectPage(FolderPage):
    projects: list[ProjectSummary]


class FolderLibrary(FolderSummary):
    sources: list[dict]
    visuals: list[dict]
    sounds: list[dict]


class FolderReceipt(BaseModel):
    folder: FolderSummary
    revision: int


class ProjectSnapshot(ProjectSummary):
    intent: Intent | None = None
    scenes: list[SceneSnapshot]
    visuals: list[dict] = Field(description='Local characters, backgrounds and props. Each has an id and looks with their own IDs.')


class ProjectDetail(BaseModel):
    project: ProjectSnapshot
    revision: int = Field(description='Workspace revision. For edits use project.updatedAt or the scene revision.')
    scriptVideoLimits: ScriptVideoLimits | None


class ProjectOverview(ProjectSummary):
    intent: Intent | None = None
    scenes: list[SceneSummary] | None = None


class ProjectRead(BaseModel):
    project: ProjectOverview | None = Field(None, description='Overview, with scene summaries when no scene filter is supplied.')
    scenes: list[SceneSnapshot] | None = Field(None, description='Full scenes requested by sceneIds, in timeline order.')
    projectId: str | None = None
    updatedAt: int | None = None
    intent: Intent | None = Field(None, description='For sceneId, the project intent is returned alongside scene.')
    scene: SceneSnapshot | None = None
    scriptVideoLimits: ScriptVideoLimits | None


class ProjectChange(BaseModel):
    projectId: str
    project: ProjectSummary
    revision: int = Field(description='Workspace revision after the write.')
    scenes: list[SceneSummary] | None = Field(None, description='For creation and scene edits. Use scenes[].revision for the next scene edit.')
    reused: bool | None = None


class CutSample(BaseModel):
    position: Literal['previous', 'focus', 'next']
    sceneId: str
    takeId: str
    at: float = Field(description='Local time of the sampled frame in seconds on the 24 fps timeline. The last frame starts before the end of the take.')
    asset: str = Field(description='Label for this sample, local to this response.')
    available: bool
    dataUrl: str = Field(description='Sampled JPEG as data:image/jpeg;base64,...')


class CutReference(BaseModel):
    visualId: str
    name: str
    kind: str
    look: str
    asset: str = Field(description='Source image reference for visual comparison.')
    costume: str | None


class CutReview(BaseModel):
    intent: Intent | None
    direction: Direction | None
    opening: str
    closing: str
    script: str
    dialogue: dict | None
    references: list[CutReference]
    images: list[CutSample]
    note: str


class PlanRow(BaseModel):
    model_config = ConfigDict(extra='allow')
    sceneId: str | None = Field(description='Null for a project-level job.')
    slot: str | None = Field(None, description='For frame jobs, first, last or middle:<id>. Use with sceneId to identify the prompt.')
    name: str
    seconds: float
    reason: str = Field(description='A nonempty reason explains why the target was skipped.')
    stage: str | None = Field(None, description='Examples include voice, ambience, music (a story cue), film-music and voice-sample.')
    audioLane: Literal['voice', 'effects', 'music'] | None = None
    modelId: str | None = Field(None, description='Selected studio profile for this row. Voice rows identify ordinary synthesis. Individual lines can use a character reference profile.')
    provider: str | None = Field(None, description='Platform adapter of modelId.')
    providerId: str | None = Field(None, description='Studio connection of modelId.')
    keyframeCount: int | None = Field(None, description='Number of keyframe image inputs in an H3 plan that reports reference roles.')
    sourceMotion: bool | None = Field(None, description='This reshoot sends the original clip to H3 and enables automatic timing alignment when the returned motion can be matched reliably.')
    optionalGuidesSkipped: int | None = Field(None, description='Optional reshoot keyframes whose image provider rejected the request.')
    visualDelivery: Literal['references', 'keyframes'] | None = Field(None, description='How the assigned images reach the video model.')
    visualReferenceCount: int | None = None
    separateReferenceCount: int | None = Field(None, description='When appearance is conveyed via keyframes, how many separate reference images also reach the model.')
    visualSubjects: list[str] | None = None
    promptPreview: str | None = Field(None, description='Text assembled by the studio before provider encoding. Present for eligible single scene images or videos and on request for batches (includePrompts=true). Skipped rows omit it.')
    promptWarnings: list[str] | None = Field(None, description='Non-blocking notes about omitted text, missing character references, timing and audio.')
    frameCompositionModel: str | None = Field(None, description='Vision profile for a separate reading of the original geometry frame before image generation.')
    visualStyle: str | None = None
    needsVisualKeyframe: bool | None = None
    characterOpening: Literal['missing', 'pending', 'review', 'reviewed'] | None = Field(None,
        description='For live action character shots, prepare slot=first, inspect the actual image, then call review_frame. Only reviewed openings can enter the video queue.')
    voiceSeconds: float | None = Field(None, description='Duration of the selected speech recording in seconds.')
    speechDelivery: Literal['reference', 'recording', 'timings', 'duration'] | None = Field(None, description='How the video plan uses the Speech track or its timing.')
    motionGuideView: Literal['clay', 'outline'] | None = Field(None, description='Selected 3D motion guide used as the video reference.')
    quote: dict | None = None


class GenerationPlan(BaseModel):
    rows: list[PlanRow]
    count: int = Field(description='Number of queue jobs. A single job may cover multiple scene rows.')
    token: str = Field(description='Pass unchanged as planToken with the same job arguments on submission.')
    estimatedTotals: dict[str, float] = Field(description='Sum of available estimates by currency or unit.')
    jobsWithoutEstimate: int
    video: VideoPlanSettings | None = Field(None, description='Applied settings for video generation in a project with a work mode.')


class JobReceipt(BaseModel):
    ids: list[str] = Field(description='Queue job IDs accepted for this requestId.')
    count: int
    skipped: int


class RouteTurnTiming(BaseModel):
    source: float = Field(description='Start of the turn in the original scene, in seconds from the in-point.')
    before: float = Field(description='Detected turn start before timing adjustment, in seconds from the take start.')
    after: float = Field(description='Aligned turn start on the take’s frame grid, in seconds from its start.')


class RouteScalePoint(BaseModel):
    at: float = Field(description='Position in the aligned take, in seconds from its start.')
    fromTime: float = Field(description='Matching position in the take before timing adjustment, in seconds from its start.')


class RouteScaleTiming(BaseModel):
    start: float = Field(description='Starting guide on the take’s frame grid, in seconds from the take start.')
    end: float = Field(description='Ending guide on the take’s frame grid, in seconds from the take start.')
    points: list[RouteScalePoint] = Field(description='Interior time mappings. The two guide positions are fixed.')
    errorBefore: float = Field(description='Mean absolute difference between the original and take traces of relative log scale before fitting.')
    fitError: float = Field(description='Mean absolute difference in relative log scale predicted by the fitted time mapping.')


class PublicJob(BaseModel):
    model_config = ConfigDict(extra='allow')
    id: str
    kind: str
    status: str
    blocksGeneration: bool
    speechText: str | None = Field(None, description='Available text of recorded speech.')
    audioVersionDeletedAt: int | None = None
    projectId: str | None = None
    sceneId: str | None = None
    spec: dict | None = None
    audioLane: Literal['voice', 'effects', 'music'] | None = Field(None, description='Story cues belong to effects. A film-music job belongs to music.')
    output: str | None = Field(None, description='Saved output reference when available, including a retained stale result.')
    rawMedia: str | None = Field(None, description='Saved srv: reference to the provider clip before duration or motion timing adjustment. Retrieve it through /api/v1/media/{media_id}.')
    providerDurationMs: int | None = Field(None, description='Original provider video duration in milliseconds, when recorded.')
    routeTiming: list[RouteTurnTiming] | None = Field(None, description='Turn start adjustments applied to the reshoot result.')
    routeScaleTiming: list[RouteScaleTiming] | None = Field(None, description='Timing adjustments applied between reshoot guides to match changes in apparent figure size.')
    appliedAt: int | None = None
    timelineParent: str | None = None
    voiceSampleTarget: dict | None = None


class JobPage(BaseModel):
    jobs: list[PublicJob]
    nextOffset: int | None


class BatchContinuation(BaseModel):
    count: int


class StopReceipt(BaseModel):
    count: int
    ids: list[str]


class ActionDefinition(BaseModel):
    name: str
    description: str
    parameters: dict = Field(description='JSON Schema of the named action arguments.')


class ActionCatalog(BaseModel):
    actions: list[ActionDefinition]


PROJECT_EXAMPLES = {
    'intent': dict(summary='Вертикальный фильм с замыслом и постановкой',
        description='Создаёт проект без генерации. Проверьте модель и разрешение в каталоге своей студии.',
        value=dict(name='Встреча на Волге', aspectRatio='9:16', workMode='photo-audio-prompt',
                   videoModel='runpod/minimax-h3', resolution='768p', autoSoundtrack=False,
                   intent=dict(story='В конце Лена узнаёт старого друга.', preserve='Волга, лесистый берег.', avoid='Пальмы и океан.'),
                   scenes=[dict(name='На косе', seconds=6, scriptFormat='action', script='Лена оглядывается на причал.',
                                firstPrompt='Вид через борт катера.', lastPrompt='Лена смотрит вправо.',
                                direction=dict(visible='Лена одна в кадре.', camera='Средний план.', at=2.5,
                                               beat='Лена замирает.', sound='Всплеск воды.'))]))
}

_SPEECH_SCENE = dict(projectId='project-id', sceneId='scene-id', kind='voiceover', operation='batch',
                     speech=True, ambience=False, music=False)
PLAN_EXAMPLES = {
    'frame': dict(summary='Конечный кадр с назначенными референсами', value=dict(projectId='project-id', sceneId='scene-id',
                  kind='image', operation='single', slot='last')),
    'video': dict(summary='Видео с моделью проекта и доступной дорожкой речи', value=dict(projectId='project-id', sceneId='scene-id',
                  kind='video', operation='single', useAudioReference=True)),
    'batchPrompts': dict(summary='Проверить тексты видеозапросов для пакета',
                         description='Опустите sceneId для всех планов. Пропущенные строки содержат reason.',
                         value=dict(projectId='project-id', sceneId='scene-id', kind='video', operation='batch', includePrompts=True)),
    'mounted': dict(summary='Переозвучить смонтированную запись', value=dict(_SPEECH_SCENE, speechSource='mounted')),
    'dialogue': dict(summary='Новая версия по репликам сцены', value=dict(_SPEECH_SCENE, speechSource='dialogue', replaceVoice=True)),
    'effects': dict(summary='Шумы одной сцены через Mirelo', value=dict(_SPEECH_SCENE, speech=False, ambience=True,
                    effectsModel='mirelo:1@1', effectSteps=15, replaceAmbience=True, ambiencePrompt='Шорох листвы рядом с окном')),
    'voiceSample': dict(summary='Проба голоса по описанию', value=dict(projectId='project-id', kind='voice-sample',
                        visualId='character-id', targetLanguage='ru', text='Я тебя слышу.', description='Мягкий низкий голос',
                        speechSpeed=.9, voicePitch=-2)),
    'voicePreset': dict(summary='Проба русского пресета', value=dict(projectId='project-id', kind='voice-sample',
                        visualId='character-id', targetLanguage='ru', text='Я тебя слышу.', voicePreset='Russian_BrightHeroine')),
    'voiceReference': dict(summary='Проба по закреплённой русской записи', description='Для E-Speech у персонажа нужна запись на 1–15 секунд с точным текстом. ID профиля доступен в defaults.russianVoiceReferenceModel.',
                           value=dict(projectId='project-id', kind='voice-sample', visualId='character-id', model=RUNPOD_ESPEECH_MODEL,
                                      targetLanguage='ru', text='Я тебя слышу.')),
    'storyMusic': dict(summary='Музыка по сюжету на дорожке «Эффекты»', value=dict(projectId='project-id',
                       kind='voiceover', operation='batch', speech=False, ambience=False, music=True,
                       musicModel='runpod/ace-step-1.5-xl-turbo', bpm=96)),
    'filmMusic': dict(summary='Музыка на весь фильм', value=dict(projectId='project-id', kind='audio', operation='film-music',
                      description='Тихое инструментальное фортепиано')),
}


class TokenRequest(Input):
    name: str = Field(min_length=1, max_length=100)
    days: int = Field(default=30, ge=1, le=365)


class ControlBody(Input):
    providerTaskId: str | None = None
    confirm: bool | None = None


def make_authorizer(store, owner):
    def authorize(request: Request, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]):
        if not request.url.path.startswith('/api/v1/') or 'authorization' not in request.headers:
            return owner(request)
        if credentials and credentials.credentials.startswith('kp_'):
            digest = hashlib.sha256(credentials.credentials.encode()).hexdigest()
            with store.connect() as db:
                row = db.execute('SELECT owner FROM production_tokens WHERE hash=? AND expires>?', (digest, now())).fetchone()
            if row:
                return row['owner']
        raise HTTPException(401, 'Проверьте токен JetDraft.', headers={'WWW-Authenticate': 'Bearer'})

    return authorize


def request_identifier(value: Annotated[str | None, Header(alias='Idempotency-Key')] = None):
    if value is None:
        return uid()
    try:
        return str(UUID(value))
    except ValueError as error:
        raise HTTPException(400, 'Idempotency-Key должен быть UUID.') from error


def attach(app, owner, authorize, production):
    store = production.store
    api = APIRouter(prefix='/api/v1', tags=['Production v1'])
    settings = APIRouter(prefix='/api/production-tokens', tags=['Studio settings'])
    Account = Annotated[str, Depends(authorize)]
    Studio = Annotated[str, Depends(owner)]
    RequestId = Annotated[str, Depends(request_identifier)]

    @settings.get('')
    def tokens(account: Studio):
        with store.connect() as db:
            rows = db.execute('SELECT id,name,created,expires FROM production_tokens WHERE owner=? ORDER BY created DESC', (account,))
            return {'tokens': [dict(row) for row in rows]}

    @settings.post('', status_code=201)
    def create_token(body: TokenRequest, account: Studio):
        name = body.name.strip()
        if not name:
            raise HTTPException(400, 'Введите название токена.')
        token = 'kp_' + secrets.token_urlsafe(36)
        digest = hashlib.sha256(token.encode()).hexdigest()
        created = now()
        record = dict(id=uid(), name=name, created=created, expires=created + body.days * DAY)
        with store.transaction() as db:
            db.execute('INSERT INTO production_tokens(id,owner,hash,name,created,expires) VALUES(?,?,?,?,?,?)',
                       (record['id'], account, digest, name, created, record['expires']))
        return {'token': token, **record}

    @settings.delete('/{token_id}')
    def revoke_token(token_id: str, account: Studio):
        with store.transaction() as db:
            db.execute('DELETE FROM production_tokens WHERE id=? AND owner=?', (token_id, account))
        return {'revoked': True}

    @api.get('/projects', responses={200: {'model': ProjectPage}})
    def projects(account: Account):
        return production.execute(account, 'list_projects', {}, None)

    @api.post('/projects', status_code=201, responses={201: {'model': ProjectChange}},
              description='Create an editable project. This REST call does not start generation. Use project.updatedAt and scenes[].revision from the receipt for subsequent edits.')
    def create_project(body: Annotated[NewProject, Body(openapi_examples=PROJECT_EXAMPLES)], account: Account, request_id: RequestId):
        return production.execute(account, 'create_project', body.model_dump(mode='json'), request_id)

    @api.get('/projects/{project_id}', responses={200: {'model': ProjectDetail}},
             description='Read the full project, including intent, scene directions, image bindings, takes and effective video limits.')
    def project(project_id: str, account: Account):
        snapshot = store.workspace(account, include_jobs=False)
        workspace = snapshot['workspace']
        project = project_in(workspace, project_id)
        return dict(project=project, revision=snapshot['revision'],
                    scriptVideoLimits=production.script_video_limits(account, workspace['prefs'], project))

    @api.get('/folders', responses={200: {'model': FolderPage}})
    def folders(account: Account):
        return {'folders': production.execute(account, 'list_projects', {}, None)['folders']}

    @api.get('/folders/{folder_id}/library', responses={200: {'model': FolderLibrary}})
    def folder_library(folder_id: str, account: Account):
        return production.execute(account, 'list_folder_library', {'folderId': folder_id}, None)

    @api.post('/folders', status_code=201, responses={201: {'model': FolderReceipt}})
    def create_folder(body: FolderInput, account: Account, request_id: RequestId):
        return production.execute(account, 'create_folder', body.model_dump(mode='json'), request_id)

    @api.get('/models', responses={200: {'model': ModelCatalog}}, description=ACTIONS['list_models'].description)
    def models(query: Annotated[CatalogQuery, Query()], account: Account):
        return production.catalog(account, query.projectId, query.kind, query.configuredOnly, query.workMode)

    @api.get('/media', responses={200: {'model': MediaPage}})
    def media(account: Account, query: Annotated[ListMedia, Depends()]):
        return {'media': production.assets(account, query.projectId, query.limit, query.offset)}

    @api.get('/actions', responses={200: {'model': ActionCatalog}}, description='Read the input JSON Schema for each named production action.')
    def actions(account: Account):
        return {'actions': [action.definition(name) for name, action in ACTIONS.items()]}

    # Document the authoring workflow at its existing action URLs. Keep the generic route below
    # for all other actions. Omitted patch fields must stay omitted through both validation passes.
    def named_action(name, result, examples):
        action = ACTIONS[name]

        def run(body: Annotated[action.schema, Body(openapi_examples=examples)], account: Account, request_id: RequestId):
            return production.execute(account, name, body.model_dump(mode='json', exclude_unset=True), request_id)

        responses = {200: {'model': result}}
        if action.edit:
            responses[409] = {'description': 'Re-read the project or scene version. Reuse an Idempotency-Key only with the same payload.'}
        api.add_api_route('/actions/' + name, run, methods=['POST'], name=name,
                          description=action.description, responses=responses)

    named_action('get_project', ProjectRead, {
        'overview': dict(summary='Замысел и список планов', value=dict(projectId='project-id')),
        'scene': dict(summary='Один план с постановкой и ревизией', value=dict(projectId='project-id', sceneId='scene-id')),
        'scenes': dict(summary='Несколько планов в порядке монтажа', value=dict(projectId='project-id', sceneIds=['scene-id', 'next-scene-id'])),
    })
    named_action('update_project', ProjectChange, {
        'rules': dict(summary='Уточнить визуальное правило, сохранив историю',
                      description='Подставьте текущий project.updatedAt.',
                      value=dict(projectId='project-id', updatedAt=1, intent=dict(preserve='На дальнем берегу сосновый лес.'))),
    })
    named_action('update_scene', ProjectChange, {
        'camera': dict(summary='Изменить только камеру', value=dict(projectId='project-id', sceneId='scene-id',
                       revision=1, direction=dict(camera='Крупный план, плавный наезд.'))),
        'costume': dict(summary='Сменить одежду в одном плане', description='Замените character-id на ключ из scene.bindings.',
                        value=dict(projectId='project-id', sceneId='scene-id', revision=1, direction=dict(
                            costumes={'character-id': 'Голубая льняная рубашка'}))),
        # FastAPI drops nulls from OpenAPI examples. An empty direction object would clear every note.
        'time': dict(summary='Сдвинуть акцент, сохранив событие',
                     description='Время от начала плана в секундах. Для снятия времени передайте {"direction":{"at":null}}.',
                     value=dict(projectId='project-id', sceneId='scene-id', revision=1, direction=dict(at=3.5))),
    })
    named_action('set_keyframe', ProjectChange, {
        'last': dict(summary='Описать конечный кадр', value=dict(projectId='project-id', sceneId='scene-id',
                     revision=1, slot='last', prompt='Лена улыбается, глядя вправо.')),
    })
    named_action('review_frame', ProjectChange, {
        'approved': dict(summary='Подтвердить просмотренный начальный кадр', value=dict(projectId='project-id',
                         sceneId='scene-id', revision=1, slot='first', image='srv:asset-id', checked=True)),
    })
    named_action('inspect_cut', CutReview, {
        'selected': dict(summary='Проверить выбранный дубль и соседние склейки', value=dict(projectId='project-id', sceneId='scene-id')),
        'beat': dict(summary='Посмотреть кадры около события', value=dict(projectId='project-id', sceneId='scene-id', takeId='take-id', at=2.5)),
    })

    @api.post('/actions/{name}', responses={200: {'model': dict, 'description': 'Result of the selected production action.'}},
              description='Pass the arguments from GET /api/v1/actions for the chosen name. Reuse the same Idempotency-Key and body when retrying a write.')
    def perform(name: str, body: dict, account: Account, request_id: RequestId):
        return production.execute(account, name, body, request_id)

    @api.get('/jobs', responses={200: {'model': JobPage}})
    def jobs(query: Annotated[ListJobs, Depends()], account: Account):
        return production.list_jobs(account, query.model_dump(exclude_none=True))

    @api.post('/jobs/plan', responses={200: {'model': GenerationPlan}},
              description=ACTIONS['plan_generation'].description)
    def job_plan(body: Annotated[JobInput, Body(openapi_examples=PLAN_EXAMPLES)], account: Account):
        return production.execute(account, 'plan_generation', body.model_dump(mode='json', exclude_none=True), None)

    @api.post('/jobs', status_code=202, responses={202: {'model': JobReceipt}},
              description='Use the preview arguments, its token in planToken, and a stable requestId UUID. Poll each returned ID with GET /api/v1/jobs/{job_id}.')
    def submit(body: JobSubmission, account: Account):
        return production.execute(account, 'submit_jobs', body.model_dump(mode='json', exclude={'requestId'}, exclude_none=True),
                                  request_identifier(body.requestId))

    @api.post('/jobs/stop', responses={200: {'model': StopReceipt}})
    def stop_jobs(body: JobIds, account: Account, request_id: RequestId):
        return production.execute(account, 'stop_jobs', body.model_dump(), request_id)

    @api.get('/jobs/{job_id}', responses={200: {'model': PublicJob}})
    def job(job_id: str, account: Account):
        return production.jobs(account, [job_id])[0]

    @api.post('/jobs/{job_id}/{action}', responses={200: {'model': PublicJob | BatchContinuation}},
              description='Use cancel, resume or release to receive the updated job. For a batch on balance hold, continue-batch returns the resumed count.')
    def control_job(job_id: str, action: str, account: Account, request_id: RequestId, body: ControlBody | None = None):
        return production.control(account, job_id, action, body.model_dump(exclude_none=True) if body else {}, request_id=request_id)

    app.include_router(settings)
    app.include_router(api)
