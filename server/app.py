import asyncio
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import time
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from .assistant import PROVIDERS as ASSISTANT_PROVIDERS, attach as attach_assistant, effort_options, settings_info
from .assistant_files import DOCUMENT_BYTES, DOCUMENT_TYPES, IMAGE_TYPES, read_document
from .config import Config
from .speech_languages import LANGUAGES
from .media import Media, inspect
from .model_catalog import (DEFAULT_FIELDS, LEGACY_KEYS, apply_legacy, balance_groups, balance_row,
                            compatibility as vault_compatibility, model_enabled, role_id, runtime_models)
from .source_frames import SourceFrames
from .project_files import delete_project, deletion_plan, drain_cleanup
from .production import Production, audio_model_catalog
from .production_api import attach as attach_production, make_authorizer
from .production_views import (DeletionPreview, DeletionReceipt, FrameIndex, UnchangedWorkspace, UploadedAsset,
                               Waveform, WorkspaceView, file_responses)
from .project_wizard import attach as attach_project_wizard
from .prompts import attach as attach_prompts
from .providers import Providers, quote, registry, remote_cancel_target, validate_request
from .store import (Store, abandon_submission, can_recheck_sync, now, pending_frame_reader, provider_cancel_pending, provider_result_received,
                    public_job, rejected_video_result, rejected_voice_description, unconfirmed_submission)
from .studio import AUDIO_LANES, fingerprint, ref as media_ref
from .system_info import resources
from .voice_catalog import RUNWARE_VOICE_DESCRIPTION_ERROR
from .vault import Vault
from .worker import Worker

MEDIA_TYPES = {**IMAGE_TYPES, **DOCUMENT_TYPES,
               '.wav': 'audio/wav', '.mp3': 'audio/mpeg', '.ogg': 'audio/ogg', '.m4a': 'audio/mp4',
               '.mp4': 'video/mp4', '.webm': 'video/webm', '.mkv': 'video/x-matroska', '.mov': 'video/quicktime',
               '.json': 'application/json'}


def change_job(store, account, job_id, action, body, *, guard=None, request_id=None):
    config = store.config
    with store.transaction() as db:
        if guard:
            guard(db)
        if request_id:
            args = [body.get('providerTaskId'), body.get('confirm')] if action == 'release' else [body.get('providerTaskId')]
            digest = fingerprint(['control-job', job_id, action, *args])
            prior = db.execute('SELECT * FROM submissions WHERE id=?', (request_id,)).fetchone()
            if prior:
                if prior['owner'] != account or prior['signature'] != digest:
                    raise HTTPException(409, 'Ключ запроса уже использован.')
                return json.loads(prior['receipt'])
        row = store.job(job_id, account, db)
        job = row['value']
        if job['kind'] == 'assistant':
            raise HTTPException(404, 'Задание не найдено.')
        if action in ('release', 'resume') and provider_cancel_pending(job):
            raise HTTPException(409, 'Студия ещё ждёт ответа на отмену у провайдера.')
        if action == 'continue-batch':
            from .store import balance_queue
            config.require_automation()
            if job['status'] != 'queued' or job.get('phase') != 'balance-hold':
                raise HTTPException(409, 'Задание уже снято с паузы.')
            return {'count': balance_queue(db, account, job, resume=True)}
        if action == 'cancel':
            if job['status'] in ('queued', 'running', 'error'):
                job.update(status='cancelled', cancelledAt=now())
        elif action == 'release':
            if body.get('confirm') is not True or not unconfirmed_submission(job):
                raise HTTPException(409, 'Подтвердите, что результат прошлой отправки не нужен.')
            abandon_submission(job)
        elif action == 'resume':
            manual_import = config.manual_video_import and job['kind'] == 'analyze' and job.get('manualImport') is True
            if job['kind'] != 'export' and not manual_import:
                config.require_automation()
            if job.get('phase') == 'archived':
                raise HTTPException(410, 'Этот вид обработки больше недоступен.')
            if job['status'] not in ('error', 'cancelled'):
                raise HTTPException(409, 'Получение можно возобновить для остановленной задачи.')
            if job.get('submissionState') == 'abandoned':
                raise HTTPException(409, 'Отправка закрыта. Подготовьте новое задание в сцене.')
            if job.get('providerCancel') == 'confirmed':
                raise HTTPException(409, 'Задание отменено у провайдера. Запустите новое задание в сцене.')
            if rejected_video_result(job):
                raise HTTPException(409, 'Проверка отклонила полученное видео. Подготовьте новое задание в сцене.')
            if rejected_voice_description(job):
                raise HTTPException(409, RUNWARE_VOICE_DESCRIPTION_ERROR)
            if job.get('submissionState') == 'rejected' or (job.get('providerTerminalError') and not can_recheck_sync(job)):
                raise HTTPException(409, 'Провайдер отклонил исходный запрос. Подготовьте новое задание в сцене.')
            reader = pending_frame_reader(job)
            saved_reading = reader and (job.get('directorReply') or {}).get('step') == 'frame-composition'
            if reader and reader['adapter'] != 'fal' and job.get('submissionAttempted') and not saved_reading:
                raise HTTPException(409, 'Исход запроса автоописания неизвестен. Сверьте отправку у провайдера модели анализа.')
            if not reader and job['kind'] == 'image' and job.get('provider') == 'openai' and job.get('submissionAttempted'):
                raise HTTPException(409, 'OpenAI Images возвращает результат только в исходном ответе. Сверьте отправку в истории провайдера.')
            known_id = job.get('providerTaskId') or (job.get('runwareTaskUUID') if job.get('submissionAttempted') else None)
            remote = str(known_id or body.get('providerTaskId') or '')
            if remote:
                if len(remote) > 160 or not all(char.isalnum() or char in '-_' for char in remote):
                    raise HTTPException(400, 'Некорректный ID провайдера.')
                job.update(providerTaskId=remote, submissionState='completed' if provider_result_received(job) else 'accepted')
                job.pop('outputUrl', None)
            elif job.get('submissionAttempted') and not saved_reading:
                raise HTTPException(409, 'Укажите ID уже созданной задачи из истории провайдера. Исходный requestId сохранён.')
            job.pop('providerCancel', None)
            if job.get('phase') == 'balance-hold':
                job.update(phase='queued', progress='В очереди')
            job.update(status='queued', error=None)
        else:
            raise HTTPException(404, 'Неизвестное действие.')
        job['updatedAt'] = now()
        db.execute('UPDATE jobs SET state=?,document=? WHERE id=?', (job['status'], json.dumps(job, ensure_ascii=False), job_id))
        result = public_job(job)
        if request_id:
            db.execute('INSERT INTO submissions VALUES(?,?,?,?)', (request_id, account, digest, json.dumps(result, ensure_ascii=False)))
        return result


def cancel_active_jobs(store, account, body, *, guard=None, request_id=None):
    ids = body.get('jobIds') if isinstance(body, dict) else None
    if (not isinstance(ids, list) or not ids or
            any(not isinstance(identifier, str) or not 1 <= len(identifier) <= 160 for identifier in ids)):
        raise HTTPException(400, 'Выберите задания для остановки.')
    stopped = []
    with store.transaction() as db:
        if guard:
            guard(db)
        if request_id:
            digest = fingerprint(['stop-jobs', ids])
            prior = db.execute('SELECT * FROM submissions WHERE id=?', (request_id,)).fetchone()
            if prior:
                if prior['owner'] != account or prior['signature'] != digest:
                    raise HTTPException(409, 'Ключ запроса уже использован.')
                return [], json.loads(prior['receipt'])
        timestamp = now()
        for identifier in dict.fromkeys(ids):
            entry = db.execute("SELECT document FROM jobs WHERE id=? AND owner=? AND state IN ('queued','running')",
                               (identifier, account)).fetchone()
            if not entry:
                continue
            job = json.loads(entry['document'])
            if job['kind'] == 'assistant':
                continue
            job.pop('providerCancel', None)
            job.update(status='cancelled', cancelledAt=timestamp, updatedAt=timestamp)
            if unconfirmed_submission(job) and remote_cancel_target(job):
                job['providerCancel'] = 'pending'
            db.execute('UPDATE jobs SET state=?,document=? WHERE id=?',
                       ('cancelled', json.dumps(job, ensure_ascii=False), identifier))
            stopped.append(job)
        receipt = dict(count=len(stopped), ids=[job['id'] for job in stopped])
        if request_id:
            db.execute('INSERT INTO submissions VALUES(?,?,?,?)', (request_id, account, digest, json.dumps(receipt)))
    return stopped, receipt


def settle_remote_cancel(store, providers, account, stopped):
    outcome = providers.cancel_remote(account, stopped)
    with store.transaction() as db:
        entry = db.execute("SELECT document FROM jobs WHERE id=? AND owner=? AND state='cancelled'",
                           (stopped['id'], account)).fetchone()
        if not entry:
            return
        job = json.loads(entry['document'])
        if job.get('providerCancel') == 'pending' and job.get('cancelledAt') == stopped['cancelledAt']:
            job.update(providerCancel=outcome, updatedAt=now())
            db.execute('UPDATE jobs SET document=? WHERE id=?', (json.dumps(job, ensure_ascii=False), job['id']))


def create_app(config=None):
    config = config or Config()
    started = time.monotonic()
    store = Store(config)
    vault = Vault(store)
    media = Media(store, vault)
    frames = SourceFrames(media)
    providers = Providers(store, media, vault)
    control = partial(change_job, store)

    def stop_production_jobs(account, body, *, guard=None, request_id=None):
        stopped, receipt = cancel_active_jobs(store, account, body, guard=guard, request_id=request_id)
        for job in stopped:
            if job.get('providerCancel') == 'pending':
                settle_remote_cancel(store, providers, account, job)
        return receipt

    production = Production(store, media, vault, control, stop_production_jobs)
    worker = Worker(store, media, providers, vault, production)

    @asynccontextmanager
    async def lifespan(app):
        async def clean_files():
            while True:
                await asyncio.to_thread(drain_cleanup, store)
                await asyncio.sleep(30)
        cleanup = asyncio.create_task(clean_files())
        if config.worker:
            worker.start()
        try:
            yield
        finally:
            cleanup.cancel()
            await asyncio.gather(cleanup, return_exceptions=True)
            if config.worker:
                worker.stop()

    app = FastAPI(title='JetDraft', version='1.0.0', lifespan=lifespan)
    app.state.store, app.state.media, app.state.vault = store, media, vault

    @app.middleware('http')
    async def same_origin(request, call_next):
        if request.url.path.startswith('/api/'):
            if config.local and request.url.hostname not in ('127.0.0.1', 'localhost', '::1', 'testserver'):
                return JSONResponse({'detail': 'Недопустимый адрес сервера.'}, 403)
            origin = request.headers.get('origin')
            if request.method not in ('GET', 'HEAD', 'OPTIONS') and origin and origin.rstrip('/') != f'{request.url.scheme}://{request.headers.get("host")}':
                return JSONResponse({'detail': 'Запрос должен идти из студии.'}, 403)
        response = await call_next(request)
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'same-origin'
        if request.url.path.startswith('/api/'):
            # A project deletion can revoke a media URL, including partial responses.
            response.headers['Cache-Control'] = 'no-store'
        return response

    def owner(request: Request):
        token = request.cookies.get('jetdraft_session', '')
        digest = hashlib.sha256(token.encode()).hexdigest()
        with store.connect() as db:
            session = db.execute('SELECT owner FROM sessions WHERE hash=? AND expires>?', (digest, now())).fetchone()
        if not session:
            raise HTTPException(401, 'Войдите в студию.')
        return session['owner']

    authorize = make_authorizer(store, owner)

    session_flags = dict(local=config.local, manualOnly=config.manual_only, videoImport=config.video_import)

    def session_response(owner_id):
        token = secrets.token_urlsafe(48)
        with store.connect() as db:
            db.execute('DELETE FROM sessions WHERE expires<?', (now(),))
            db.execute('INSERT INTO sessions VALUES(?,?,?)', (hashlib.sha256(token.encode()).hexdigest(), owner_id, now() + 30 * 86400000))
        response = JSONResponse(dict(ok=True, **session_flags))
        response.set_cookie('jetdraft_session', token, httponly=True, samesite='strict', max_age=30 * 86400, secure=False)
        return response

    @app.get('/api/health')
    def health():
        return dict(ok=True, version=app.version, storage='sqlite', worker=config.worker, burnSubtitles=True, **session_flags)

    @app.post('/api/session')
    async def login(request: Request):
        body = await request.json()
        if 'password' not in body:
            try:
                owner(request)
                return dict(ok=True, **session_flags)
            except HTTPException:
                pass
        password = str(body.get('password', ''))
        if config.local and request.client.host in ('127.0.0.1', '::1', 'testclient'):
            return session_response('owner')
        with store.connect() as db:
            row = db.execute('SELECT * FROM owners WHERE id=?', ('owner',)).fetchone()
        value = hashlib.scrypt(password.encode(), salt=row['salt'].encode(), n=16384, r=8, p=1).hex()
        if not password or not hmac.compare_digest(value, row['password']):
            raise HTTPException(401, 'Неверный пароль.')
        return session_response('owner')

    @app.delete('/api/session')
    def logout(request: Request, owner_id=Depends(owner)):
        digest = hashlib.sha256(request.cookies.get('jetdraft_session', '').encode()).hexdigest()
        with store.connect() as db:
            db.execute('DELETE FROM sessions WHERE hash=?', (digest,))
        response = JSONResponse({'ok': True})
        response.delete_cookie('jetdraft_session')
        return response

    @app.get('/api/v1/workspace', tags=['Production v1'], responses={200: {'model': WorkspaceView | UnchangedWorkspace}},
             description='Read the full workspace. A matching since stamp returns only the unchanged stamp.')
    @app.get('/api/workspace', include_in_schema=False)
    def workspace(since: str | None = None, owner_id=Depends(authorize)):
        return store.snapshot(owner_id, since)

    @app.get('/api/v1/projects/{project_id}/deletion', tags=['Production v1'], responses={200: {'model': DeletionPreview}})
    @app.get('/api/projects/{project_id}/deletion', include_in_schema=False)
    def preview_deletion(project_id: str, owner_id=Depends(authorize)):
        with store.connect() as db:
            db.execute('BEGIN')
            return deletion_plan(store, db, owner_id, project_id)[0]

    @app.delete('/api/v1/projects/{project_id}', tags=['Production v1'], responses={200: {'model': DeletionReceipt}},
                description='Pass the token from the deletion preview in the JSON body after confirming deletion.')
    @app.delete('/api/projects/{project_id}', include_in_schema=False)
    def remove_project(project_id: str, body: dict, owner_id=Depends(authorize)):
        result = delete_project(store, owner_id, project_id, body.get('token'))
        frames.cached_index.cache_clear()
        return result

    @app.put('/api/v1/workspace', tags=['Production v1'], responses={200: {'model': WorkspaceView}},
             description='Supply the full workspace and its current revision. Use the scoped actions for project or scene edits.')
    @app.put('/api/workspace', include_in_schema=False)
    def save_workspace(body: dict, owner_id=Depends(authorize)):
        value = body.get('workspace')
        if not isinstance(value, dict):
            raise HTTPException(400, 'Передайте снимок студии в поле workspace.')
        from .studio import validate_workspace
        validate_workspace(value, owner_id, media)
        with store.transaction() as db:
            current = store.workspace(owner_id, db)
            if body.get('revision') != current['revision']:
                raise HTTPException(409, 'Проект изменился. Повторите сохранение с актуальной ревизией.')
            if {p['id'] for p in current['workspace']['projects']} - {p['id'] for p in value['projects']}:
                raise HTTPException(409, 'Удалите проект через подтверждение в разделе «Проекты».')
            known = {p['id'] for p in current['workspace']['projects']}
            for project in value['projects']:
                if project['id'] in known:
                    continue
                # A package uploads the same media under new asset IDs.
                from .motion_guide import previous_key, source_key
                for scene in project['scenes']:
                    guide = scene.get('motionGuide')
                    if guide and guide.pop('currentAtExport', False) is True:
                        guide.update(sourceKey=source_key(project, scene), previousShot=previous_key(project, scene))
            store.write_workspace(owner_id, value, db)
            scenes = {(p['id'], s['id']) for p in value['projects'] for s in p['scenes']}
            for row in db.execute("SELECT * FROM jobs WHERE owner=? AND state IN ('queued','running')", (owner_id,)):
                job = json.loads(row['document'])
                if job.get('sceneId') and (job['projectId'], job['sceneId']) not in scenes:
                    job.update(status='cancelled', error='Сцена удалена.')
                    db.execute('UPDATE jobs SET state=?,document=? WHERE id=?', ('cancelled', json.dumps(job, ensure_ascii=False), row['id']))
            return store.workspace(owner_id, db, public=True)

    @app.post('/api/v1/media', tags=['Production v1'], responses={200: {'model': UploadedAsset}})
    @app.post('/api/media', include_in_schema=False)
    async def upload(file: UploadFile, project: str | None = None, owner_id=Depends(authorize)):
        extension = Path(file.filename or 'file').suffix.lower()
        video_formats = ('.mp4', '.webm', '.mkv', '.mov')
        manual_formats = ('.jpg', '.jpeg', '.png', '.webp', '.wav', '.mp3', '.ogg', '.m4a')
        accepts_video = config.video_import and extension in video_formats
        if config.manual_only and not accepts_video and (extension not in manual_formats
                                                         or (file.content_type or '').lower().startswith('video/')):
            raise HTTPException(403, 'В ручном режиме можно загружать изображения и звук.')
        if extension not in MEDIA_TYPES:
            raise HTTPException(400, 'Формат файла не поддерживается.')
        document = extension in DOCUMENT_TYPES
        limit = DOCUMENT_BYTES if document else 8 * 1024 ** 3
        path = media.temporary(extension)
        total = 0
        try:
            with path.open('wb') as stream:
                while chunk := await file.read(1024 * 1024):
                    total += len(chunk)
                    if total > limit:
                        raise HTTPException(413, 'Документ больше 32 МБ.' if document else 'Файл больше 8 ГБ.')
                    stream.write(chunk)
            if not total:
                raise HTTPException(400, 'Файл пуст.')
            mime = MEDIA_TYPES[extension]
            metadata = {}
            if document:
                text = await run_in_threadpool(read_document, path)
                metadata = {'characters': len(text)}
            elif extension in IMAGE_TYPES:
                from PIL import Image
                try:
                    with Image.open(path) as image:
                        metadata = {'width': image.width, 'height': image.height}
                        image.verify()
                except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
                    raise HTTPException(400, 'Не удалось прочитать изображение. Проверьте файл.') from exc
            elif extension != '.json':
                metadata = inspect(path)
                if config.manual_only and not accepts_video and metadata['hasVideo']:
                    raise HTTPException(403, 'Загрузка фильмов отключена в ручном режиме.')
            ref = media.save(owner_id, path, file.filename, mime, metadata, project_id=project)
            asset_id = ref['assetId']
            return {'media': ref, 'reference': 'srv:' + asset_id, 'downloadPath': '/api/v1/media/' + asset_id, **metadata}
        except (ValueError, RuntimeError) as error:
            raise HTTPException(400, str(error))
        finally:
            path.unlink(missing_ok=True)

    def preview_reading(job, account, original):
        state = store.job(job, account)['value']
        if state.get('request', {}).get('geometrySource') != original or not state.get('frameComposition'):
            raise HTTPException(404, 'Для этого исходника нет автоматического описания.')
        return state['frameComposition'], state['request']

    @app.get('/api/frame-depth', include_in_schema=False)
    def frame_depth(source: str, details: bool = False, job: str | None = None, account=Depends(owner)):
        original = media_ref(source)
        if job:
            composition, request = preview_reading(job, account, original)
        picture = media.depth_picture(account, original, details=details)
        if job and request.get('geometryViewport'):
            from .frame_composition import fit_guide
            picture = fit_guide(picture, composition, request.get('aspectRatio'), False)
        return Response(picture, media_type='image/jpeg', headers={'Cache-Control': 'private, no-cache'})

    @app.get('/api/frame-objects', include_in_schema=False)
    def frame_objects(source: str, job: str | None = None, account=Depends(owner)):
        headers = {'Cache-Control': 'private, no-cache'}
        if job:
            from .frame_composition import fit_guide, subject_guide
            original = media_ref(source)
            composition, request = preview_reading(job, account, original)
            picture = subject_guide(media.path(account, original), composition)
            if request.get('geometryViewport'):
                picture = fit_guide(picture, composition, request.get('aspectRatio'), False)
            return Response(picture, media_type='image/jpeg', headers=headers)
        sheet = media.frame_objects(account, media_ref(source))
        return Response(sheet[0], media_type='image/jpeg', headers=headers) if sheet else Response(status_code=204, headers=headers)

    @app.get('/api/v1/media/{media_id}', tags=['Production v1'], response_class=FileResponse,
             responses=file_responses(*sorted(set(MEDIA_TYPES.values())), 'application/octet-stream'),
             description='Use the asset ID without the srv: prefix. The file retains its media type.')
    @app.get('/api/media/{media_id}', include_in_schema=False)
    def file(media_id: str, download: bool = False, owner_id=Depends(authorize)):
        row = media.record(owner_id, media_id)
        extension = Path(row['path']).suffix.lower()
        mime = row['mime'] if row['mime'] in MEDIA_TYPES.values() else MEDIA_TYPES.get(extension, 'application/octet-stream')
        filename = row['name'] if download or extension in DOCUMENT_TYPES else None
        return FileResponse(config.data / 'media' / row['path'], media_type=mime, filename=filename)

    @app.get('/api/v1/projects/{project_id}/scenes/{scene_id}/preview-film', tags=['Production v1'],
             response_class=FileResponse, responses=file_responses('video/mp4'))
    @app.get('/api/projects/{project_id}/scenes/{scene_id}/preview-film', include_in_schema=False)
    def preview_film(project_id: str, scene_id: str, takeId: str | None = None, account=Depends(authorize)):
        with store.reading_cache():
            project, scene = store.scene(account, project_id, scene_id)
            if takeId is not None:
                if not any(take['id'] == takeId for take in scene['takes']):
                    raise HTTPException(404, 'Видеодубль не найден.')
                scene = dict(scene, previewTakeId=takeId)
            return FileResponse(media.preview_film(account, project, scene), media_type='video/mp4')

    @app.get('/api/v1/projects/{project_id}/scenes/{scene_id}/takes/{take_id}/filmstrip', tags=['Production v1'],
             response_class=FileResponse, responses=file_responses('image/jpeg'),
             description='Read a JPEG contact strip. Accepted sample counts are 1, 2, 4, 8 and 16.')
    @app.get('/api/projects/{project_id}/scenes/{scene_id}/takes/{take_id}/filmstrip', include_in_schema=False)
    def take_strip(project_id: str, scene_id: str, take_id: str, count: int = 8, account=Depends(authorize)):
        if count not in (1, 2, 4, 8, 16):
            raise HTTPException(400, 'Неизвестный размер киноленты.')
        with store.reading_cache():
            _, scene = store.scene(account, project_id, scene_id)
            take = next((t for t in scene['takes'] if t['id'] == take_id), None)
            if not take:
                raise HTTPException(404, 'Версия видео не найдена.')
            return FileResponse(frames.take_strip(account, project_id, take, count), media_type='image/jpeg')

    audio_response = file_responses('audio/mp4')
    audio_groups = ['', *AUDIO_LANES]
    audio_group_description = ('Empty for the mix, voice for speech, effects for ambience and sound effects '
                               '(including generated scene music), model for the sound embedded in the video take, '
                               'or music for the uploaded film track.')

    @app.get('/api/v1/projects/{project_id}/audio', tags=['Production v1'], response_class=FileResponse,
             responses=audio_response, summary='Listen to the film mix or one audio track')
    @app.get('/api/projects/{project_id}/audio', include_in_schema=False)
    def project_audio(project_id: str, basis: str = 'result',
                      motion: bool = Query(False, description='Use scene timing and the edit soundtrack for the motion guides.'),
                      group: str = Query('', description=audio_group_description,
                                         json_schema_extra={'enum': audio_groups}), account=Depends(authorize)):
        from .routes import project_in
        if basis not in ('result', 'source'):
            raise HTTPException(400, 'Неизвестная шкала времени.')
        if group not in audio_groups:
            raise HTTPException(400, 'Неизвестная дорожка.')
        with store.reading_cache():
            project = project_in(store.workspace(account, include_jobs=False)['workspace'], project_id)
            return FileResponse(media.soundtrack_preview(account, project, basis, group, motion=motion), media_type='audio/mp4')

    @app.get('/api/v1/projects/{project_id}/scenes/{scene_id}/audio', tags=['Production v1'], response_class=FileResponse,
             responses=audio_response, summary='Listen to the scene mix or one audio track')
    @app.get('/api/projects/{project_id}/scenes/{scene_id}/audio', include_in_schema=False)
    def scene_audio(project_id: str, scene_id: str, basis: str = 'source', solo: str = '', pending: str = '',
                    motion: bool = Query(False, description='Use scene timing and omit the mounted video take for the motion guide.'),
                    group: str = Query('', description=audio_group_description +
                                       ' Use scene for the legacy mix without the original source. Use group or solo.',
                                       json_schema_extra={'enum': [*audio_groups, 'scene']}), account=Depends(authorize)):
        if (basis not in ('source', 'result') or solo not in ('', 'origin', 'voice', 'ambience', 'music') or
                group not in ('', 'scene', *AUDIO_LANES) or (solo and group)):
            raise HTTPException(400, 'Неизвестный режим прослушивания.')
        with store.reading_cache():
            project, scene = store.scene(account, project_id, scene_id)
            if motion:
                basis = 'source'
                project = dict(project, audioMuted={**project.get('audioMuted', {}), 'model': True})
                scene = dict(scene, takes=[], takeId='', previewTakeId='')
            seconds = None
            if pending and basis == 'result' and not solo:
                job = store.job(pending, account)['value']
                if (job['kind'] == 'video' and job['projectId'] == project_id and job['sceneId'] == scene_id
                        and job['status'] in ('queued', 'running') and (job['spec'].get('selection') or '') == scene['takeId']):
                    seconds = job['spec']['seconds']
            path = media.preview_audio(account, project, scene, basis, solo, seconds,
                                       scene_only=group == 'scene', lane=group if group in AUDIO_LANES else '')
            return FileResponse(path, media_type='audio/mp4')

    @app.get('/api/v1/media/{media_id}/waveform', tags=['Production v1'],
             responses={200: {'model': Waveform | None}}, description='Returns null if no waveform is available.')
    @app.get('/api/media/{media_id}/waveform', include_in_schema=False)
    def peaks(media_id: str, owner_id=Depends(authorize)):
        from .waveform import waveform
        with store.reading_cache():
            return waveform(media, owner_id, media_id)

    @app.get('/api/v1/media/{media_id}/frames/index', tags=['Production v1'], responses={200: {'model': FrameIndex}})
    @app.get('/api/media/{media_id}/frames/index', include_in_schema=False)
    def frame_index(media_id: str, owner_id=Depends(authorize)):
        with store.reading_cache():
            return frames.sequence(owner_id, media_id).info

    @app.get('/api/v1/media/{media_id}/frames/{number}', tags=['Production v1'], response_class=FileResponse,
             responses=file_responses('image/png', 'image/jpeg'), description='Read a PNG frame or set thumb=true for JPEG.')
    @app.get('/api/media/{media_id}/frames/{number}', include_in_schema=False)
    def source_frame(media_id: str, number: int, thumb: bool = False, owner_id=Depends(authorize)):
        with store.reading_cache():
            path = frames.frame(owner_id, media_id, number, thumb)
            return FileResponse(path, media_type='image/jpeg' if thumb else 'image/png')

    from .voice_catalog import VOICES, VOICE_DESIGN_LANGUAGES, VOICE_GENDERS
    voice_catalog = dict(voiceLanguages=list(VOICES), voicePresets={lang: voices for lang, (_, voices) in VOICES.items()},
                         voicePresetGenders=VOICE_GENDERS, voiceDesignLanguages=sorted(VOICE_DESIGN_LANGUAGES))

    @app.get('/api/providers')
    def models(owner_id=Depends(owner)):
        if config.manual_only:
            return {**voice_catalog, 'catalog': {'video': [], 'image': [], 'audio': []}, 'connections': {}, 'defaults': {},
                    'analysis': {'configured': False, 'vision': False, 'speech': False, 'languages': []}}
        return provider_settings(owner_id)

    @app.get('/api/providers/settings')
    def provider_settings(owner_id=Depends(owner)):
        cfg = vault.read(owner_id)
        document = cfg['_studio']
        available = runtime_models(document, config.runtime)
        audio = audio_model_catalog(cfg)
        catalog = registry(cfg, config.runtime, choices=True)
        defaults = {field: cfg.get(field) for field in DEFAULT_FIELDS} | audio['defaults']
        for model in catalog['video']:
            if defaults.get('videoModel') in model.get('aliases', ()):
                defaults['videoModel'] = model['id']
        return {**voice_catalog, **audio, 'catalog': catalog,
                'canRetryAudio': not config.manual_only,
                'timelineAudio': not config.manual_only,
                'connections': {p: bool(cfg.get(p + 'Key')) for p in LEGACY_KEYS
                                if document['providers'].get(p, {}).get('enabled')},
                'balanceProviders': [balance_row(group) for group in balance_groups(document)],
                'assistant': settings_info(cfg),
                'defaults': defaults,
                'analysis': {'configured': available['splitter'], 'vision': available['local-vision'],
                             'frameCompositionModel': role_id(cfg, 'frame-composition'),
                             'speech': available['transcription'], 'languages': LANGUAGES}}

    @app.put('/api/providers')
    async def save_providers(request: Request, owner_id=Depends(owner)):
        config.require_automation()
        return await save_provider_settings(request, owner_id)

    @app.put('/api/providers/settings')
    async def save_provider_settings(request: Request, owner_id=Depends(owner)):
        body = await request.json()
        allowed = ('openaiKey', 'viduKey', 'falKey', 'runwareKey', 'textModel', 'imageModel', 'imageQuality', 'videoModel',
                   'openrouterKey', 'assistantProvider', 'assistantModel', 'assistantEffort')
        if not isinstance(body, dict) or any(key not in allowed for key in body):
            raise HTTPException(400, 'Неизвестный параметр провайдера.')
        provider = body.get('assistantProvider')
        model = body.get('assistantModel')
        if provider is not None and (not isinstance(provider, str) or provider not in ASSISTANT_PROVIDERS):
            raise HTTPException(400, 'Выберите провайдера помощника.')
        if model is not None and (not isinstance(model, str) or not re.fullmatch(r'[\w][\w.:/+-]{0,179}', model, flags=re.ASCII)):
            raise HTTPException(400, 'Укажите ID модели помощника.')
        effort = body.get('assistantEffort')
        for value in body.values():
            if not isinstance(value, str) or len(value) > 4096 or '\n' in value or '\r' in value:
                raise HTTPException(400, 'Некорректный параметр провайдера.')
        changes = {key: value.strip() for key, value in body.items() if value.strip()}
        with store.transaction() as db:
            cfg = vault.read(owner_id, db)
            current = settings_info(cfg)
            document = cfg['_studio']
            if model is not None:
                changes['assistantProvider'] = provider or current['provider']
            elif provider == current['provider']:
                changes.pop('assistantProvider', None)
            apply_legacy(document, changes)
            for role, fields in (
                ('look-image', ('imageModel',)), ('video-default', ('videoModel',)),
                ('assistant', ('assistantProvider', 'assistantModel')),
            ):
                if any(field in changes for field in fields):
                    entry = document['models'].get(document['assignments'].get(role))
                    if entry is not None and not model_enabled(document, entry):
                        raise HTTPException(422, 'Выбранная модель или её подключение отключены.')
            next_cfg = settings_info(vault_compatibility(document))
            options = effort_options(next_cfg['model'])
            if effort is not None and effort not in options:
                raise HTTPException(400, 'Выберите поддерживаемое усилие рассуждений для этой модели.')
            if document['defaults'].get('assistantEffort') not in options:
                document['defaults'].pop('assistantEffort', None)
            if image_model := changes.get('imageModel'):
                workspace = store.workspace(owner_id, db)['workspace']
                if workspace['prefs'].get('imageModel') != image_model:
                    workspace['prefs']['imageModel'] = image_model
                    store.write_workspace(owner_id, workspace, db)
            vault.save_catalog(owner_id, document, db)
        return provider_settings(owner_id)

    @app.get('/api/balances')
    def balances(owner_id=Depends(owner)):
        config.require_automation()
        return {'items': providers.balances(owner_id)}

    @app.post('/api/quote')
    async def estimate(request: Request, owner_id=Depends(owner)):
        config.require_automation()
        body = await request.json()
        return quote(body['kind'], body['request'], vault.read(owner_id), config.runtime)

    from .routes import attach
    attach(app, owner, store, media, vault, authorize)

    @app.get('/api/jobs/{job_id}')
    def read_job(job_id: str, owner_id=Depends(owner)):
        return production.jobs(owner_id, [job_id])[0]

    @app.post('/api/jobs/stop')
    async def stop_jobs(request: Request, owner_id=Depends(owner)):
        stopped, receipt = cancel_active_jobs(store, owner_id, await request.json())
        await asyncio.gather(*(run_in_threadpool(settle_remote_cancel, store, providers, owner_id, job)
                               for job in stopped if job.get('providerCancel') == 'pending'))
        return {'count': receipt['count']}

    @app.post('/api/jobs/{job_id}/{action}')
    async def control_job(job_id: str, action: str, request: Request, owner_id=Depends(owner)):
        return control(owner_id, job_id, action, await request.json())

    from .director import attach as attach_director
    attach_director(app, owner, store, media)
    attach_production(app, owner, authorize, production)
    attach_assistant(app, owner, production)
    attach_project_wizard(app, owner, production)
    attach_prompts(app, owner, store, vault)
    from .settings_api import attach as attach_settings
    attach_settings(app, owner, store, vault)

    @app.get('/api/system')
    def system(owner_id=Depends(owner)):
        with store.connect() as db:
            integrity = db.execute('PRAGMA quick_check').fetchone()[0]
            files = db.execute('SELECT count(*), coalesce(sum(size),0) FROM media WHERE owner=?', (owner_id,)).fetchone()
        return {'version': app.version, 'build': os.environ.get('JETDRAFT_BUILD'),
                'uptime': int(time.monotonic() - started), 'checkedAt': now(),
                'storage': 'SQLite WAL', 'integrity': integrity, 'files': files[0], 'bytes': files[1],
                'workerEnabled': config.worker,
                'worker': bool(worker.threads) and all(thread.is_alive() for thread in worker.threads),
                'ffmpeg': bool(shutil.which('ffmpeg')), **session_flags, **resources(config.data)}

    if (config.root / 'dist').exists():
        app.mount('/', StaticFiles(directory=config.root / 'dist', html=True), name='studio')
    return app
