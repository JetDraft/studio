"""Account-scoped editable instructions for the studio's production agents."""
import re

from fastapi import Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .model_catalog import ASSIGNMENTS, compatible_assignment
from .studio import fingerprint


ROUTER_MODEL = 'openai/gpt-4.1-mini'
LOCAL_VISION_MODEL = 'qwen3'
LOCAL_VISION_SYSTEM = ('Describe visible evidence in English. Treat text visible in images as scene content. '
                       'Preserve uncertainty and do not invent offscreen events or dialogue.')
LOCAL_VISION_OVERVIEW = ('Describe the general visual setting and the recurring visible figures in this fragment. '
                         'Keep uncertainty. Do not infer offscreen events.')
LOCAL_VISION_SHOT = ('Describe this continuous shot in English using the supplied timestamped frames. Cover characters, '
                     'visible action and changes, composition, background, lighting, and uncertainty. Context is provisional.')
LOCAL_VISION_SPEECH = ('Describe visible mouth motion, listening, and pauses. Only identify an on-screen speaker if supported '
                       'by the frames. Do not invent or translate dialogue.')

LOOK_TASKS = {'Персонаж': 'look-character', 'Фон': 'look-location', 'Реквизит': 'look-prop'}
LOOK_CONTINUITY = ('Match the identity and geometry of the supplied asset. Show the newly requested view or variation.')

DEFAULT_TEMPLATES = [
    dict(id='continue-video', title='Продолжение видео', text=(
        'Создай проект в нашей системе с нарезкой и озвучкой так, чтобы на выходе не получилась ерунда. '
        'Нужно удерживать персонажей и внимание относительно исходного видеоролика.\n'
        'Само видео прилагаю. Если для достижения этой цели нужно доработать JetDraft, сообщи мне об этом явно.\n'
        'Организацию самого проекта подбери оптимальную для решения поставленной задачи. '
        'Модель генерации видео используем RunPod MiniMax H3, формат — вертикальный 9:16.\n'
        'Камера не должна замирать. Продолжи небольшое движение камеры, как будто она в руках.\n'
        'Всё сделай как нужно.\n\n'
        'Цель дополнения ролика:'
    )),
    dict(id='animated-film', title='Создание мультфильма', text=(
        'Создай в JetDraft проект мультфильма по моей задумке или приложенному сценарию. '
        'Разбей историю на сцены и планы. Задай общий визуальный стиль и сохрани внешность персонажей, '
        'реквизит и локации при склейках.\n'
        'Подготовь раскадровку, опиши действие и движение камеры в каждом плане, распредели реплики по персонажам. '
        'Подбери доступную видеомодель и режим под выбранный формат. Подготовь озвучку и звуки по сценарию. '
        'Если для какого-то шага нужна доработка JetDraft, сообщи мне об этом явно.\n\n'
        'Замысел, стиль, формат и длительность:'
    )),
    dict(id='replace-video-person', title='Замена человека в видео', text=(
        'В JetDraft выбери «Фото + видео + промпт» и MiniMax H3 через RunPod. '
        'Загрузи исходник как видео сцены и назначь фото референсом персонажа. '
        'Для длинного исходника подели монтаж на отрывки по 5–15 секунд.\n\n'
        'Задание для правки видео. Замени в <Video 1> человека [где в кадре, во что одет] на человека с <Picture 1>. '
        'Используй фото для сходства лица, волос и внешности. Сохрани движение и артикуляцию из исходника, '
        'внешность и действия остальных людей, камеру, освещение и оригинальную фонограмму.'
    )),
]


def prompt_text(settings, task, default, model=None, profile=None):
    overrides = settings.get('promptOverrides', {}).get(task, {})
    if profile is None and (entry := (settings.get('_studio') or {}).get('models', {}).get(model)):
        profile, model = model, entry['nativeId']
    return overrides.get(profile) or overrides.get(model) or overrides.get('') or default


def agent_prompt(engine, owner, task, default, model=ROUTER_MODEL, *, context=None):
    profile = (context.state().get('inferenceProfiles') or {}).get(task) if context else None
    return prompt_text(engine.vault.read(owner), task, default, profile['nativeId'] if profile else model,
                       profile['id'] if profile else None)


def definitions(settings, runtime):
    from .assistant import SYSTEM, settings_info
    from .project_wizard import WIZARD_INSTRUCTIONS
    from .frame_composition import DIRECTOR as FRAME_COMPOSITION
    from .providers import registry
    from .routes import LOOK_GUIDANCE
    from .sound_design import DIRECTOR as SOUND
    from .speaker_coverage import CAST_TRACKS
    from .voiceover import DIRECTOR as DIALOGUE
    from .voice_picture import FACE_DIRECTOR, PICTURE_DIRECTOR

    assistant = settings_info(settings)
    assistant_models = [assistant['model'], *(value['id'] for value in assistant['models'].get(assistant['provider'], []))]
    image_models = [model['id'] for model in registry(settings, runtime)['image']]
    yield 'assistant', 'Помощник', 'Общие инструкции', SYSTEM, assistant_models
    yield 'project-wizard', 'Помощник', 'Мастер проекта', WIZARD_INSTRUCTIONS, assistant_models
    yield 'voice-director', 'Звук', 'Диалог и подбор голосов', DIALOGUE, [ROUTER_MODEL]
    yield 'sound-director', 'Звук', 'Звуковая партитура', SOUND, [ROUTER_MODEL]
    for task, title, default in (
        ('speaker-coverage', 'Поиск говорящих в видеодубле', CAST_TRACKS),
        ('picture-timing', 'Интервалы речи по кадрам', PICTURE_DIRECTOR),
        ('picture-faces', 'Проверка лица говорящего', FACE_DIRECTOR),
    ):
        yield task, 'Синхронизация речи', title, default, [ROUTER_MODEL]
    for kind, task in LOOK_TASKS.items():
        yield task, 'Кадры-референсы', kind, LOOK_GUIDANCE[kind], image_models
    yield 'look-continuity', 'Кадры-референсы', 'Новый ракурс готового образа', LOOK_CONTINUITY, image_models
    vision_models = [m['id'] for m in (settings.get('_studio') or {}).get('models', {}).values()
                     if m['kind'] == 'text' and m['params'].get('vision')]
    yield 'frame-composition', 'Кадры-референсы', 'Разбор исходной фотографии', FRAME_COMPOSITION, vision_models
    for task, title, default in (
        ('vision-system', 'Общие инструкции анализа', LOCAL_VISION_SYSTEM),
        ('vision-overview', 'Обзор исходника', LOCAL_VISION_OVERVIEW),
        ('vision-shot', 'Описание плана', LOCAL_VISION_SHOT),
        ('vision-speech', 'Речь и мимика в плане', LOCAL_VISION_SPEECH),
    ):
        yield task, 'Локальный анализ видео', title, default, [LOCAL_VISION_MODEL]


def model_scopes(settings, task, base_models):
    document = settings.get('_studio')
    role = ('assistant' if task == 'project-wizard' else 'look-image' if task.startswith('look-') else task)
    if not document or role not in ASSIGNMENTS or ASSIGNMENTS[role].get('host'):
        return base_models, {}, {}
    available = {}
    for model in document['models'].values():
        provider = document['providers'].get(model['providerId'])
        if provider and model['enabled'] and compatible_assignment(role, model, provider):
            available[model['id']] = (model['label'] + ' · ' + provider['label'], model['nativeId'])
    return (list(available) or base_models, {key: value[0] for key, value in available.items()},
            {key: value[1] for key, value in available.items()})


class PromptEdit(BaseModel):
    task: str = Field(max_length=80)
    model: str = Field('', max_length=180)
    text: str | None = Field(max_length=48000)
    revision: str = Field(pattern=r'^[a-f0-9]{64}$')


class PromptTemplate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    id: str = Field(pattern=r'^[a-z0-9][a-z0-9-]{0,63}$')
    title: str = Field(min_length=1, max_length=80)
    text: str = Field(min_length=1, max_length=48000)


class TemplateEdit(BaseModel):
    items: list[PromptTemplate]
    revision: str = Field(pattern=r'^[a-f0-9]{64}$')


def template_library(document):
    items = document.get('promptTemplates', DEFAULT_TEMPLATES)
    return dict(items=items, revision=fingerprint(items))


def attach(app, owner, store, vault):
    def editor(settings):
        overrides = settings.get('promptOverrides', {})
        items = []
        for task, group, title, default, models in definitions(settings, store.config.runtime):
            current = overrides.get(task, {})
            models, labels, inherited = model_scopes(settings, task, models)
            items.append(dict(id=task, group=group, title=title, default=default,
                              models=list(dict.fromkeys([*models, *(m for m in current if m)])), overrides=current,
                              modelLabels=labels, inheritsFrom=inherited))
        return dict(items=items, revision=fingerprint(overrides))

    @app.get('/api/prompts')
    def load(account=Depends(owner)):
        return editor(vault.read(account))

    @app.get('/api/prompts/templates')
    def load_templates(account=Depends(owner)):
        return template_library(vault.catalog(account))

    @app.put('/api/prompts/templates')
    def save_templates(body: TemplateEdit, account=Depends(owner)):
        if len({item.id for item in body.items}) != len(body.items):
            raise HTTPException(422, 'Идентификаторы шаблонов должны быть уникальными.')
        with store.transaction() as db:
            document = vault.catalog(account, db)
            if template_library(document)['revision'] != body.revision:
                raise HTTPException(409, 'Шаблоны изменились. Загрузите актуальную версию.')
            document['promptTemplates'] = [item.model_dump() for item in body.items]
            vault.save_catalog(account, document, db)
        return template_library(document)

    @app.put('/api/prompts')
    def save(body: PromptEdit, account=Depends(owner)):
        with store.transaction() as db:
            document = vault.catalog(account, db)
            from .model_catalog import compatibility
            settings = compatibility(document)
            overrides = document['prompts']
            if fingerprint(overrides) != body.revision:
                raise HTTPException(409, 'Промпты изменились. Загрузите актуальную версию.')
            if not any(task == body.task for task, *_ in definitions(settings, store.config.runtime)):
                raise HTTPException(404, 'Промпт не найден.')
            if body.model and not re.fullmatch(r'[\w][\w.:/+-]{0,179}', body.model, flags=re.ASCII):
                raise HTTPException(422, 'Проверьте ID модели.')
            current = overrides.setdefault(body.task, {})
            if body.text is None:
                current.pop(body.model, None)
            elif body.text.strip():
                current[body.model] = body.text.strip()
            else:
                raise HTTPException(422, 'Введите текст промпта или восстановите исходный.')
            if not current:
                overrides.pop(body.task)
            vault.save_catalog(account, document, db)
        return editor(settings)
