"""Ordered project frame inventory and review state."""
from fastapi import HTTPException

from .store import blocks_generation, now, public_job
from .studio import bound_looks, fingerprint, key_for, ref, selected_key


def character_shot(project, scene):
    """Live action creation, without a source video. Never guess a cast from the prose."""
    if (project.get('mode') != 'create' or project.get('reshoot') is not None or
            project.get('workMode') not in ('photo-prompt', 'photo-audio-prompt', 'photo-audio') or
            (scene.get('style') or project.get('style')) not in ('model-default', 'photorealism', '', None)):
        return False
    from .voice_picture import visible_line
    cues = (scene.get('dialogue') or {}).get('cues', [])
    visible = {c['character'] for c in cues if c.get('character') and c.get('speaker') == 'on'
               and c.get('kind', 'speech') == 'speech' and visible_line(c)}
    return any(v.get('kind') == 'Персонаж' and (scene.get('bindings', {}).get(v['id']) or
               v['id'] in visible or v['name'] in visible) for v in project.get('visuals', []))


def opening_context(project, scene):
    # A trim or a new recording doesn't change the picture. Changing the cast or costume does.
    return fingerprint([project.get('aspectRatio'), scene.get('style') or project.get('style'),
                        sorted((v['id'], look['id'], look['image']) for v, look in bound_looks(project, scene)),
                        (scene.get('direction') or {}).get('costumes', {})])


def current_review(project, scene, slot, image):
    review = (key_for(scene, slot) or {}).get('review')
    if not image or not review or review.get('image') != image:
        return None
    if slot == 'first' and character_shot(project, scene) and review.get('context') != opening_context(project, scene):
        return None
    return review


def check_character_opening(project, scene, pending):
    """Block the paid step until the exact selected opening has been viewed."""
    if not character_shot(project, scene):
        return {}
    first = selected_key(scene, 'first')
    if pending:
        return dict(characterOpening='pending', reason='Дождитесь начального кадра и проверьте его перед созданием видео.')
    if not first:
        return dict(characterOpening='missing', needsVisualKeyframe=True,
                    reason='Для сцены с персонажем нужен начальный кадр. Образ задаёт внешность, а кадр — свет, ракурс и фактуру лица.')
    if not current_review(project, scene, 'first', first):
        return dict(characterOpening='review', reason='Проверьте начальный кадр перед созданием видео.')
    return dict(characterOpening='reviewed')


def frame_slots(scene):
    for slot, frame in [('first', scene['keys']['first']), ('last', scene['keys']['last'])]:
        yield slot, frame
    for frame in scene.get('middleKeys', []):
        suffix = frame.get('id') or ('source-' + str(frame['sourceIndex']) if 'sourceIndex' in frame else 'at-' + str(frame['at']))
        yield 'middle:' + suffix, frame


def contact_sheet(workspace, project, scene_ids=None):
    history = {}
    for job in workspace['jobs']:
        if job['projectId'] == project['id'] and job['kind'] == 'image' and job['spec'].get('slot'):
            history.setdefault((job['sceneId'], job['spec']['slot']), []).append(job)
    scenes = []
    counts = dict(total=0, ready=0, generated=0, reviewed=0)
    for scene in project['scenes']:
        if scene_ids is not None and scene['id'] not in scene_ids:
            continue
        items = []
        for slot, frame in frame_slots(scene):
            image = frame['image']
            ready = bool(selected_key(scene, slot) if slot in ('first', 'last') else image)
            attempts = history.get((scene['id'], slot), [])
            generated = bool(ready and image and any(job.get('output') == image for job in attempts))
            review = current_review(project, scene, slot, image) if ready else None
            reviewed = bool(review)
            attempt = next((job for job in attempts if blocks_generation(job)), attempts[0] if attempts else None)
            item = dict(slot=slot, image=image, ready=ready, generated=generated,
                        prompt=frame.get('prompt', ''), review=review if reviewed else None)
            if 'at' in frame:
                item['at'] = frame['at']
            if attempt:
                item['job'] = public_job(attempt)
            items.append(item)
            counts['total'] += 1
            counts['ready'] += ready
            counts['generated'] += generated
            counts['reviewed'] += reviewed
        renderable = any(item['image'] for item in items) or scene.get('source') or scene.get('sketch') or scene['frames'] or scene.get('takeId')
        scenes.append(dict(id=scene['id'], name=scene['name'], seconds=scene['seconds'], revision=scene['revision'],
                           frames=items, renderable=bool(renderable)))
    return dict(projectId=project['id'], aspectRatio=project.get('aspectRatio', '16:9'), scenes=scenes, counts=counts)


def review_frame(media, account, project, scene, slot, image, checked, source):
    frame = key_for(scene, slot)
    selected = selected_key(scene, slot) if slot in ('first', 'last') else (frame or {}).get('image')
    if not frame or not image or selected != image:
        raise HTTPException(409, 'Кадр изменился. Откройте его заново.')
    if checked:
        media.path(account, ref(image))
        frame['review'] = dict(image=image, at=now(), by=source)
        if slot == 'first' and character_shot(project, scene):
            frame['review']['context'] = opening_context(project, scene)
    else:
        frame.pop('review', None)
