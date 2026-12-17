"""Editable, camera-space-independent staging shared by the project and the H3 motion input."""
import json
import re
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .frame_review import frame_slots
from .directing import direction_text
from .studio import bound_looks, fingerprint, prompt_looks, ref


ROLE = 'frame-composition'
VIEWS = ('clay', 'outline')
Scalar = Annotated[float, Field(ge=-1000, le=1000, allow_inf_nan=False)]
Vector = tuple[Scalar, Scalar, Scalar]
Identifier = Annotated[str, Field(pattern=r'^[A-Za-z][A-Za-z0-9_-]{0,47}$')]
Time = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
JOINTS = ('head', 'torso', 'leftArm', 'rightArm', 'leftForearm', 'rightForearm',
          'leftThigh', 'rightThigh', 'leftShin', 'rightShin')


class Data(BaseModel):
    model_config = ConfigDict(extra='forbid')


class Object(Data):
    id: Identifier
    kind: Literal['group', 'box', 'sphere', 'cylinder', 'torus', 'person', 'hand', 'star']
    position: Vector
    size: Vector
    rotation: Vector = (0, 0, 0)
    shade: float = Field(.55, ge=.05, le=.95)
    parent: Identifier | None = None
    fixed: bool = False


class Camera(Data):
    at: Time
    eye: Vector
    target: Vector
    fov: float = Field(45, ge=10, le=110)


class Pose(Data):
    at: Time
    position: Vector | None = None
    rotation: Vector | None = None


class Track(Data):
    target: str = Field(min_length=1, max_length=70)
    keys: list[Pose] = Field(min_length=1, max_length=48)


class Stage(Data):
    location: str = Field(min_length=1, max_length=120)
    description: str = Field(min_length=1, max_length=1200)
    objects: list[Object] = Field(min_length=1, max_length=80)
    camera: list[Camera] = Field(min_length=1, max_length=24)
    tracks: list[Track] = Field(default_factory=list, max_length=96)

    @model_validator(mode='after')
    def validate_scene(self):
        objects = {o.id: o for o in self.objects}
        if len(objects) != len(self.objects) or any(min(o.size) <= 0 for o in self.objects):
            raise ValueError('Проверьте размеры и идентификаторы объектов.')
        for obj in self.objects:
            parent, seen = obj.parent, {obj.id}
            while parent:
                if parent not in objects or parent in seen:
                    raise ValueError('Неверная иерархия объектов.')
                seen.add(parent)
                parent = objects[parent].parent
        available = set(objects)
        available.update(o.id + '.' + j for o in self.objects if o.kind == 'person' for j in JOINTS)
        if any(t.target not in available for t in self.tracks) or len({t.target for t in self.tracks}) != len(self.tracks):
            raise ValueError('Движение ссылается на неизвестный или повторяющийся объект.')
        if any(t.target in objects and objects[t.target].fixed for t in self.tracks):
            raise ValueError('Подвижный объект помечен как неподвижная часть декорации.')
        for keys in (self.camera, *(t.keys for t in self.tracks)):
            if any(a.at >= b.at for a, b in zip(keys, keys[1:])):
                raise ValueError('Метки времени должны идти по порядку.')
        if any(c.eye == c.target for c in self.camera) or any(k.position is None and k.rotation is None for t in self.tracks for k in t.keys):
            raise ValueError('Нужны направление камеры и значения анимации.')
        return self


def shot_input(project, scene):
    frames = []
    for slot, frame in frame_slots(scene):
        at = 0 if slot == 'first' else float(scene['seconds']) if slot == 'last' else float(frame['at'])
        if frame.get('chosen') is False:
            continue
        if frame.get('image') or frame.get('prompt'):
            frames.append(dict(at=at, image=frame.get('image', ''), text=frame.get('prompt', '')))
    frames.sort(key=lambda frame: frame['at'])
    looks = [dict(id=v.get('folderVisualId') or v['id'], kind=v['kind'], name=v['name'], look=look['name'], image=look.get('image', ''))
             for v, look in prompt_looks(project, scene)]
    for item in scene.get('frameReferences', []):
        if item.get('image'):
            looks.append(dict(name=item.get('label', ''), image=item['image']))
    result = dict(id=scene['id'], name=scene['name'], seconds=float(scene['seconds']), aspect=project.get('aspectRatio', '16:9'),
                  script=scene.get('script', ''), cues=(scene.get('dialogue') or {}).get('cues', []),
                  speech=(scene.get('mix', {}).get('voice') or {}).get('url', ''), frames=frames, looks=looks)
    if staging := direction_text(scene, 'video', project):
        result['staging'] = staging
    if sounds := scene.get('folderSounds') or scene.get('soundBindings'):
        result['soundMarks'] = [{k: sound[k] for k in ('soundId', 'name', 'at', 'offset', 'description') if k in sound}
                                for sound in sounds]
    if offset := (scene.get('mix', {}).get('voice') or {}).get('offset'):
        result['speechOffset'] = float(offset)
    return result


def source_key(project, scene):
    return fingerprint(shot_input(project, scene))


def previous_key(project, scene):
    index = next(i for i, item in enumerate(project['scenes']) if item['id'] == scene['id'])
    return source_key(project, project['scenes'][index - 1]) if index else ''


def current(project, scene, guide):
    return guide.get('sourceKey') == source_key(project, scene) and (
        'previousShot' not in guide or guide['previousShot'] == previous_key(project, scene))


def guide_status(project):
    previous = ''
    result = {}
    for scene in project['scenes']:
        key = source_key(project, scene)
        if guide := scene.get('motionGuide'):
            result[scene['id']] = guide.get('sourceKey') == key and guide.get('previousShot', previous) == previous
        previous = key
    return result

def plan_job(project, body, settings, history):
    from .model_catalog import role_id, snapshot_profile
    from .routes import target_scene_ids
    from .store import blocks_generation

    ids = target_scene_ids(project, dict(body, sceneIds=[body['sceneId']]) if body.get('sceneId') else body)
    scenes = [s for s in project['scenes'] if ids is None or s['id'] in ids]
    if not scenes:
        raise HTTPException(400, 'Добавьте сцену в проект.')
    targets = [shot_input(project, s) for s in scenes]
    if any(not (s['script'].strip() or s['frames']) for s in targets):
        raise HTTPException(409, 'Для каждой схемы нужен сценарий или ключевой кадр.')
    if any(j['kind'] == 'motion' and j['projectId'] == project['id'] and blocks_generation(j) for j in history):
        raise HTTPException(409, 'Проверьте текущее задание схемы движения в очереди.')
    model = role_id(settings, ROLE)
    profile = snapshot_profile(settings, model) if model else None
    if not profile:
        raise HTTPException(409, 'Подключите модель «Фигуры и предметы исходного кадра» для постановки движения.')
    positions = [s['id'] for s in project['scenes']]
    existing = {s['id']: s['motionGuide']['plan'] for s in project['scenes'] if s.get('motionGuide', {}).get('plan')}
    locations = {s['id']: [v.get('folderVisualId') or v['id'] for v, _ in bound_looks(project, s) if v['kind'] == 'Фон']
                 for s in project['scenes']}
    return dict(kind='motion', projectId=project['id'], sceneId='', revision=0, name=project['name'] + ' · схема движения',
                inferenceProfiles={ROLE: profile}, request=dict(targets=targets, order=positions, existing=existing, locations=locations,
                previousShots={s['id']: previous_key(project, s) for s in scenes},
                previousGuides={s['id']: fingerprint(s.get('motionGuide')) for s in scenes},
                overview=[dict(id=s['id'], name=s['name'], script=s.get('script', '')[:800]) for s in project['scenes']],
                note=body.get('motionNote', '')), spec=dict(kind='motion', model=model, resolution=project['resolution'],
                seconds=sum(s['seconds'] for s in targets), script='', start='', end='', style='', refs=[]))


DIRECTOR = """Stage ONE shot of a film as finite JSON data, using the screenplay, keyframe images and the continuity context.
Return only an object containing location, description (in Russian), objects, camera and tracks. No code.
World units are metres, Y up, camera looks toward its target. X goes right when looking along +Z.
Screen the first AND following framed views: match camera height, focal length, scale, poses, near/far order and crop.
Use the same location name, world axes, object IDs, sizes and fixed locations when the same set returns.
Mark stationary walls and fixed fittings fixed:true. Keep a moving door or lever under a stationary hinge.
Retain character proportions, occupied hands, and the previous end pose for continuous action. A deliberate cut can change camera.
Build a readable, economical 3D set out of untextured solids. Use camera and body motion when called for. Give meaningful events
their exact time relative to the shot. A close-up should fill the view with its subject. Return several key poses through a gesture.
objects: [{id,kind,position:[x,y,z],size:[width,height,depth],rotation:[x,y,z],shade,parent}]. IDs short ASCII names starting
with a letter. Rotation is in degrees. Omit parent for world objects. Children use parent-local coordinates in metres. For a hinged
prop, use an unrotated group at its pivot (size [1,1,1]); parent the visible meshes to it. Animate the group around a single axis.
Orient the visible cylinder separately from the pivot. Verify screen displacement at the furthest end of the lever. Kinds group
(invisible transform), box, sphere, cylinder, torus
(ring in XZ), star (five points in XY), hand (palm upright), person. Most objects are centred. A person origin is at the feet,
default frontal direction +Z, size is full body width/height/depth. Shade is gray .05-.95; distinguish overlapping features.
camera: [{at:0,eye:[x,y,z],target:[x,y,z],fov:42}], one or more camera keys; fov is vertical degrees.
tracks: [{target:"objectId",keys:[{at:0,position:[x,y,z],rotation:[x,y,z]},...]}]. At is a FRACTION from 0 to 1 for all tracks,
in strictly increasing order. Position and rotation are absolute local values. Supply only the channels you animate.
For people target joints as e.g. nina.head or nina.rightForearm. Joints: head, torso, leftArm, rightArm, leftForearm, rightForearm,
leftThigh, rightThigh, leftShin, rightShin. Left/right are anatomical; use rotation for joints. No empty key or missing target.
Maintain visible silhouettes; visible artwork describes composition but supply simple proxy geometry throughout."""


def direct(engine, row, context, shot, continuity):
    from .assistant_files import image_input
    from .inference import director_call
    from .voiceover import fal_step
    from .prompts import ROUTER_MODEL

    req = row['value']['request']
    frames = [f for f in shot['frames'] if f['image']]
    if len(frames) > 8:
        frames = [frames[round(i * (len(frames) - 1) / 7)] for i in range(8)]
    pictures = [(f['image'], f"кадр в {f['at']:g} с") for f in frames]
    pictures.extend((v['image'], v['name']) for v in shot['looks'] if v.get('image') and v['image'] not in {p[0] for p in pictures})
    pictures = pictures[:12]
    overview = req['overview']
    if len(overview) > 36:
        index = req['order'].index(shot['id'])
        overview = [item if abs(i-index) <= 2 else dict(name=item['name'], script=item['script'][:96]) for i, item in enumerate(overview)]
    prompt = json.dumps(dict(shot=shot, film=overview, imagesInOrder=[label for _, label in pictures],
                             earlierSets=continuity, previousVersion=req['existing'].get(shot['id']), direction=req['note']),
                        ensure_ascii=False)
    body = dict(model=ROUTER_MODEL, temperature=0, max_tokens=9000, system_prompt=DIRECTOR, prompt=prompt,
                image_urls=[image_input(engine.media.path(row['owner'], ref(url)))['image_url'] for url, _ in pictures])
    reply = director_call(engine, row, context, ROLE, 'motion-' + shot['id'], fal_step, 'openrouter/router/vision', body)
    return Stage.model_validate_json(re.sub(r'^```(?:json)?\s*|\s*```$', '', reply['output'].strip())).model_dump(mode='json', exclude_none=True)

def retain_set(plan, earlier):
    previous = {o['id']: o for stage in earlier if stage['location'] == plan['location'] for o in stage['objects']}
    for obj in plan['objects']:
        old = previous.get(obj['id'])
        if not old or obj['kind'] != old['kind'] or obj.get('parent') != old.get('parent'):
            continue
        if old.get('fixed') and obj.get('fixed'):
            for field in ('size', 'position', 'rotation'):
                obj[field] = old.get(field, [0, 0, 0])
        elif obj['kind'] == 'person':
            obj['size'] = old['size']
    return plan


def can_apply(project, scene, request, guide):
    expected = request.get('previousGuides', {})
    stored = scene.get('motionGuide')
    return current(project, scene, guide) and (
        scene['id'] not in expected or expected[scene['id']] == fingerprint(stored) or stored == guide)


def checkpoint(engine, row, context, records, identifier):
    store = engine.media.store
    with store.transaction() as db:
        job = context.check(db)
        workspace = store.workspace(row['owner'], db, include_jobs=False)['workspace']
        project = next((p for p in workspace['projects'] if p['id'] == job['projectId']), None)
        scene = next((s for s in project['scenes'] if s['id'] == identifier), None) if project else None
        if scene and can_apply(project, scene, job['request'], records[identifier]):
            scene['motionGuide'] = records[identifier]
            store.write_workspace(row['owner'], workspace, db)
        job.update(motionRecords=records, motionDraft=None)
        db.execute('UPDATE jobs SET document=? WHERE id=?', (json.dumps(job, ensure_ascii=False), row['id']))


def generate(row, context, engine):
    from .motion_render import render, renderer_available
    from .voiceover import COMPLETED_STEP

    renderer_available()
    request = row['value']['request']
    records = dict(context.state().get('motionRecords', {}))
    accepted = dict(request['existing'])
    accepted.update({identifier: value['plan'] for identifier, value in records.items()})
    for index, shot in enumerate(request['targets']):
        context.check()
        identifier = shot['id']
        if identifier in records:
            continue
        project = next((p for p in engine.media.store.workspace(row['owner'], include_jobs=False)['workspace']['projects']
                        if p['id'] == row['value']['projectId']), None)
        scene = next((s for s in project['scenes'] if s['id'] == identifier), None) if project else None
        snapshot = dict(sourceKey=fingerprint(shot))
        if identifier in request.get('previousShots', {}):
            snapshot['previousShot'] = request['previousShots'][identifier]
        if not scene or not can_apply(project, scene, request, snapshot):
            continue
        context.patch(dict(progress=f"{index+1}/{len(request['targets'])} · {shot['name']}", phase='preparing'))
        cache = context.state().get('motionDraft') or {}
        if cache.get('scene') == identifier:
            plan = cache['plan']
        else:
            earlier = request['order'][:request['order'].index(identifier)]
            sets = {}
            related = set()
            locations = request.get('locations', {})
            for sid in earlier:
                if sid in accepted:
                    p = accepted[sid]
                    sets.pop(p['location'], None)
                    sets[p['location']] = dict(location=p['location'], objects=p['objects'])
                    if set(locations.get(sid, [])) & set(locations.get(identifier, [])):
                        related.add(p['location'])
            recent = set(list(sets)[-3:])
            continuity = dict(knownLocations=list(sets), sets=[v for k, v in sets.items() if k in recent or k in related],
                              preceding=accepted.get(earlier[-1]) if earlier else None)
            plan = retain_set(direct(engine, row, context, shot, continuity), sets.values())
            context.patch(COMPLETED_STEP | dict(motionDraft=dict(scene=identifier, plan=plan), directorReply=None, stepRequestId=None))
        context.patch(dict(phase='rendering'))
        media = render(engine.media, row['owner'], plan, shot['aspect'], shot['seconds'], context.check)
        records[identifier] = dict(**snapshot, seconds=shot['seconds'], aspect=shot['aspect'], plan=plan, **media)
        accepted[identifier] = plan
        checkpoint(engine, row, context, records, identifier)
    return dict(motionRecords=records)


def apply(project, job, records):
    stale = []
    if project:
        for s in project['scenes']:
            if s['id'] not in records:
                continue
            guide = records[s['id']]
            if can_apply(project, s, job.get('request', {}), guide):
                s['motionGuide'] = guide
            else:
                stale.append(s['id'])
    job['motionRecords'] = records
    expected = {s['id'] for s in job.get('request', {}).get('targets', [])}
    if not project or stale or expected - set(records) or set(records) - {s['id'] for s in project['scenes']}:
        job.update(status='stale', phase='stale')


def preview_project(project, view):
    if view not in VIEWS or not project['scenes']:
        raise HTTPException(400, 'Выберите вид схемы и добавьте планы в монтаж.')
    scenes = []
    status = guide_status(project)
    for s in project['scenes']:
        guide = s.get('motionGuide') or {}
        if not guide.get(view) or not status.get(s['id']):
            raise HTTPException(409, f"Подготовьте актуальную схему для плана «{s['name']}».")
        take = dict(guide[view], id='motion-guide', name='Схема движения', poster=guide.get('poster', ''))
        scenes.append(dict(s, takes=[take], takeId=take['id'], previewTakeId=take['id'], muteTake=False))
    return {**project, 'scenes': scenes, 'resolution': '480p', 'audioMuted': {**project.get('audioMuted', {}), 'model': True}}
