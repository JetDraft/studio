"""Owned project media, derived files and recoverable filesystem cleanup."""
import json
import re
import shutil
from base64 import b64encode
from contextvars import ContextVar
from pathlib import Path

from fastapi import HTTPException

from .store import now
from .studio import fingerprint
from .dialogue import speech_cache_name


# The worker can create several assets before publishing a single result.
working_job = ContextVar('working_job', default=None)
UUID = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')
MEDIA_FIELDS = {'url', 'poster', 'image', 'originalImage', 'guide', 'sketch', 'start', 'end', 'refs', 'output', 'rawMedia', 'speechSource',
                'track', 'previousTrack', 'syncedVoice'}


def media_ids(value, field=None):
    if isinstance(value, dict):
        for key, item in value.items():
            yield from media_ids(item, key)
    elif isinstance(value, list):
        for item in value:
            yield from media_ids(item, field)
    elif isinstance(value, str):
        if field == 'assetId' and UUID.fullmatch(value):
            yield value
        elif field in MEDIA_FIELDS and value.startswith('srv:') and UUID.fullmatch(value[4:]):
            yield value[4:]


def export_project_package(media, owner, project, check, on_progress):
    portable = {key: value for key, value in project.items() if key != 'folderId'}
    if wizard := portable.get('wizard'):
        portable['wizard'] = {key: value for key, value in wizard.items() if key != 'turnId'}
    portable['visuals'] = [{key: value for key, value in visual.items() if key not in ('sharedFrom', 'folderVisualId')}
                           for visual in project['visuals']]
    portable['scenes'] = [{key: value for key, value in scene.items() if key != 'soundBindings'}
                          for scene in project['scenes']]
    if any(s.get('motionGuide') for s in project['scenes']):
        from .motion_guide import guide_status
        status = guide_status(project)
        for scene in portable['scenes']:
            if guide := scene.get('motionGuide'):
                scene['motionGuide'] = dict(guide, currentAtExport=status[scene['id']])
    identifiers = sorted(set(media_ids(portable)))
    path = media.temporary('.json')
    try:
        with path.open('wb') as output:
            output.write(b'{"format":"kontrplan/1","project":')
            output.write(json.dumps(portable, ensure_ascii=False, allow_nan=False).encode('utf-8'))
            output.write(b',"assets":{')
            for index, identifier in enumerate(identifiers):
                check()
                on_progress(f'Собираем материалы проекта · {index + 1} из {len(identifiers)}')
                record = media.record(owner, identifier)
                mime = record['mime'].partition(';')[0] or 'application/octet-stream'
                if index:
                    output.write(b',')
                prefix = json.dumps('srv:' + identifier) + ':' + json.dumps(f'data:{mime};base64,')[:-1]
                output.write(prefix.encode('ascii'))
                with media.path(owner, {'assetId': identifier}).open('rb') as source:
                    # Nonfinal chunks must end on a complete base64 group.
                    while block := source.read(3 * 262144):
                        check()
                        output.write(b64encode(block))
                output.write(b'"')
            output.write(b'}}')
        check()
        return media.save(owner, path, project['name'] + '.kontrplan.json', 'application/json')
    finally:
        path.unlink(missing_ok=True)


def remember_projects(db, owner, projects, *, backfill=False):
    for project in projects:
        known = {r[0] for r in db.execute('SELECT media FROM project_media WHERE owner=? AND project=?', (owner, project['id']))}
        assets = set(media_ids(project)) - known
        if not backfill and any(not db.execute('SELECT 1 FROM media WHERE owner=? AND id=?', (owner, asset)).fetchone() for asset in assets):
            raise HTTPException(422, 'Медиафайл больше недоступен. Обновите проект и выберите файл снова.')
        db.executemany('INSERT OR IGNORE INTO project_media VALUES(?,?,?)',
                       ((owner, project['id'], asset) for asset in assets))


def recover_frame_originals(db, owner, projects):
    pending = [(project['id'], scene['id'], frame) for project in projects for scene in project['scenes']
               for frame in (*scene['keys'].values(), *scene.get('middleKeys', []))
               if frame.get('image') and not frame.get('originalImage')]
    if not pending:
        return False
    roots = {}
    rows = db.execute("""SELECT json_extract(document,'$.projectId'), json_extract(document,'$.sceneId'),
                                json_extract(document,'$.output'), json_extract(document,'$.spec.start'),
                                json_extract(document,'$.spec.originalImage')
                         FROM jobs WHERE owner=? AND json_extract(document,'$.kind')='image'
                            AND json_extract(document,'$.spec.slot') IS NOT NULL
                            AND state IN ('done','stale') ORDER BY created""", (owner,))
    for project, scene, output, source, original in rows:
        if output and source:
            roots[project, scene, output] = original or roots.get((project, scene, source), source)
    changed = False
    for project, scene, frame in pending:
        source = roots.get((project, scene, frame['image']))
        if not source or source == frame['image']:
            continue
        if source.startswith('srv:') and not db.execute('SELECT 1 FROM media WHERE owner=? AND id=?',
                                                        (owner, source[4:])).fetchone():
            continue
        frame['originalImage'] = source
        changed = True
    return changed


def initialize_index(db):
    # Backfill before the first edit can detach media from an existing project.
    for row in db.execute('SELECT owner,document FROM workspaces'):
        workspace = json.loads(row['document'])
        projects = workspace['projects']
        if recover_frame_originals(db, row['owner'], projects):
            db.execute('UPDATE workspaces SET document=?, revision=revision+1 WHERE owner=?',
                       (json.dumps(workspace, ensure_ascii=False), row['owner']))
        remember_projects(db, row['owner'], projects, backfill=True)


def deletion_plan(store, db, owner, project_id):
    workspace = store.workspace(owner, db)['workspace']
    project = next((p for p in workspace['projects'] if p['id'] == project_id), None)
    if not project:
        raise HTTPException(404, 'Проект не найден.')
    owned, other = set(), set(media_ids(workspace['prefs'].get('defaultStyle', {})))
    other.update(media_ids(workspace.get('projectFolders', [])))
    for row in db.execute('SELECT project,media FROM project_media WHERE owner=?', (owner,)):
        (owned if row['project'] == project_id else other).add(row['media'])
    jobs = []
    for p in workspace['projects']:
        (owned if p['id'] == project_id else other).update(media_ids(p))
    for job in workspace['jobs']:
        if job.get('projectId') == project_id:
            jobs.append(job)
            owned.update(media_ids(job))
        else:
            other.update(media_ids(job))
    media = [r for r in db.execute('SELECT id,path,size,sha256 FROM media WHERE owner=?', (owner,)) if r['id'] in owned]
    exclusive = [r for r in media if r['id'] not in other]
    running = db.execute("""SELECT count(*) FROM jobs WHERE owner=? AND json_extract(document,'$.projectId')=?
                            AND lease IS NOT NULL AND lease_until>?""", (owner, project_id, now())).fetchone()[0]
    preview = dict(name=project['name'], files=len(exclusive), bytes=sum(r['size'] for r in exclusive),
                   shared=len(media)-len(exclusive), jobs=len(jobs), running=running,
                   token=fingerprint([project, sorted(j['id'] for j in jobs), sorted(r['id'] for r in exclusive)]))
    return preview, workspace, project, jobs, exclusive


def queue_files(store, db, owner, project, jobs, media, running):
    pid = project['id']
    paths = {f'tasks/{j["id"]}' for j in jobs if UUID.fullmatch(j['id'])}
    paths.add('tasks/mix-preview/' + fingerprint([owner, pid]))
    paths.add('tasks/take-strips/' + fingerprint([owner, pid]))
    # Flat preview directories were used before the per-project layout.
    scenes = {s['id'] for s in project['scenes']} | {j.get('sceneId') for j in jobs}
    if (store.config.data / 'tasks/mix-preview').is_dir():
        for sid in filter(None, scenes):
            for basis in ('source', 'result'):
                for solo in ('', 'origin', 'voice', 'ambience', 'music'):
                    paths.add('tasks/mix-preview/' + fingerprint([owner, pid, sid, basis, solo]))
    languages = {'auto', *(j.get('request', {}).get('speechLanguage', 'auto') for j in jobs)}
    digests = set()
    for row in media:
        asset, name, digest = row['id'], row['path'], row['sha256']
        if Path(name).stem != asset or not re.fullmatch(r'[0-9a-f-]+\.[a-z0-9]+', name):
            raise HTTPException(409, 'Проверьте имя файла в хранилище проекта.')
        paths.update(('media/' + name, 'tasks/source-frames/' + asset))
        digests.add(digest)
        db.execute('DELETE FROM media WHERE id=? AND owner=?', (asset, owner))
    for digest in digests:
        if not re.fullmatch('[a-f0-9]{64}', digest):
            continue
        if not db.execute('SELECT 1 FROM media WHERE sha256=?', (digest,)).fetchone():
            paths.add('tasks/waveforms/' + digest + '.json')
        if not db.execute('SELECT 1 FROM media WHERE owner=? AND sha256=?', (owner, digest)).fetchone():
            paths.add('tasks/speech-cache/' + fingerprint([owner, digest]))
            for language in languages:
                paths.add('tasks/speech-cache/' + speech_cache_name(owner, digest, store.config.runtime, language))
    db.executemany('INSERT OR IGNORE INTO file_cleanup VALUES(?,?,?)',
                   ((owner, pid, path) for path in paths if running or (store.config.data / path).exists()))


def remove_queued_files(store, owner, project_id):
    with store.connect() as db:
        db.execute('DELETE FROM cleanup_leases WHERE expires<=?', (now(),))
        rows = db.execute('''SELECT f.* FROM file_cleanup f WHERE (? IS NULL OR (owner=? AND project=?))
                     AND NOT EXISTS(SELECT 1 FROM cleanup_leases l WHERE l.owner=f.owner AND l.project=f.project)''',
                          (owner, owner, project_id)).fetchall()
    root = store.config.data.resolve()
    completed = []
    for row in rows:
        path = root / row['path']
        if path.resolve() != path or not any(path.is_relative_to(root / base) and path != root / base
                                              for base in ('media', 'tasks')):
            continue
        try:
            parts = path.relative_to(root).parts
            folder = (len(parts) == 2 and parts[0] == 'tasks' and UUID.fullmatch(parts[1])) or (
                len(parts) == 3 and parts[0] == 'tasks' and
                ((parts[1] == 'source-frames' and UUID.fullmatch(parts[2])) or
                 (parts[1] in ('mix-preview', 'speech-cache', 'take-strips') and re.fullmatch('[0-9a-f]{64}', parts[2]))))
            if folder and path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink(missing_ok=True)
            completed.append((row['owner'], row['project'], row['path']))
        except FileNotFoundError:
            completed.append((row['owner'], row['project'], row['path']))
        except OSError:
            # Windows may keep a playing video open until the next poll.
            continue
    if completed:
        with store.transaction() as db:
            db.executemany('DELETE FROM file_cleanup WHERE owner=? AND project=? AND path=?', completed)


def drain_cleanup(store, owner=None, project_id=None):
    with store.cache_lock:
        if not store.cache_readers:
            remove_queued_files(store, owner, project_id)
    with store.connect() as db:
        return db.execute('SELECT count(*) FROM file_cleanup WHERE (? IS NULL OR (owner=? AND project=?))',
                          (owner, owner, project_id)).fetchone()[0]


def delete_project(store, owner, project_id, token):
    # Cache requests admitted after commit must read the new project and media state.
    with store.cache_lock, store.transaction() as db:
        already_deleted = db.execute('SELECT 1 FROM deleted_projects WHERE owner=? AND project=?', (owner, project_id)).fetchone()
        if not already_deleted:
            preview, w, project, jobs, media = deletion_plan(store, db, owner, project_id)
            if preview['token'] != token:
                raise HTTPException(409, 'Состав проекта изменился. Проверьте обновлённые данные и подтвердите удаление.')
            db.execute("""INSERT INTO cleanup_leases SELECT id,owner,?,lease,lease_until FROM jobs
                       WHERE owner=? AND json_extract(document,'$.projectId')=? AND lease IS NOT NULL AND lease_until>?""",
                       (project_id, owner, project_id, now()))
            queue_files(store, db, owner, project, jobs, media, preview['running'] or store.cache_readers)
            db.execute('DELETE FROM project_media WHERE owner=? AND project=?', (owner, project_id))
            db.execute("DELETE FROM jobs WHERE owner=? AND json_extract(document,'$.projectId')=?", (owner, project_id))
            w['projects'] = [p for p in w['projects'] if p['id'] != project_id]
            custom = {s.get('id') for s in project.get('customStyles', [])}
            for remaining in w['projects']:
                custom.difference_update(s.get('id') for s in remaining.get('customStyles', []))
            w['favorites'] = [style for style in w['favorites'] if style not in custom]
            same_name = any(p['name'] == project['name'] for p in w['projects'])
            w['log'] = [e for e in w['log'] if e.get('projectId') != project_id and
                        (e.get('projectId') or same_name or e.get('project') != project['name'])]
            if not any(p['id'] == w['active'] for p in w['projects']):
                w['active'] = w['projects'][0]['id'] if w['projects'] else ''
            db.execute('INSERT INTO deleted_projects VALUES(?,?)', (owner, project_id))
            store.write_workspace(owner, w, db)
    return {'pendingFiles': drain_cleanup(store, owner, project_id)}
