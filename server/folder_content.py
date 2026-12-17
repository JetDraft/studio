"""Canonical production references shared by the episodes of a folder."""

from collections import defaultdict
from copy import deepcopy
from unicodedata import normalize
from uuid import NAMESPACE_URL, uuid5

from .shared_visuals import copied_look_ids


SOUND_ROLES = ('ambience', 'effect', 'music')


def folder_for(workspace, folder_id):
    return next((folder for folder in workspace.get('projectFolders', []) if folder['id'] == folder_id), None)


def content_for(folder):
    return folder.setdefault('content', {'visuals': [], 'sounds': []})


def visual_key(visual):
    return visual['kind'], ' '.join(normalize('NFKC', visual['name']).casefold().split())


def content_id(folder, group, *parts):
    return str(uuid5(NAMESPACE_URL, '|'.join(('kontrplan', folder['id'], group, *parts))))


def origin(project):
    return {'projectId': project['id'], 'episode': project['name']}


def project_visual(visual, asset):
    return deepcopy(asset) | {'id': visual['id'], 'folderVisualId': asset['id']} | (
        {'sharedFrom': visual['sharedFrom']} if visual.get('sharedFrom') else {})


def visual_fields(visual):
    return {key: entry for key, entry in visual.items() if key not in ('id', 'folderVisualId', 'sharedFrom')}


def add_visual(folder, project, visual):
    """Adopt a local visual, preserving all its variant IDs and any distinct recorded voice."""
    visuals = content_for(folder)['visuals']
    key = visual_key(visual)
    asset = next((item for item in visuals if visual_key(item) == key), None)
    if asset is None:
        asset = deepcopy(visual_fields(visual)) | {'id': content_id(folder, 'visual', *key), 'looks': []}
        visuals.append(asset)
    voice = visual.get('voice')
    if voice and not asset.get('voice'):
        asset['voice'] = deepcopy(voice)
    available = {look['id'] for look in asset['looks']}
    for look in visual['looks']:
        if look['id'] not in available:
            variant = deepcopy(look)
            variant.setdefault('origin', origin(project))
            if voice and voice != asset.get('voice'):
                variant.setdefault('voice', deepcopy(voice))
            asset['looks'].append(variant)
    visual['folderVisualId'] = asset['id']
    return asset


def add_sound(folder, project, sound):
    sounds = content_for(folder)['sounds']
    if sound.get('url'):
        existing = next((item for item in sounds if item.get('url') == sound['url'] and item['role'] == sound['role']), None)
        if existing:
            return existing
    entry = dict(sound)
    entry.setdefault('origin', origin(project))
    sounds.append(entry)
    return entry


def collect_sources(folder, project):
    # Existing approved beds become reusable recordings. Their placement in the edit is preserved.
    bed = project.get('musicBed') or {}
    if bed.get('url'):
        add_sound(folder, project, dict(id=content_id(folder, 'music', bed['url']), role='music',
            name=bed.get('name') or 'Музыка фильма', url=bed['url']))
    for scene in project['scenes']:
        for track, role in (('ambience', 'ambience'), ('music', 'music')):
            layer = scene['mix'].get(track) or {}
            if layer.get('url'):
                add_sound(folder, project, dict(id=content_id(folder, role, layer['url']), role=role,
                    name=layer.get('name') or scene['name'], url=layer['url'], context=scene['name']))
    content = content_for(folder)
    sources = content.setdefault('sources', [])
    source_urls = {file['url'] for file in sources}
    sound_urls = {sound.get('url') for sound in content['sounds']}
    for visual in content['visuals']:
        for item in (visual, *visual['looks']):
            sound_urls.add((item.get('voice', {}).get('sample') or {}).get('url'))
            sound_urls.update(trial['url'] for trial in item.get('voiceTrials', []))
    for file in (project.get('wizard') or {}).get('attachments', []):
        if file.get('mime', '').startswith('audio/') and file['url'] not in sound_urls:
            add_sound(folder, project, dict(id=content_id(folder, 'effect', file['url']), role='effect',
                name=file['name'], url=file['url']))
            sound_urls.add(file['url'])
        if file.get('mime', '').startswith('image/') and file['url'] not in source_urls:
            sources.append(dict(file, origin=origin(project)))
            source_urls.add(file['url'])


def materialize(workspace, previous=None):
    """Resolve stored links and propagate shared changes through affected scene inputs."""
    folders = {folder['id']: folder for folder in workspace.get('projectFolders', [])}
    assets = {fid: {visual['id']: visual for visual in folder.get('content', {}).get('visuals', [])}
              for fid, folder in folders.items()}
    old_projects = {p['id']: p for p in (previous or {}).get('projects', [])}
    for project in workspace['projects']:
        folder_id = project.get('folderId')
        index = assets.get(folder_id, {})
        folder = folders.get(folder_id)
        sounds = {sound['id']: sound for sound in (folder or {}).get('content', {}).get('sounds', [])}
        affected = {}
        old_actors = {v['id']: v for v in old_projects.get(project['id'], {}).get('visuals', [])}
        for position, visual in enumerate(project['visuals']):
            if (asset := index.get(visual.get('folderVisualId'))) is None:
                continue
            updated = project_visual(visual, asset)
            project['visuals'][position] = updated
            if 'looks' in visual and updated != visual:
                fields = ('image', 'name', 'description')
                before = {look['id']: tuple(look.get(key) for key in fields) for look in visual['looks']}
                after = {look['id']: tuple(look.get(key) for key in fields) for look in updated['looks']}
                changed = {key for key in before.keys() | after.keys() if before.get(key) != after.get(key)}
                renamed = any(visual.get(key) != updated.get(key) for key in ('name', 'kind'))
                # A copied episode may have fresh local look IDs. Recover only unambiguous
                # matches to the same media. Never resurrect a removed library variant.
                aliases = {}
                if old_actors.get(visual['id'], {}).get('folderVisualId') != asset['id']:
                    aliases = copied_look_ids(visual, updated, project['scenes'], strict=previous is not None)
                affected[visual['id']] = (set(after), changed, renamed, aliases)
        old_scenes = {s['id']: s for s in old_projects.get(project['id'], {}).get('scenes', [])}
        for scene in project['scenes']:
            for visual_id, look_id in list(scene['bindings'].items()):
                if visual_id not in affected:
                    continue
                available, changed, renamed, aliases = affected[visual_id]
                if look_id in aliases:
                    scene['bindings'][visual_id] = aliases[look_id]
                elif look_id not in available:
                    del scene['bindings'][visual_id]
                if previous and (look_id in changed or renamed):
                    old = old_scenes.get(scene['id'])
                    if old is None or scene['revision'] == old['revision']:
                        scene['revision'] += 1
            if folder:
                if 'soundBindings' in scene:
                    scene['folderSounds'] = [
                        {**sounds[binding['soundId']], 'at': binding.get('at', 0), 'gain': binding.get('gain', .35),
                         **({'offset': binding['offset']} if 'offset' in binding else {})}
                        for binding in scene['soundBindings'] if binding['soundId'] in sounds]


def load_folder_content(workspace, previous=None):
    """Read legacy episodes into the folder library without invalidating saved IDs."""
    folders = {folder['id']: folder for folder in workspace.get('projectFolders', [])}
    legacy_folders = {fid for fid, folder in folders.items() if 'content' not in folder}
    origins = {}
    sources = []
    for project in workspace['projects']:
        folder = folders.get(project.get('folderId'))
        if not folder:
            continue
        legacy = any(not v.get('folderVisualId') and not v.get('sharedFrom') for v in project['visuals'])
        if legacy or folder['id'] in legacy_folders:
            sources.append((folder, project))
        for visual in project['visuals']:
            if not visual.get('folderVisualId') and not visual.get('sharedFrom'):
                add_visual(folder, project, visual)
            if visual.get('folderVisualId') and not visual.get('sharedFrom'):
                origins[project['id'], visual['id']] = (folder['id'], visual['folderVisualId'])
    for project in workspace['projects']:
        for visual in project['visuals']:
            if (source := visual.get('sharedFrom')) and not visual.get('folderVisualId'):
                match = origins.get((source['projectId'], source['visualId']))
                if match and match[0] == project.get('folderId'):
                    visual['folderVisualId'] = match[1]
    materialize(workspace, previous)
    for folder, project in sources:
        collect_sources(folder, project)


def sync_folder_content(workspace, previous):
    """Apply edits from episode views once, then rebuild every view from the same library."""
    old_projects = {p['id']: p for p in previous['projects']}
    folders = {folder['id']: folder for folder in workspace.get('projectFolders', [])}
    for project in workspace['projects']:
        folder = folders.get(project.get('folderId'))
        old = old_projects.get(project['id'], {})
        old_visuals = {visual['id']: visual for visual in old.get('visuals', [])}
        moved = old.get('folderId') != project.get('folderId')
        if not folder:
            for visual in project['visuals']:
                visual.pop('folderVisualId', None)
            # A detached episode retains the resolved recordings needed for playback.
            for scene in project['scenes']:
                if moved:
                    scene.pop('soundBindings', None)
            continue
        content = content_for(folder)
        sounds = {sound['id'] for sound in content['sounds']}
        index = {asset['id']: asset for asset in content['visuals']}
        if moved:
            for scene in project['scenes']:
                for sound in scene.get('folderSounds', []):
                    if sound['id'] not in sounds:
                        entry = {k: v for k, v in sound.items() if k not in ('at', 'gain', 'offset')}
                        reused = add_sound(folder, project, entry)
                        bindings = scene.setdefault('soundBindings', [])
                        if not any(binding['soundId'] == sound['id'] for binding in bindings):
                            bindings.append({'soundId': sound['id'], 'at': sound.get('at', 0), 'gain': sound.get('gain', .35),
                                             'offset': sound.get('offset', 0)})
                        for binding in bindings:
                            if binding['soundId'] == sound['id']:
                                binding['soundId'] = reused['id']
                        sounds.add(reused['id'])
        for visual in project['visuals']:
            link = visual.get('folderVisualId')
            if (asset := index.get(link)) is None:
                if link or not visual.get('sharedFrom'):
                    asset = add_visual(folder, project, visual)
                    index[asset['id']] = asset
                continue
            baseline = old_visuals.get(visual['id'])
            if baseline is None or moved:
                continue
            # Only fields edited in this view are written. Other episode views may still hold
            # the old value when a job or an API action has updated the shared entry.
            fields, before = visual_fields(visual), visual_fields(baseline)
            for field in fields.keys() | before.keys():
                if fields.get(field) == before.get(field):
                    continue
                if field in fields:
                    asset[field] = deepcopy(fields[field])
                else:
                    asset.pop(field, None)
            for look in asset['looks']:
                look.setdefault('origin', origin(project))
    load_folder_content(workspace, previous)
    for project in workspace['projects']:
        if folder := folders.get(project.get('folderId')):
            collect_sources(folder, project)


def strip_folder_content(workspace):
    for project in workspace['projects']:
        project['visuals'] = [
            {key: v[key] for key in ('id', 'folderVisualId', 'sharedFrom') if key in v}
            if v.get('folderVisualId') else v for v in project['visuals']]
        if project.get('folderId'):
            for scene in project['scenes']:
                scene.pop('folderSounds', None)


def save_voice_trial(workspace, project, job):
    folder = folder_for(workspace, project.get('folderId')) if project else None
    if not folder or not job.get('output') or job.get('audioVersionDeletedAt'):
        return False
    target = job.get('voiceSampleTarget') or {}
    local = next((visual for visual in project['visuals'] if visual['id'] == target.get('visualId')), None)
    asset = next((item for item in content_for(folder)['visuals'] if local and item['id'] == local.get('folderVisualId')), None)
    if not asset or target.get('folderVisualId', asset['id']) != asset['id']:
        return False
    if look_id := target.get('lookId'):
        asset = next((look for look in asset['looks'] if look['id'] == look_id), None)
        if not asset:
            return False
    trials = asset.setdefault('voiceTrials', [])
    if any(item['id'] == job['id'] for item in trials):
        return False
    trials.append({'id': job['id'], 'url': job['output'], 'language': target['language'],
                   'description': job['spec'].get('style', ''), 'text': job['spec'].get('script', ''),
                   'time': job.get('finishedAt') or job.get('time', 0),
                   'origin': origin(project), **{key: target[key] for key in ('preset', 'source') if target.get(key)}})
    return True


def load_voice_trials(workspace):
    projects = {project['id']: project for project in workspace['projects']}
    changed = False
    for job in reversed(workspace['jobs']):
        if job['kind'] == 'voice-sample' and job['status'] == 'done':
            changed |= save_voice_trial(workspace, projects.get(job['projectId']), job)
    if changed:
        materialize(workspace)


def plan_sound(workspace, project, body, settings, config):
    from fastapi import HTTPException

    from .model_catalog import ACE_STEP, profile_ready, role_id, snapshot_profile
    from .providers import AMBIENCE_MODEL, MUSIC_MODEL, audio_duration_ms, effect_options, quote
    from .soundtrack import soundtrack_settings
    from .store import blocks_generation

    folder = folder_for(workspace, project.get('folderId'))
    sound = next((item for item in (folder or {}).get('content', {}).get('sounds', [])
                  if item['id'] == body.get('soundId')), None)
    if not sound:
        raise HTTPException(404, 'Звук не найден в папке проекта.')
    if sound.get('url'):
        raise HTTPException(409, 'Запись уже есть в библиотеке папки.')
    if not sound.get('description'):
        raise HTTPException(400, 'Опишите звук для генерации.')
    target = {'folderId': folder['id'], 'soundId': sound['id'], 'url': sound.get('url'),
              'description': sound['description'], 'role': sound['role'], 'seconds': sound.get('seconds')}
    if any(job.get('folderSoundTarget', {}).get('folderId') == folder['id']
           and job['folderSoundTarget'].get('soundId') == sound['id'] and blocks_generation(job)
           for job in workspace['jobs']):
        raise HTTPException(409, 'Звук уже готовится для этой папки.')
    music = sound['role'] == 'music'
    if 'model' in body:
        settings = soundtrack_settings(settings, {'musicModel' if music else 'effectsModel': body['model']})
    model = role_id(settings, 'music' if music else 'effects', MUSIC_MODEL if music else AMBIENCE_MODEL)
    if not profile_ready(settings, model):
        raise HTTPException(409, 'Подключите модель звука в настройках студии.')
    profile = snapshot_profile(settings, model)
    template = (profile or {}).get('templateId', model)
    requested = sound.get('seconds', 3 if sound['role'] == 'effect' else 12)
    if type(requested) not in (int, float) or not .5 <= requested <= 600:
        raise HTTPException(400, 'Проверьте длительность.')
    duration_ms = audio_duration_ms(template, round(requested * 1000))
    seconds = duration_ms / 1000
    request = dict(model=model, prompt=sound['description'], durationMs=duration_ms,
                   audioRole=sound['role'], soundtrack=True, designed=True, loop=sound['role'] == 'ambience')
    if template == ACE_STEP:
        from .film_music import tempo
        request['bpm'] = tempo(body)
    elif not music:
        request.update(effect_options(body))
    return dict(kind='audio', projectId=project['id'], sceneId='', revision=0,
                name=sound['name'] + ' · звук папки', provider=profile['adapter'] if profile else 'fal',
                folderSoundTarget=target, request=request, quote=quote('audio', request, settings, config.runtime),
                spec=dict(kind='audio', model=model, seconds=seconds, audioRole=sound['role'],
                          resolution=project['resolution'], script=sound['description'], style='', start='', end='', refs=[]),
                **({'modelProfile': profile} if profile else {}))


def catalog(workspace, folder):
    content = folder.get('content', {})
    appearances, sounds = defaultdict(list), defaultdict(list)
    for project in workspace['projects']:
        if project.get('folderId') != folder['id']:
            continue
        visuals = {visual['id']: visual for visual in project['visuals']}
        for scene in project['scenes']:
            bindings = [(visuals.get(visual_id), look_id) for visual_id, look_id in scene['bindings'].items()]
            places = sorted({visual['name'] for visual, _ in bindings if visual and visual['kind'] == 'Фон'})
            use = origin(project) | {'sceneId': scene['id'], 'scene': scene['name'], 'places': places}
            for visual, look_id in bindings:
                if visual and visual.get('folderVisualId'):
                    appearances[visual['folderVisualId'], look_id].append(use)
            for binding in scene.get('soundBindings', []):
                sounds[binding['soundId']].append(use)
    return {'id': folder['id'], 'name': folder['name'], 'sources': content.get('sources', []),
            'visuals': [visual | {'looks': [look | {'uses': appearances[visual['id'], look['id']]}
                                            for look in visual['looks']]} for visual in content.get('visuals', [])],
            'sounds': [sound | {'uses': sounds[sound['id']]} for sound in content.get('sounds', [])]}
