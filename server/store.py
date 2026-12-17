import copy
import hashlib
import json
import secrets
import sqlite3
import threading
import time
import uuid
from collections import Counter
from contextlib import contextmanager

from fastapi import HTTPException
from .video_models import BY_ID, RUNPOD_H3
from .voice_catalog import RUNWARE_VOICE_DESCRIPTION_LIMIT, RUNWARE_VOICE_DESCRIPTION_REJECTION


VIDU_RUNNING_LIMIT = 3
RUNWARE_STOP_POLL_MS = 15000
RUNWARE_STOP_SLOW_AFTER_MS = 5 * 60 * 1000
RUNWARE_STOP_SLOW_POLL_MS = 60000
RUNWARE_STOP_POLL_WINDOW_MS = 60 * 60 * 1000


def now():
    return int(time.time() * 1000)


def uid():
    return str(uuid.uuid4())


def event(workspace, action, detail, project_id=None, *, job_id=None):
    pid = project_id or workspace.get('active', '')
    project = next((p for p in workspace['projects'] if p['id'] == pid), {})
    entry = dict(id=uid(), time=now(), text=action, detail=detail, projectId=pid, project=project.get('name', ''))
    if job_id:
        entry['jobId'] = job_id
    workspace['log'] = [entry, *workspace.get('log', [])][:500]


def empty_workspace():
    return dict(version=1, projects=[], active='', jobs=[], log=[], favorites=[],
                prefs=dict(compact=False, showHints=True, model=RUNPOD_H3, profile='Автор'))


def drop_legacy_scene_links(project):
    for scene in project.get('scenes', []):
        scene.pop('continuityFrom', None)
        scene.pop('continuityTarget', None)


def workspace_document(raw):
    value = json.loads(raw)
    for project in value['projects']:
        drop_legacy_scene_links(project)
    legacy = {p['id']: p for p in value['projects'] if 'updatedAt' not in p}
    if legacy:
        names = {}
        for p in value['projects']:
            name = p['name']
            names[name] = p['id'] if name not in names else None
        for p in legacy.values():
            created = p.get('created')
            p['updatedAt'] = created if type(created) is int and created > 0 else 0
        for entry in value.get('log', []):
            if not isinstance(entry, dict):
                continue
            p = legacy.get(entry.get('projectId') or names.get(entry.get('project')))
            timestamp = entry.get('time')
            if (p is not None and type(timestamp) is int and timestamp > p['updatedAt']
                    and entry.get('text') not in ('Скачан пакет проекта', 'Открыт демонстрационный проект')):
                p['updatedAt'] = timestamp
    from .folder_content import load_folder_content
    load_folder_content(value)
    return value


def find_scene(workspace, project_id, scene_id):
    project = next((p for p in workspace['projects'] if p['id'] == project_id), None)
    if not project:
        raise HTTPException(404, 'Проект не найден.')
    scene = next((s for s in project['scenes'] if s['id'] == scene_id), None)
    if not scene:
        raise HTTPException(404, 'Сцена не найдена.')
    return project, scene


INVALID_VIDEO_RESULT = 'Провайдер вернул некорректное видео.'
SHORT_VIDEO_RESULT = 'Провайдер вернул видео короче утверждённой озвучки.'


def rejected_video_result(job):
    # Older jobs saved the result URL and validation error without a separate rejection flag.
    return bool(job.get('resultRejected') or (job['kind'] == 'video' and job.get('outputUrl') and
                job.get('error') in (INVALID_VIDEO_RESULT, SHORT_VIDEO_RESULT)))


def provider_result_received(job):
    return job.get('submissionState') == 'completed' or bool(job.get('outputUrl'))


def rejected_voice_description(job):
    return (job['kind'] == 'voice-sample' and job.get('provider') == 'runware'
            and RUNWARE_VOICE_DESCRIPTION_REJECTION in (job.get('error') or ''))


def unconfirmed_submission(job):
    return bool(job['status'] in ('error', 'cancelled') and job.get('submissionAttempted')
                and job.get('submissionState') not in ('rejected', 'abandoned')
                and not provider_result_received(job)
                and job.get('providerCancel') != 'confirmed'
                and not job.get('providerTerminalError') and not rejected_voice_description(job))


def pending_frame_reader(job):
    if job['kind'] == 'image' and not job.get('frameComposition'):
        return job.get('inferenceProfiles', {}).get('frame-composition')


def provider_cancel_pending(job):
    return job.get('providerCancel') == 'pending' and now() - job.get('cancelledAt', 0) < 30000


def blocks_generation(job):
    return job['status'] in ('queued', 'running') or unconfirmed_submission(job)


def stopped_runware_task(job):
    if (job['status'] == 'cancelled' and job['kind'] == 'video' and job.get('provider') == 'runware'
            and unconfirmed_submission(job)):
        return job.get('providerTaskId') or job.get('runwareTaskUUID')
    return None


def can_recheck_sync(job):
    return bool(job.get('spec', {}).get('voiceSync') and job.get('providerTaskId') and
                job.get('providerState') == 'COMPLETED' and job.get('status') == 'error' and
                (job.get('localSyncReview') or 'Sync-3 не изменил область губ' in (job.get('error') or '')))


def abandon_submission(job):
    timestamp = now()
    job.update(status='cancelled', phase='abandoned', submissionState='abandoned', cancelledAt=timestamp,
               updatedAt=timestamp, error=None, progress='Отправка закрыта без импортированного результата')


def speech_text(job):
    request = job.get('request') or {}
    if 'line' in request and isinstance(request.get('text'), str):
        return request['text']
    recording = job.get('recording') or job.get('pendingVoice') or {}
    lines = job.get('voiceLines', recording.get('lines'))
    if lines is None:
        chunks = job.get('voicePlans', ())
        if job.get('timelineScenes'):
            chunks = (chunk for index, _ in enumerate(request.get('cuts', ()))
                      for chunk in job.get(f'timelinePlan_{index}', ()))
        lines = (line for chunk in chunks for line in chunk)
    return '\n'.join(text for line in lines if isinstance(text := line.get('text'), str) and text)


def low_balance(job):
    message = ' '.join(str(job.get(k, '')) for k in ('error', 'providerError')).lower()
    return any(marker in message for marker in (
        'insufficient available balance', 'insufficient balance', 'insufficient funds', 'insufficient credits',
        'exhausted balance', 'insufficient_balance', 'not enough credits', 'недостаточно средств', 'недостаточно кредитов'))


def balance_queue(db, owner, job, *, resume=False):
    batch, provider = job.get('batchId'), job.get('provider') or (job.get('modelProfile') or {}).get('adapter')
    connection = job.get('providerId') or (job.get('modelProfile') or {}).get('providerId')
    if not batch or not provider:
        return 0
    changed = 0
    for row in db.execute("SELECT id,document FROM jobs WHERE state='queued' AND owner=? AND json_extract(document,'$.batchId')=?",
                          (owner, batch)).fetchall():
        pending = json.loads(row['document'])
        if (pending.get('provider') or (pending.get('modelProfile') or {}).get('adapter')) != provider:
            continue
        if connection != (pending.get('providerId') or (pending.get('modelProfile') or {}).get('providerId')):
            continue
        if any(pending.get(field) for field in ('submissionAttempted', 'providerTaskId', 'runwareTaskUUID', 'submittedAt', 'startedAt')):
            continue
        if (pending.get('phase') == 'balance-hold') != resume:
            continue
        pending.update(phase='queued' if resume else 'balance-hold', updatedAt=now(),
                       progress='В очереди' if resume else 'Пакет на паузе. Пополните баланс и продолжите отправку.')
        db.execute('UPDATE jobs SET document=? WHERE id=?', (json.dumps(pending, ensure_ascii=False), row['id']))
        changed += 1
    return changed


def public_job(job):
    fields = ('id','kind','name','sceneId','projectId','time','revision','spec','status','phase','progress','error',
              'output','poster','duration','providerTaskId','submissionAttempted','submissionState','analysis','speechSource','manualImport',
              'actualCost','actualCredits','credits','rawMedia','review','providerDurationMs','expectedVideoSize','quote','batchId','appliedAt','stepRequestId','timelineScenes','timelineParent','retryOf',
              'provider','providerState','providerCheckedAt','providerTerminalError','providerBlockedInputs',
              'providerPercent','queuePosition','startedAt','submittedAt','finishedAt','updatedAt','providerCancel','audioVersionDeletedAt',
              'voiceSampleTarget','folderSoundTarget','wizardTurnId','frameComposition','routeTiming','routeScaleTiming')
    result = {k: job[k] for k in fields if k in job} | {'blocksGeneration': blocks_generation(job)}
    if reader := job.get('inferenceProfiles', {}).get('frame-composition'):
        result['frameCompositionModel'] = reader['nativeId']
    if job['kind'] in ('voiceover', 'audio'):
        result['audioLane'] = ('voice' if job['kind'] == 'voiceover' else
                               'music' if job['spec'].get('audioRole') == 'film-music' else 'effects')
    if job['kind'] == 'voiceover' and (text := speech_text(job)):
        result['speechText'] = text
    if job['kind'] == 'voiceover' and job['status'] == 'running' and (scenes := job.get('timelineScenes')):
        # A numbered group includes its final takes. Retake checkpoints are counted through that group.
        recorded = Counter(scene_id for group, lines in job.get('timelineSpeech', {}).items()
                           if group.isdecimal() for scene_id, _ in lines)
        ready = sum(cut['id'] in recorded and cut['id'] in scenes and
                    recorded[cut['id']] == sum(map(len, job.get(f'timelinePlan_{index}', ())))
                    for index, cut in enumerate(job.get('request', {}).get('cuts', ())))
        result['timelineSpeechProgress'] = dict(ready=ready, total=len(scenes))
    if job.get('audioVersionDeletedAt'):
        result.pop('output', None)
    if rejected_voice_description(job):
        result.update(providerTerminalError=True, providerState='failed',
                      error=f'Runware отклонил пробу с описанием длиннее {RUNWARE_VOICE_DESCRIPTION_LIMIT} символов.')
    if provider_result_received(job) and result.get('submissionState') not in ('rejected', 'abandoned'):
        result['submissionState'] = 'completed'
    if rejected_video_result(job):
        result['resultRejected'] = True
    if can_recheck_sync(job):
        result['canRecheckSync'] = True
    if result.get('providerCancel') == 'pending' and not provider_cancel_pending(job):
        result['providerCancel'] = 'unconfirmed'
    result['updatedAt'] = max((job.get(k) or 0 for k in ('updatedAt', 'providerCheckedAt', 'finishedAt', 'submittedAt', 'startedAt', 'time')),
                              default=0)
    if target := job.get('lookTarget'):
        result['lookTarget'] = {k: target[k] for k in ('visualId', 'sceneId', 'name', 'replaceLookId',
                                                     'folderId', 'folderVisualId') if k in target}
    if job.get('submissionAttempted') and job.get('runwareTaskUUID') and not result.get('providerTaskId'):
        result['providerTaskId'] = job['runwareTaskUUID']
    if unconfirmed_submission(job):
        reader = pending_frame_reader(job)
        synchronous_image_step = reader['adapter'] != 'fal' if reader else job['kind'] == 'image' and job.get('provider') == 'openai'
        result['recovery'] = ('review' if synchronous_image_step else
                              'resume' if result.get('providerTaskId') else 'lookup')
    return result


class Store:
    def __init__(self, config):
        from .project_files import initialize_index
        self.config = config
        self.snapshot_epoch = uid()
        self.cache_lock = threading.Lock()
        self.cache_readers = 0
        self.path = config.data / 'studio.sqlite'
        with self.connect() as db:
            db.executescript('''
                PRAGMA journal_mode=WAL;
                PRAGMA foreign_keys=ON;
                CREATE TABLE IF NOT EXISTS owners(id TEXT PRIMARY KEY, salt TEXT NOT NULL, password TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS sessions(hash TEXT PRIMARY KEY, owner TEXT NOT NULL, expires INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS production_tokens(id TEXT PRIMARY KEY, owner TEXT NOT NULL, hash TEXT NOT NULL UNIQUE,
                    name TEXT NOT NULL, created INTEGER NOT NULL, expires INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS workspaces(owner TEXT PRIMARY KEY, revision INTEGER NOT NULL, document TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS media(id TEXT PRIMARY KEY, owner TEXT NOT NULL, path TEXT NOT NULL,
                    name TEXT NOT NULL, mime TEXT NOT NULL, size INTEGER NOT NULL, sha256 TEXT NOT NULL, metadata TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, owner TEXT NOT NULL, state TEXT NOT NULL,
                    document TEXT NOT NULL, lease TEXT, lease_until INTEGER NOT NULL DEFAULT 0, created INTEGER NOT NULL);
                CREATE INDEX IF NOT EXISTS jobs_state ON jobs(state, lease_until, created);
                CREATE INDEX IF NOT EXISTS jobs_frame_composition ON jobs(owner,json_extract(document,'$.frameCompositionKey'))
                    WHERE json_extract(document,'$.frameCompositionKey') IS NOT NULL;
                CREATE TABLE IF NOT EXISTS assistant_dialogs(owner TEXT NOT NULL, id TEXT NOT NULL, title TEXT,
                    updated INTEGER NOT NULL, deleted INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(owner,id));
                CREATE INDEX IF NOT EXISTS assistant_turns_dialog
                    ON jobs(owner, json_extract(document,'$.dialogId'), created)
                    WHERE json_extract(document,'$.kind')='assistant';
                CREATE TABLE IF NOT EXISTS vault(owner TEXT PRIMARY KEY, encrypted BLOB NOT NULL);
                CREATE TABLE IF NOT EXISTS submissions(id TEXT PRIMARY KEY, owner TEXT NOT NULL, signature TEXT NOT NULL, receipt TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS job_clock(owner TEXT PRIMARY KEY, tick INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS project_media(owner TEXT, project TEXT, media TEXT, PRIMARY KEY(owner,project,media));
                CREATE TABLE IF NOT EXISTS deleted_projects(owner TEXT, project TEXT, PRIMARY KEY(owner,project));
                CREATE TABLE IF NOT EXISTS file_cleanup(owner TEXT, project TEXT, path TEXT, PRIMARY KEY(owner,project,path));
                CREATE TABLE IF NOT EXISTS cleanup_leases(job TEXT PRIMARY KEY, owner TEXT, project TEXT, lease TEXT, expires INTEGER);
                CREATE TRIGGER IF NOT EXISTS job_change AFTER UPDATE OF document ON jobs BEGIN
                    INSERT INTO job_clock VALUES(NEW.owner,1) ON CONFLICT(owner) DO UPDATE SET tick=tick+1;
                END;
                PRAGMA user_version=1;
            ''')
            initialize_index(db)
            # Preserve the original, ungrouped history in one dialog per owner.
            legacy_dialog = '00000000-0000-0000-0000-000000000000'
            db.execute("""INSERT OR IGNORE INTO assistant_dialogs(owner,id,title,updated)
                SELECT owner,?,'Предыдущий диалог',max(created) FROM jobs
                WHERE json_extract(document,'$.kind')='assistant' AND json_extract(document,'$.dialogId') IS NULL
                GROUP BY owner""", (legacy_dialog,))
            db.execute("""UPDATE jobs SET document=json_set(document,'$.dialogId',?)
                WHERE json_extract(document,'$.kind')='assistant' AND json_extract(document,'$.dialogId') IS NULL""",
                       (legacy_dialog,))
            # Jobs from older installations must not be retried by the video provider.
            db.execute("""
                WITH retired AS (
                    SELECT id, CASE WHEN state IN ('queued','running') THEN 'cancelled' ELSE state END AS final_state
                    FROM jobs WHERE state IN ('queued','running','cancelled','error')
                    AND json_extract(document,'$.processor')='lipsync'
                    AND coalesce(json_extract(document,'$.phase'),'')!='archived'
                )
                UPDATE jobs SET state=retired.final_state, lease=NULL, lease_until=0,
                    document=json_set(document,'$.status',retired.final_state,'$.phase','archived')
                FROM retired WHERE jobs.id=retired.id
            """)
            if not db.execute('SELECT 1 FROM owners WHERE id=?', ('owner',)).fetchone():
                salt = secrets.token_hex(24)
                password = hashlib.scrypt(config.admin_password.encode(), salt=salt.encode(), n=16384, r=8, p=1).hex()
                db.execute('INSERT INTO owners VALUES(?,?,?)', ('owner', salt, password))
                db.execute('INSERT INTO workspaces VALUES(?,?,?)', ('owner', 0, json.dumps(empty_workspace())))
            elif config.admin_password:
                owner = db.execute('SELECT salt,password FROM owners WHERE id=?', ('owner',)).fetchone()
                password = hashlib.scrypt(config.admin_password.encode(), salt=owner['salt'].encode(), n=16384, r=8, p=1).hex()
                if not secrets.compare_digest(password, owner['password']):
                    db.execute('UPDATE owners SET password=? WHERE id=?', (password, 'owner'))
                    db.execute('DELETE FROM sessions WHERE owner=?', ('owner',))

    @contextmanager
    def reading_cache(self):
        with self.cache_lock:
            self.cache_readers += 1
        try:
            yield
        finally:
            with self.cache_lock:
                self.cache_readers -= 1

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        try:
            with db:
                yield db
        finally:
            db.close()

    @contextmanager
    def transaction(self):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            yield db

    def scene(self, owner, project_id, scene_id):
        with self.connect() as db:
            row = db.execute('SELECT document FROM workspaces WHERE owner=?', (owner,)).fetchone()
            return find_scene(workspace_document(row['document']), project_id, scene_id)

    def workspace(self, owner, db=None, *, public=False, include_jobs=True, job_project=None):
        if db is None:
            with self.connect() as db:
                return self.workspace(owner, db, public=public, include_jobs=include_jobs, job_project=job_project)
        row = db.execute('SELECT * FROM workspaces WHERE owner=?', (owner,)).fetchone()
        value = workspace_document(row['document'])
        value['jobs'] = []
        if include_jobs:
            value['jobs'] = [json.loads(job['document']) for job in db.execute("""
                SELECT document FROM jobs WHERE owner=? AND json_extract(document,'$.kind')!='assistant'
                AND (? IS NULL OR json_extract(document,'$.projectId')=?) ORDER BY created DESC, rowid DESC
                """, (owner, job_project, job_project))]
            from .folder_content import load_voice_trials
            load_voice_trials(value)
        if public:
            value['jobs'] = [public_job(j) for j in value['jobs']]
            # Older workspaces recorded the actual model only on each submitted job.
            prefs = value['prefs']
            for job in value['jobs']:
                if prefs.get('videoInput') and prefs.get('imageModel'):
                    break
                spec = job.get('spec') or {}
                model = spec.get('model')
                if job.get('kind') == 'image' and model and not prefs.get('imageModel'):
                    prefs['imageModel'] = model
                if job.get('kind') == 'video' and not prefs.get('videoInput') and model in BY_ID:
                    contract = BY_ID[model]
                    if contract['provider'] not in ('local', 'comfyui'):
                        prefs.update(model=model, videoInput=spec.get('inputMode') or contract['modes'][0].split('-to-video')[0])
        result = {'revision': row['revision'], 'workspace': value}
        if public:
            result['deletedProjectIds'] = [r[0] for r in db.execute('SELECT project FROM deleted_projects WHERE owner=?', (owner,))]
        return result

    def snapshot(self, owner, since=None):
        with self.connect() as db:
            db.execute('BEGIN')
            stamp = db.execute("SELECT CAST(w.revision AS TEXT)||'.'||coalesce((SELECT tick FROM job_clock WHERE owner=w.owner),0) FROM workspaces w WHERE owner=?", (owner,)).fetchone()[0]
            # A new server can interpret saved job flags differently even when the database is unchanged.
            stamp = self.snapshot_epoch + '.' + stamp
            if since == stamp:
                return dict(stamp=stamp)
            return dict(self.workspace(owner, db, public=True), stamp=stamp)

    def write_workspace(self, owner, workspace, db):
        from .folder_content import strip_folder_content, sync_folder_content
        from .project_files import remember_projects
        from .shared_visuals import sync_shared_visuals
        deleted = {r[0] for r in db.execute('SELECT project FROM deleted_projects WHERE owner=?', (owner,))}
        if any(p['id'] in deleted for p in workspace['projects']):
            raise HTTPException(409, 'Этот проект уже удалён.')
        saved = copy.deepcopy(workspace)
        row = db.execute('SELECT document FROM workspaces WHERE owner=?', (owner,)).fetchone()
        old_workspace = workspace_document(row['document'])
        sync_folder_content(saved, old_workspace)
        sync_shared_visuals(saved['projects'], old_workspace['projects'])
        remember_projects(db, owner, saved['projects'])
        previous = {p['id']: p for p in old_workspace['projects']}
        timestamp = max(now(), 1 + max((p['updatedAt'] for p in previous.values()), default=0))
        for project in saved['projects']:
            drop_legacy_scene_links(project)
            old = previous.get(project['id'])
            old_time = old.pop('updatedAt') if old is not None else 0
            project.pop('updatedAt', None)
            project['updatedAt'] = old_time if old == project else timestamp
        saved['jobs'] = []
        strip_folder_content(saved)
        db.execute('UPDATE workspaces SET document=?,revision=revision+1 WHERE owner=?',
                   (json.dumps(saved, ensure_ascii=False, allow_nan=False), owner))

    def job(self, job_id, owner=None, db=None):
        if db is None:
            with self.connect() as db:
                return self.job(job_id, owner, db)
        row = db.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
        if not row or (owner and row['owner'] != owner):
            raise HTTPException(404, 'Задание не найдено.')
        return dict(row) | {'value': json.loads(row['document'])}

    def patch_job(self, job_id, changes, lease=None):
        with self.transaction() as db:
            row = self.job(job_id, db=db)
            if lease and (row['lease'] != lease or row['state'] != 'running'):
                raise InterruptedError('Аренда задания завершена')
            value = row['value'] | changes | {'updatedAt': now()}
            if changes.get('status') == 'error' and low_balance(value):
                balance_queue(db, row['owner'], value)
            db.execute('UPDATE jobs SET state=?,document=? WHERE id=?', (value['status'], json.dumps(value, ensure_ascii=False), job_id))
            return value

    def acknowledge_cancelled_runpod(self, job_id, lease, changes):
        with self.transaction() as db:
            row = db.execute("SELECT lease,document FROM jobs WHERE id=? AND state='cancelled'", (job_id,)).fetchone()
            if not row or row['lease'] != lease:
                return None
            value = json.loads(row['document'])
            if value.get('providerTaskId') or value.get('submissionState') == 'abandoned':
                return None
            value.update(providerTaskId=changes['providerTaskId'], submissionState='accepted', providerCancel='pending',
                         providerCheckedAt=changes['providerCheckedAt'], providerState=changes['providerState'], updatedAt=now())
            db.execute('UPDATE jobs SET document=? WHERE id=?', (json.dumps(value, ensure_ascii=False), job_id))
            return value

    def claim_stopped_runware_video(self):
        timestamp = now()
        with self.transaction() as db:
            rows = db.execute("""
                SELECT id,owner,document FROM jobs
                WHERE state='cancelled' AND json_extract(document,'$.kind')='video'
                AND json_extract(document,'$.provider')='runware'
                AND json_extract(document,'$.submissionAttempted')=1
                AND coalesce(json_extract(document,'$.submissionState'),'') NOT IN ('rejected','abandoned','completed')
                AND coalesce(json_extract(document,'$.providerTerminalError'),0)=0
                AND (coalesce(json_extract(document,'$.stopCheckedAt'),0)<=CASE
                         WHEN json_extract(document,'$.cancelledAt')<? THEN ? ELSE ? END
                     OR json_extract(document,'$.stopCheckedAt')<json_extract(document,'$.cancelledAt'))
                AND (json_extract(document,'$.stopCheckedAt') IS NULL OR json_extract(document,'$.cancelledAt')>=?)
                ORDER BY coalesce(json_extract(document,'$.stopCheckedAt'),0), created, rowid
            """, (timestamp - RUNWARE_STOP_SLOW_AFTER_MS, timestamp - RUNWARE_STOP_SLOW_POLL_MS,
                  timestamp - RUNWARE_STOP_POLL_MS, timestamp - RUNWARE_STOP_POLL_WINDOW_MS))
            for row in rows:
                job = json.loads(row['document'])
                if stopped_runware_task(job):
                    job['stopCheckedAt'] = timestamp
                    db.execute('UPDATE jobs SET document=? WHERE id=?', (json.dumps(job, ensure_ascii=False), row['id']))
                    return dict(id=row['id'], owner=row['owner'], value=job)
        return None

    def save_stopped_runware_status(self, claimed, changes):
        with self.transaction() as db:
            row = db.execute("SELECT document FROM jobs WHERE id=? AND owner=? AND state='cancelled'",
                             (claimed['id'], claimed['owner'])).fetchone()
            if not row:
                return
            job = json.loads(row['document'])
            checked = claimed['value']
            if (job.get('stopCheckedAt') == checked['stopCheckedAt'] and job.get('cancelledAt') == checked.get('cancelledAt')
                    and stopped_runware_task(job) == stopped_runware_task(checked)):
                job.update(changes, updatedAt=now())
                db.execute('UPDATE jobs SET document=? WHERE id=?', (json.dumps(job, ensure_ascii=False), claimed['id']))

    def claim(self, lease, *, images=None, assistant=False, lane=None):
        with self.transaction() as db:
            row = db.execute("""
                WITH running_vidu AS (
                    SELECT count(*) AS active,
                           count(*) FILTER (WHERE coalesce(json_extract(document,'$.providerTaskId'),'')='') AS submitting
                    FROM jobs WHERE state='running' AND lease_until>=:now
                    AND coalesce(json_extract(document,'$.provider'),json_extract(document,'$.modelProfile.adapter'))='vidu'
                )
                SELECT jobs.* FROM jobs CROSS JOIN running_vidu WHERE state IN ('queued','running') AND lease_until<:now
                AND coalesce(json_extract(document,'$.phase'),'')!='balance-hold'
                AND (NOT :manual_only OR json_extract(document,'$.kind')='export'
                     OR (:manual_video_import AND json_extract(document,'$.kind')='analyze' AND json_extract(document,'$.manualImport')=1))
                AND (:images IS NULL OR (json_extract(document,'$.kind')='image') = :images)
                AND (json_extract(document,'$.kind')='assistant') = :assistant
                AND (:lane IS NULL OR CASE
                    WHEN json_extract(document,'$.kind')='export' THEN :lane='export'
                    WHEN json_extract(document,'$.kind') IN ('analyze','transcribe','continuity','motion') THEN :lane IN ('analysis','general')
                    WHEN json_extract(document,'$.kind') IN ('voiceover','voice-sample') THEN :lane IN ('generation','voice')
                    WHEN json_extract(document,'$.kind')='audio'
                      OR (json_extract(document,'$.kind')='video' AND json_extract(document,'$.spec.voiceSync'))
                        THEN :lane IN ('generation','sound')
                    WHEN json_extract(document,'$.kind') IN ('image','video') THEN :lane IN ('generation','general')
                    ELSE :lane='general' END)
                AND (coalesce(json_extract(document,'$.provider'),json_extract(document,'$.modelProfile.adapter'),'')!='vidu'
                     OR (running_vidu.active<:vidu_running_limit AND (running_vidu.submitting=0
                         OR coalesce(json_extract(document,'$.providerTaskId'),'')!=''
                         OR json_extract(document,'$.submissionAttempted')=1)))
                AND NOT EXISTS (SELECT 1 FROM jobs dep WHERE dep.id=json_extract(jobs.document,'$.referenceJob') AND dep.state IN ('queued','running'))
                AND NOT EXISTS (SELECT 1 FROM json_each(jobs.document,'$.dependsOn') d JOIN jobs dep ON dep.id=d.value WHERE dep.state IN ('queued','running'))
                ORDER BY (state='running') DESC,
                         CASE WHEN json_extract(document,'$.runNext') THEN rowid END DESC,
                         created, rowid LIMIT 1
            """, dict(now=now(), manual_only=self.config.manual_only, manual_video_import=self.config.manual_video_import,
                      images=images, assistant=assistant, lane=lane, vidu_running_limit=VIDU_RUNNING_LIMIT)).fetchone()
            if not row:
                return None
            value = json.loads(row['document'])
            value.update(status='running', startedAt=value.get('startedAt', now()), updatedAt=now())
            db.execute('UPDATE jobs SET state=?,document=?,lease=?,lease_until=? WHERE id=?',
                       ('running', json.dumps(value, ensure_ascii=False), lease, now() + 30000, row['id']))
            return dict(row) | {'value': value, 'lease': lease}

    def heartbeat(self, job_id, lease):
        with self.connect() as db:
            changed = db.execute("UPDATE jobs SET lease_until=? WHERE id=? AND lease=? AND state='running'", (now() + 30000, job_id, lease)).rowcount
            if changed:
                return True
            # A deleted project can still have a provider call or FFmpeg process unwinding.
            return bool(db.execute('UPDATE cleanup_leases SET expires=? WHERE job=? AND lease=?',
                                   (now() + 30000, job_id, lease)).rowcount)

    def finish(self, job_id, lease, result):
        from .studio import apply_result
        with self.transaction() as db:
            row = self.job(job_id, db=db)
            job = row['value']
            if row['lease'] != lease or job['status'] != 'running':
                return
            if job['kind'] == 'assistant' and result.get('handledFollowups', 0) < len(job.get('followups', [])):
                return
            job.update(status='done', phase='done', finishedAt=now(), error=None)
            if job['kind'] == 'assistant':
                job.update(result)
                job.pop('assistantState', None)
            else:
                workspace = self.workspace(row['owner'], db)['workspace']
                if job.get('timelineScenes'):
                    from .timeline_audio import apply_timeline_audio
                    children = apply_timeline_audio(workspace, job, result)
                else:
                    child = apply_result(workspace, job, result)
                    children = [child] if child else []
                for child in children:
                    db.execute('INSERT INTO jobs(id,owner,state,document,created) VALUES(?,?,?,?,?)',
                               (child['id'], row['owner'], child['status'], json.dumps(child, ensure_ascii=False),
                                child['time']))
                request = job.get('request', {})
                if job.get('appliedAt') and request.get('usePendingVoice') and job['status'] == 'done':
                    db.execute("""UPDATE jobs SET document=json_set(document, '$.appliedAt', ?, '$.progress', ?)
                                  WHERE id=? AND owner=? AND state='done'""",
                               (job['appliedAt'], 'Озвучка установлена с видеодублем', request['voiceJob'], row['owner']))
                action = {'done': 'Результат сохранён', 'error': 'Ошибка задания'}.get(job['status'], 'Входы изменились · результат в очереди')
                if job.get('phase') == 'skipped':
                    action = 'Синхронизация пропущена'
                event(workspace, action, job['name'], job['projectId'], job_id=job_id)
                self.write_workspace(row['owner'], workspace, db)
            db.execute('UPDATE jobs SET state=?,document=?,lease=NULL,lease_until=0 WHERE id=?',
                       (job['status'], json.dumps(job, ensure_ascii=False), job_id))
