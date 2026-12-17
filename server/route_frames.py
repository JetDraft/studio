"""Reuse the appearance of earlier reshoot guides with source-based placement."""

import math

import cv2
import numpy as np
from fastapi import HTTPException
from PIL import Image, ImageDraw

from .continuity import active_guide, owned_guide
from .frame_composition import FIGURE_KINDS, Subject, pixels, placement, scene_window, canvas_size
from .frame_depth import jpeg
from .store import blocks_generation
from .studio import fingerprint, frame_appearance, ref, style_image, style_text, visual_inputs
from .frame_review import frame_slots


def route_enabled(project):
    return project.get('mode') == 'adapt' and 'reshoot' in project


def style_key(project, scene, styles):
    style = scene.get('style') or project['style']
    return fingerprint([style, style_text(styles, style), style_image(project, style),
                        project.get('aspectRatio', '16:9')])


def route_ready(frame, expected_style):
    appearance = frame.get('appearance', {})
    return bool(frame['image'] and frame.get('chosen', True) and appearance.get('image') == frame['image']
                and appearance.get('continuityStyle') == expected_style)


def validate_appearance(appearance):
    if not isinstance(appearance.get('continuityStyle'), str):
        raise ValueError('Проверьте стиль опоры маршрута.')
    tracks = appearance.get('continuityTracks', [])
    if not isinstance(tracks, list) or len(tracks) > 120:
        raise ValueError('Проверьте видимые фигуры опоры маршрута.')
    for track in tracks:
        if not isinstance(track, dict) or not isinstance(track.get('id'), str):
            raise ValueError('Проверьте видимые фигуры опоры маршрута.')
        Subject.model_validate(track)


def skipped_optional_guides(scene, expected_style, history):
    rejected = [job['spec']['continuityGuide'] for job in history if job['kind'] == 'image' and job['status'] == 'error'
                and not blocks_generation(job) and job.get('submissionState') == 'rejected'
                and job.get('spec', {}).get('continuityStyle') == expected_style and job['spec'].get('continuityGuide')]
    return {slot for slot, frame in frame_slots(scene) if slot.startswith('middle:') and not frame['image']
            and (mark := active_guide(scene, frame)) and not mark.get('event') and mark in rejected}


def blocking_guide(scene, expected_style, skipped=()):
    for slot, frame in frame_slots(scene):
        if owned_guide(frame):
            if not active_guide(scene, frame):
                return 'Исходный отрывок изменился. Обновите опоры через «Маршрут и персонажи».'
            if not route_ready(frame, expected_style) and slot not in skipped:
                return 'Подготовьте все опоры маршрута в выбранном стиле.'
    return ''


def previous_rendering(project, scene, frame, slot, history, styles):
    mark = frame['continuity']
    style = style_key(project, scene, styles)
    script = '\n'.join(filter(None, (scene['script'].strip(), (frame.get('prompt') or '').strip())))
    references = [image for image in visual_inputs(project, scene, slot) if image != frame['originalImage']]
    for job in history:
        spec = job['spec']
        prior = spec.get('continuityGuide')
        if (not prior or job['sceneId'] != scene['id'] or spec.get('continuityStyle') != style
                or spec.get('script') != script or spec.get('refs') != references
                or any(prior.get(field) != mark.get(field) for field in ('assetId', 'frame', 'clip', 'detail'))):
            continue
        image = job['output']
        appearance = dict(frame_appearance(job), image=image, continuityStyle=style)
        if 'continuityTracks' in job:
            appearance['continuityTracks'] = job['continuityTracks']
        return dict(frame, image=image, chosen=True, appearance=appearance)
    return frame


def wire_frame_jobs(project, jobs, history, styles):
    incoming = {(job['sceneId'], job['spec']['slot']): job for job in jobs if 'continuityGuide' in job['spec']}
    if not incoming:
        return
    related = {}
    outputs = {}
    for job in history:
        guide = job.get('spec', {}).get('continuityGuide')
        if job['projectId'] != project['id'] or not guide:
            continue
        address = job.get('sceneId'), job['spec'].get('slot')
        if job['status'] in ('queued', 'running'):
            related.setdefault(address, job)
        if job['status'] == 'done' and job.get('output'):
            outputs[job['output']] = job
    by_source = {}
    for scene in project['scenes']:
        style = style_key(project, scene, styles)
        for slot, frame in frame_slots(scene):
            guide = active_guide(scene, frame)
            if not guide:
                continue
            address = scene['id'], slot
            saved = outputs.get(frame['image']) if route_ready(frame, style) else None
            pending = related.get(address)
            if pending and (pending['spec']['continuityGuide'] != guide or pending['spec']['continuityStyle'] != style):
                pending = None
            job = saved or pending or incoming.get(address)
            if job:
                pointer = {'jobId': job['id']} if 'id' in job else {'sceneId': address[0], 'slot': address[1]}
                by_source.setdefault((guide['assetId'], style), []).append((guide, pointer, job))
    for job in incoming.values():
        spec = job['spec']
        guide = spec['continuityGuide']
        source_jobs = by_source.get((guide['assetId'], spec['continuityStyle']), [])
        candidates = [(previous, pointer) for previous, pointer, _ in source_jobs
                      if previous['time'] < guide['time'] - .02]
        references = {}
        if spec['slot'] == 'first' and guide.get('seam'):
            seam = next((pointer for previous, pointer, candidate in source_jobs
                         if previous.get('seam') and previous['frame'] == guide['frame'] and
                         candidate['spec']['slot'] == 'last' and candidate['sceneId'] != job['sceneId'] and
                         same_boundary_inputs(spec, candidate['spec'])), None)
            if seam:
                job['continuityReferences'] = dict(seam=seam)
                continue
        if link := guide.get('link'):
            matching = [(previous, pointer) for previous, pointer in candidates
                        if abs(previous['time'] - link['time']) <= .20]
            if matching:
                previous, pointer = min(matching, key=lambda item: abs(item[0]['time'] - link['time']))
                references['location'] = dict(pointer, box=link['box'])
        if candidates:
            previous, pointer = max(candidates, key=lambda item: item[0]['time'])
            if guide['time'] - previous['time'] <= 1.8:
                references['cast'] = pointer
        if references:
            job['continuityReferences'] = references


def attach_frame_dependencies(jobs, namespace):
    from uuid import uuid5

    ids = {(job['sceneId'], job['spec']['slot']): str(uuid5(namespace, str(index)))
           for index, job in enumerate(jobs) if 'continuityGuide' in job['spec']}
    for job in jobs:
        for pointer in job.get('continuityReferences', {}).values():
            if 'jobId' not in pointer:
                address = pointer.pop('sceneId'), pointer.pop('slot')
                pointer['jobId'] = ids[address]
            dependencies = job.setdefault('dependsOn', [])
            if pointer['jobId'] not in dependencies:
                dependencies.append(pointer['jobId'])


def same_boundary_inputs(first, last):
    return all(first.get(key) == last.get(key) for key in ('model', 'start', 'script', 'refs', 'geometryOnly',
                                                            'preserveSmallObjects', 'continuityStyle'))


def shared_guide(providers, row, context):
    state = context.state()
    if state.get('submissionAttempted'):
        return None
    seam = state.get('continuityReferences', {}).get('seam')
    if previous := reopen_previous(providers, row['owner'], seam):
        image = ref(previous['output'])
        providers.media.path(row['owner'], image)
        context.patch({key: previous[key] for key in ('frameComposition', 'frameCompositionKey', 'continuityTracks')
                       if key in previous})
        return dict(image=image)
    return None


def reopen_previous(providers, owner, pointer):
    if not pointer:
        return None
    try:
        job = providers.store.job(pointer['jobId'], owner)['value']
    except HTTPException as error:
        if error.status_code != 404:
            raise
        return None
    if job['status'] != 'done' or not job.get('output') or not job.get('frameComposition'):
        return None
    return job


def projected_box(box, source_size, out, composition, aspect, native):
    left, top, right, bottom = pixels(box, source_size)
    x0, y0, x1, y1 = scene_window(composition, source_size, aspect)
    x, y, w, h = placement((x1 - x0, y1 - y0), aspect, native)
    canvas_w, canvas_h = canvas_size(aspect, native)
    bx = lambda offset: min(out[0], max(0, round((x + (offset - x0) * w / (x1 - x0)) * out[0] / canvas_w)))
    by = lambda offset: min(out[1], max(0, round((y + (offset - y0) * h / (y1 - y0)) * out[1] / canvas_h)))
    return bx(left), by(top), bx(right), by(bottom)


def crop_reference(providers, owner, previous, box, *, location):
    request, composition = previous['request'], previous['frameComposition']
    with Image.open(providers.media.path(owner, request['geometrySource'])) as source:
        size = source.size
    aspect = request.get('aspectRatio', '16:9')
    native = previous.get('provider') not in ('runpod', 'comfyui')
    with Image.open(providers.media.path(owner, ref(previous['output']))) as image:
        bounds = projected_box(box, size, image.size, composition, aspect, native)
        if bounds[2] - bounds[0] < 25 or bounds[3] - bounds[1] < 18:
            return None
        # Apply the same framing transform as the image request. Remove visible subjects
        # from the location sample so the renderer sees materials without the earlier cast.
        clean = image.convert('RGB')
        if location:
            paint = ImageDraw.Draw(clean)
            for item in composition['subjects']:
                if item['kind'] in (*FIGURE_KINDS, 'foreground'):
                    left, top, right, bottom = projected_box(item['box'], size, clean.size, composition, aspect, native)
                    margin = max(3, (right - left) // 10)
                    paint.rectangle((left - margin, top - margin, right + margin, bottom + margin), fill=(111, 111, 111))
        crop = clean.crop(bounds)
        crop.thumbnail((768, 768), Image.Resampling.LANCZOS)
        return jpeg(crop)


def cast_subjects(composition):
    return [subject for subject in composition['subjects'] if subject['kind'] in FIGURE_KINDS]


def reading_image(path):
    with Image.open(path) as image:
        return np.asarray(image.convert('RGB').resize((512, 288), Image.Resampling.BILINEAR))


def subject_features(image, subject):
    x0, y0, x1, y1 = pixels(subject['box'], (image.shape[1], image.shape[0]))
    crop = image[y0:y1, x0:x1]
    if not crop.size:
        return np.zeros(96, dtype='float32')
    hsv = cv2.cvtColor(crop, cv2.COLOR_RGB2HSV)
    features = cv2.calcHist([hsv], [0, 1, 2], None, [8, 3, 4], [0, 180, 0, 256, 0, 256]).ravel()
    return np.sqrt(features / features.sum())


def tracked_pairs(before, after, old_subjects, subjects):
    """Use forward/backward feature motion and mutual matching inside the source views."""
    if not old_subjects or not subjects:
        return []
    gray_a, gray_b = (cv2.cvtColor(frame, cv2.COLOR_RGB2GRAY) for frame in (before, after))
    h, w = gray_a.shape
    target_colors = [subject_features(after, subject) for subject in subjects]
    costs = np.full((len(old_subjects), len(subjects)), np.inf)
    for i, old in enumerate(old_subjects):
        x, y, right, bottom = pixels(old['box'], (w, h))
        mask = np.zeros_like(gray_a)
        mask[y:bottom, x:right] = 255
        points = cv2.goodFeaturesToTrack(gray_a, 24, .05, 3, mask=mask)
        if points is None:
            continue
        new, valid, _ = cv2.calcOpticalFlowPyrLK(gray_a, gray_b, points, None)
        back, returned, _ = cv2.calcOpticalFlowPyrLK(gray_b, gray_a, new, None)
        ok = (valid.ravel() > 0) & (returned.ravel() > 0) & (np.linalg.norm(back[:, 0] - points[:, 0], axis=1) < 1.6)
        if ok.sum() < 3:
            continue
        land = new[ok, 0]
        source_hist = subject_features(before, old)
        for j, subject in enumerate(subjects):
            if subject['kind'] != old['kind']:
                continue
            l, t, r, b = pixels(subject['box'], (w, h))
            inside = ((land[:, 0] >= l - 2) & (land[:, 0] <= r + 2)
                      & (land[:, 1] >= t - 2) & (land[:, 1] <= b + 2))
            motion = 1 - float(inside.mean())
            color = float(np.linalg.norm(source_hist - target_colors[j]))
            if motion < .44 and color < .74:
                costs[i, j] = motion + color * .4
    pairs = []
    for i, values in enumerate(costs):
        j = int(values.argmin())
        best = values[j]
        if (math.isfinite(best) and costs[:, j].argmin() == i
                and (values < best + .1).sum() == 1 and (costs[:, j] < best + .1).sum() == 1):
            pairs.append((i, j))
    return pairs


def appearance_references(providers, row, context, request, composition, max_images):
    state = context.state()
    mark = state.get('spec', {}).get('continuityGuide')
    if not mark or not composition:
        return request
    owner = row['owner']
    references = state.get('continuityReferences', {})
    subjects = cast_subjects(composition)
    tracks = [dict(id=f"{mark['assetId']}:{mark['frame']}:{i + 1}", **subject) for i, subject in enumerate(subjects)]
    images = list(request.get('images', []))
    directions = []
    if (pointer := references.get('location')) and len(images) < max_images:
        if previous := reopen_previous(providers, owner, pointer):
            if crop := crop_reference(providers, owner, previous, pointer['box'], location=True):
                images.append(dict(media=ref(previous['output']), continuityCrop=crop))
                directions.append(f'Image {len(images)} shows materials from the earlier view of this same location. '
                                  'Reuse these materials on the matching surfaces. Use the current depth map for camera, '
                                  'perspective and placement. Gray patches in the sample are excluded subjects.')
    if subjects and (previous := reopen_previous(providers, owner, references.get('cast'))):
        old_subjects = cast_subjects(previous['frameComposition'])
        before = reading_image(providers.media.path(owner, previous['request']['geometrySource']))
        after = reading_image(providers.media.path(owner, request['geometrySource']))
        for i, j in tracked_pairs(before, after, old_subjects, subjects):
            old_tracks = previous.get('continuityTracks', [])
            if i < len(old_tracks):
                tracks[j]['id'] = old_tracks[i]['id']
            box = old_subjects[i]['box']
            if len(images) >= max_images or any(visibility_overlap(box, s['box']) > .23
                                                for k, s in enumerate(old_subjects) if i != k):
                continue
            if not (crop := crop_reference(providers, owner, previous, box, location=False)):
                continue
            images.append(dict(media=ref(previous['output']), continuityCrop=crop))
            x0, y0, x1, y1 = subjects[j]['box']
            directions.append(f"Image {len(images)} gives the established appearance of {subjects[j]['name']} "
                              f"at raw source position {(x0 + x1) / 2000:.0%}, {(y0 + y1) / 2000:.0%}. "
                              'Reuse clothing, identity and materials for that existing subject; follow its current pose, '
                              'placement, scale and occlusion. Do not add a copy of it.')
    context.patch(dict(continuityTracks=tracks))
    return dict(request, images=images, prompt='\n'.join([request['prompt'], *directions]))


def visibility_overlap(first, second):
    x0, y0, x1, y1 = first
    a, b, c, d = second
    return max(0, min(x1, c) - max(x0, a)) * max(0, min(y1, d) - max(y0, b)) / ((x1 - x0) * (y1 - y0))


def track_direction(subjects):
    people = sum(subject['kind'] == 'person' for subject in subjects)
    creatures = sum(subject['kind'] == 'creature' for subject in subjects)
    robots = sum(subject['kind'] == 'robot' for subject in subjects)
    robot_count = f", {robots} {'robot' if robots == 1 else 'robots'}" if robots else ''
    poses = '; '.join(f"{subject['name'][:65]}: {subject['pose'][:70]}" for subject in subjects[:4])
    return f'Visible cast: {people} people, {creatures} creatures{robot_count}.' + (f' {poses}' if poses else '')
