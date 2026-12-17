"""Match recurring views in an original clip and select timed reshoot guides."""

import json
import math
from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass, replace

import cv2
import numpy as np
from fastapi import HTTPException
from PIL import Image, ImageOps

from .studio import fingerprint, ref
from .store import uid

VERSION = 3
SAMPLE_STEP = .16
MIN_RETURN_GAP = 2.
WIDTH = 720
MAX_MIDDLE = 6
GUIDE_EVENTS = ('pan_start', 'camera_view', 'detail')


def clip_key(scene):
    source = scene.get('source') or {}
    return fingerprint([source.get('url'), float(source.get('start', 0)),
                        float(source.get('duration', 0)), float(scene['seconds'])])


def opening_key(source):
    return fingerprint([source['url'], float(source['start'])])


def route_targets(project):
    return [
        dict(id=s['id'], name=s['name'], clip=clip_key(s), url=s['source']['url'],
             start=s['source']['start'], duration=s['source']['duration'], seconds=s['seconds'],
             shareOpening=s.get('reshootJoin') == opening_key(s['source']))
        for s in project['scenes'] if (s.get('source') or {}).get('url', '').startswith('srv:')
    ]


def targets_key(targets):
    return fingerprint([VERSION, sorted((s['id'], s['clip'], True) if s.get('shareOpening') else (s['id'], s['clip'])
                                       for s in targets)])


def plan_job(project, media, owner):
    if project.get('mode') != 'adapt' or 'reshoot' not in project:
        raise HTTPException(409, 'Включите «Пересъёмка по кадрам» в проекте «Раскадровка видео».')
    targets = route_targets(project)
    if not targets:
        raise HTTPException(409, 'Загрузите исходное видео в этот проект.')
    for source in {s['url'] for s in targets}:
        media.path(owner, ref(source))
    return dict(kind='continuity', projectId=project['id'], sceneId='', revision=0,
                name=project['name'] + ' · маршрут и персонажи', continuitySourceKey=targets_key(targets),
                request=dict(targets=targets), spec=dict(kind='continuity', model='OpenCV', resolution=project['resolution'],
                seconds=sum(s['duration'] for s in targets), script='', start='', end='', style='', refs=[]))


def current_plan(project, job):
    if job['kind'] != 'continuity' or job['projectId'] != project['id'] or job['status'] != 'done':
        raise HTTPException(404, 'Готовый анализ маршрута не найден.')
    plan = job['continuityPlan']
    return plan, 'reshoot' in project and plan['sourceKey'] == targets_key(route_targets(project))


def owned_guide(frame):
    return bool((mark := frame.get('continuity')) and mark.get('image') == frame.get('originalImage'))


def validate_guide(mark, valid_ref):
    def point(value):
        return (isinstance(value, dict) and type(value.get('frame')) is int and value['frame'] >= 0
                and type(value.get('time')) in (int, float) and math.isfinite(value['time']) and value['time'] >= 0)

    if (not point(mark) or not isinstance(mark.get('assetId'), str) or
            not isinstance(mark.get('clip'), str) or not isinstance(mark.get('image'), str)):
        raise ValueError('Проверьте исходную опору маршрута.')
    valid_ref('srv:' + mark['assetId'])
    valid_ref(mark['image'])
    if 'link' in mark:
        link = mark['link']
        if not point(link) or link.get('method') not in ('region', 'points'):
            raise ValueError('Проверьте связь ракурсов.')
        box = link.get('box')
        if (not isinstance(box, list) or len(box) != 4 or any(type(value) is not int for value in box)
                or not (0 <= box[0] < box[2] <= 1000 and 0 <= box[1] < box[3] <= 1000)):
            raise ValueError('Проверьте область совпадающих ракурсов.')
    if mark.get('event') is not None and mark['event'] not in GUIDE_EVENTS:
        raise ValueError('Проверьте отметку опорного кадра.')
    if 'detail' in mark:
        from .frame_composition import Subject
        Subject.model_validate(mark['detail'])


def active_guide(scene, frame):
    mark = frame.get('continuity')
    return mark if owned_guide(frame) and mark['clip'] == clip_key(scene) else None


def apply_guides(project, job, recover=None):
    from .studio import selected_key

    plan, fresh = current_plan(project, job)
    if not fresh:
        raise HTTPException(409, 'Исходные отрывки изменились. Проанализируйте маршрут ещё раз.')
    by_id = {scene['id']: scene for scene in project['scenes']}
    count = 0
    changed = []
    for patch in plan['scenes']:
        scene = by_id[patch['id']]
        middle = scene.get('middleKeys', [])
        manual = [k for k in middle if not owned_guide(k)]
        auto = [k for k in middle if owned_guide(k)]
        picked = list(manual)
        next_keys = dict(scene['keys'])
        for anchor in patch['anchors']:
            edge = anchor['reason'] in ('first', 'last')
            if edge:
                slot = anchor['reason']
                existing = next_keys[slot]
                if (not owned_guide(existing) and (selected_key(scene, slot) or existing.get('sketch')
                                                   or existing.get('originalImage'))):
                    continue
            else:
                if len(picked) == MAX_MIDDLE or any(abs(k['at'] - anchor['at']) < 1 / 24 for k in picked):
                    continue
                existing = next((k for k in auto if abs(k['at'] - anchor['at']) < 1e-6), {})
            mark = dict(assetId=patch['asset'], clip=patch['clip'], frame=anchor['frame'], time=anchor['time'],
                        image=anchor['image'])
            if link := anchor.get('link'):
                mark['link'] = link
            if anchor.get('seam'):
                mark['seam'] = True
            if anchor['reason'] in GUIDE_EVENTS:
                mark['event'] = anchor['reason']
            if detail := anchor.get('detail'):
                mark['detail'] = detail
            if existing.get('continuity') == mark and owned_guide(existing):
                guide = existing
            elif (owned_guide(existing) and existing['continuity']['assetId'] == mark['assetId']
                  and existing['continuity']['frame'] == mark['frame']
                  and existing['continuity']['clip'] == mark['clip']
                  and existing.get('originalImage') == mark['image']
                  and existing['continuity'].get('detail') == mark.get('detail')):
                guide = dict(existing, continuity=mark)
            else:
                guide = dict(image='', originalImage=anchor['image'], sketch='', chosen=False, geometryOnly=True,
                             preserveSmallObjects=True, sourceIndex=anchor['frame'], continuity=mark)
                for field in ('prompt', 'references'):
                    if field in existing:
                        guide[field] = existing[field]
                if not edge:
                    guide.update(id=existing.get('id') or uid(), at=anchor['at'])
                count += 1
            if recover and not guide['image']:
                guide = recover(scene, guide, slot if edge else 'middle:' + guide['id'])
            if edge:
                next_keys[slot] = guide
            else:
                picked.append(guide)
        picked.sort(key=lambda k: k['at'])
        if next_keys != scene['keys'] or picked != middle:
            scene.update(keys=next_keys, middleKeys=picked, revision=scene['revision'] + 1)
            changed.append(scene)
    return count, changed


@dataclass
class View:
    frame: int
    time: float
    points: np.ndarray
    descriptors: np.ndarray | None
    histogram: np.ndarray
    regions: list
    motion: float


def scaled(image):
    h, w = image.shape[:2]
    width = min(w, WIDTH)
    return cv2.resize(image, (width, max(1, round(h * width / w))), interpolation=cv2.INTER_AREA)


def persistent_screen_mask(video, count):
    """Ignore screen overlays at fixed pixel positions while the scene is moving."""
    images = []
    for index in np.linspace(0, count - 1, min(11, count), dtype=int):
        video.set(cv2.CAP_PROP_POS_FRAMES, int(index))
        ok, picture = video.read()
        if ok:
            images.append(cv2.cvtColor(scaled(picture), cv2.COLOR_BGR2GRAY))
    if not images:
        raise ValueError('Не удалось декодировать исходное видео.')
    first = images[0]
    mask = np.full_like(first, 255)
    if len(images) >= 5:
        stack = np.asarray(images, dtype=np.int16)
        still = (np.abs(stack - first) < 7).mean(axis=0) >= .72
        if still.mean() < .58:
            # A status bar often remains visible across the entire width while its numbers change.
            rows = still.mean(axis=1)
            for y in range(len(rows) - 5, int(len(rows) * .68), -1):
                if rows[y - 3:y + 4].mean() < .52:
                    if y < len(rows) - 12:
                        mask[y + 3:] = 0
                    break
            mask[cv2.dilate(still.astype('uint8'), np.ones((5, 5), np.uint8)) != 0] = 0
    return mask


def hue_regions(hsv, mask):
    """Find bounded colour regions with an independently coloured detail inside them."""
    h, w = mask.shape
    hue, saturation, value = cv2.split(hsv)
    vivid = (saturation >= 135) & (value > 36) & (mask > 0)
    bins = (((hue.astype('int16') + 7) // 15) % 12).astype('uint8')
    regions = []
    for primary in np.unique(bins[vivid]):
        solid = ((bins == primary) & vivid).astype('uint8')
        if solid.sum() < 80:
            continue
        _, _, stats, _ = cv2.connectedComponentsWithStats(cv2.morphologyEx(
            solid, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8)))
        for x, y, dx, dy, area in stats[1:]:
            if area < max(80, w * h * .00032) or dx < 12 or dy < 6 or area / (dx * dy) < .45:
                continue
            if x <= 1 or x + dx >= w - 1 or y <= 1 or y + dy >= h - 1:
                continue
            sl = np.s_[y:y + dy, x:x + dx]
            rest = vivid[sl] & (bins[sl] != primary)
            counts = np.bincount(bins[sl][rest], minlength=12)
            # Check a second hue group separated on the colour wheel.
            counts[np.array([(i - int(primary)) % 12 in (0, 1, 11) for i in range(12)])] = 0
            detail = int(counts.argmax())
            amount = counts[detail] / (dx * dy)
            if amount < .02 or amount > .24:
                continue
            yy, xx = np.nonzero(rest & (bins[sl] == detail))
            match_box = [x, y, x + dx, y + dy]
            regions.append(dict(hues=(int(primary), detail), box=normalize_box(match_box, w, h),
                                aspect=float(dx / dy), fill=float(area / (dx * dy)),
                                amount=float(amount), center=(float(xx.mean() / dx), float(yy.mean() / dy)),
                                area=int(area)))
    return sorted(regions, key=lambda r: -r['area'])[:6]


def normalize_box(box, width, height):
    return [max(0, min(1000, round(float(value) * 1000 / total)))
            for value, total in zip(box, (width, height, width, height))]


def sample_frames(sequence, targets, check, *, mask=None, extra=()):
    video = cv2.VideoCapture(str(sequence.video), cv2.CAP_FFMPEG)
    if not video.isOpened():
        raise ValueError('Не удалось открыть исходное видео для анализа маршрута.')
    times = sequence.times
    try:
        if mask is None:
            mask = persistent_screen_mask(video, len(times))
        sift = cv2.SIFT_create(nfeatures=650, contrastThreshold=.028)
        mask_flags = mask > 0
        indices = set(extra)
        for s in targets:
            start = max(0, bisect_right(times, s['start'] + .000002) - 1)
            stop = max(start + 1, bisect_left(times, s['start'] + s['duration'] - .000002))
            indices.update((start, stop - 1))
            index = start
            while index < stop:
                indices.add(index)
                index = bisect_left(times, times[index] + SAMPLE_STEP, lo=index + 1, hi=stop)
        views, previous = [], None
        video.set(cv2.CAP_PROP_POS_FRAMES, 0)
        for index in range(max(indices) + 1):
            if index % 30 == 0:
                check()
            if not video.grab():
                raise ValueError('Число декодированных кадров отличается от индекса исходника.')
            if index not in indices:
                continue
            ok, picture = video.retrieve()
            if not ok:
                raise ValueError('Не удалось прочитать кадр исходного видео.')
            bgr = scaled(picture)
            gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
            hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
            kp, descriptors = sift.detectAndCompute(gray, mask)
            points = np.asarray([item.pt for item in kp], dtype='float32').reshape(-1, 2)
            color = cv2.calcHist([hsv], [0, 1, 2], mask, [12, 4, 4], [0, 180, 0, 256, 0, 256]).ravel()
            color = np.sqrt(color / max(1, color.sum()))
            motion = float(np.abs(gray.astype('int16') - previous)[mask_flags].mean() / 255) if previous is not None else 0.
            # SIFT's default float descriptors are quantized to integer bins.
            compact = descriptors.astype('uint8') if descriptors is not None else None
            views.append(View(index, times[index], points, compact, color, hue_regions(hsv, mask), motion))
            previous = gray
        return views, mask.shape
    finally:
        video.release()


def feature_match(earlier, later, shape, matcher):
    if (earlier.descriptors is None or later.descriptors is None or
            min(len(earlier.points), len(later.points)) < 16):
        return None
    found = matcher.knnMatch(earlier.descriptors, later.descriptors, k=2)
    matches = [a for a, b in found if a.distance < .72 * b.distance]
    unique = {}
    for match in sorted(matches, key=lambda m: m.distance):
        unique.setdefault(match.trainIdx, match.queryIdx)
    if len(unique) < 15:
        return None
    y = later.points[list(unique)]
    x = earlier.points[list(unique.values())]
    matrix, inside = cv2.findHomography(x, y, cv2.RANSAC, 2.8, maxIters=900)
    if matrix is None or inside is None:
        return None
    good = inside.ravel() > 0
    count = int(good.sum())
    if count < 15 or count / len(unique) < .44:
        return None
    h, w = shape
    for points in (x[good], y[good]):
        if cv2.contourArea(cv2.convexHull(points)) < w * h * .018:
            return None
    corners = np.asarray([[[0, 0], [w, 0], [w, h], [0, h]]], dtype='float32')
    mapped = cv2.perspectiveTransform(corners, matrix)[0]
    if (not np.isfinite(mapped).all() or not cv2.isContourConvex(mapped) or
            not .10 < cv2.contourArea(mapped, oriented=True) / (w * h) < 8):
        return None
    first, last = x[good].min(axis=0), x[good].max(axis=0)
    return dict(method='points', evidence=count, score=2 + count / 100,
                box=normalize_box([*first, *last], w, h))


def region_match(first, last):
    if first['hues'] != last['hues']:
        return 0.
    ratio = abs(math.log(first['aspect'] / last['aspect']))
    dx, dy = (abs(a - b) for a, b in zip(first['center'], last['center']))
    amount = abs(math.log(first['amount'] / last['amount']))
    fill = abs(first['fill'] - last['fill'])
    if ratio > .92 or dx > .35 or dy > .29 or amount > .70 or fill > .27:
        return 0.
    return 1 - (ratio * .16 + dx * .26 + dy * .24 + amount * .11 + fill * .20)


def find_returns(views, shape, check):
    """Use geometric verification for wide views and temporal confirmation for partial views."""
    matcher = cv2.BFMatcher()
    gallery = []
    histograms = np.stack([view.histogram for view in views])
    region_index = defaultdict(list)
    candidates = defaultdict(list)
    travel = np.cumsum([max(0., view.motion - .025) for view in views])
    by_frame = {view.frame: i for i, view in enumerate(views)}
    past = 0
    for i, view in enumerate(views):
        if i % 10 == 0:
            check()
        while past < i and views[past].time <= view.time - MIN_RETURN_GAP:
            previous = views[past]
            if not gallery or previous.time - views[gallery[-1]].time >= .45 or previous.motion > .16:
                gallery.append(past)
            for region in previous.regions:
                region_index[region['hues']].append((previous, region))
            past += 1
        close = gallery
        if len(gallery) > 7:
            distances = np.linalg.norm(histograms[gallery] - view.histogram, axis=1)
            close = [gallery[index] for index in sorted(np.argpartition(distances, 6)[:7].tolist())]
        points, regions = [], []
        for index in close:
            if travel[i] - travel[index] < .14:
                continue
            old = views[index]
            match = feature_match(old, view, shape, matcher)
            if match:
                points.append(dict(match, frame=old.frame, time=old.time))
        for region in view.regions:
            for old, prior in region_index[region['hues']]:
                if travel[i] - travel[by_frame[old.frame]] < .14:
                    continue
                score = region_match(prior, region)
                if score >= .69 and old.frame < view.frame:
                    regions.append(dict(method='region', score=score, frame=old.frame, time=old.time,
                                        evidence=2, box=prior['box']))
        for links in (points, regions):
            if not links:
                continue
            links.sort(key=lambda link: (-link['score'], link['time']))
            best = links[0]
            # Repeated tiles or lookalike objects in distinct parts of the source are ambiguous.
            if not any(abs(link['time'] - best['time']) > 1.8 and
                       link['score'] >= best['score'] - (.035 if best['method'] == 'region' else .09)
                       for link in links[1:]):
                candidates[best['method']].append(dict(best, into=view.frame, at=view.time))
    groups = []
    for matches in candidates.values():
        cluster = []
        for item in matches:
            if cluster and (item['at'] - cluster[-1]['at'] > .68 or abs(item['time'] - cluster[-1]['time']) > 1.6):
                groups.append(cluster)
                cluster = []
            cluster.append(item)
        if cluster:
            groups.append(cluster)
    return sorted((group for group in groups if len(group) >= 2), key=lambda group: group[0]['at'])


def select_anchors(views, returns, target, *, pans=None, camera_views=(), detail=None):
    start, end = target['start'], target['start'] + target['duration']
    times = [view.time for view in views]
    left = max(0, bisect_right(times, start + .000002) - 1)
    frames = views[left:bisect_left(times, end - .000002)]
    if not frames:
        return [], None
    first, last = frames[0], frames[-1]
    normal = (target['seconds'] / target['duration']) if target['duration'] else 1.
    by_frame = {v.frame: v for v in frames}
    weighted = {}
    linked = {}
    for group in returns:
        # Prefer an actual early appearance frame as part of the plan. A matched
        # view in the analysis is only useful if it can also be prepared in style.
        for item in (group[0], group[-1]):
            if item['frame'] in by_frame:
                weighted.setdefault(item['frame'], (1.95, 'reference'))
        visible = [match for match in group if match['into'] in by_frame]
        if not visible:
            continue
        for item in (visible[0], visible[-1]):
            linked[item['into']] = item
            weighted[item['into']] = (2.2 if item['method'] == 'region' else 1.7, 'return')
        for item in visible:
            linked[item['into']] = item
    for i, view in enumerate(frames[1:-1], 1):
        if view.motion >= .078 and view.motion >= max(v.motion for v in frames[max(0, i - 2):i + 3]):
            weighted.setdefault(view.frame, (min(2.1, .8 + 7 * view.motion), 'turn'))
            weighted.setdefault(frames[i - 1].frame, (.48 + view.motion, 'approach'))
    for seconds in np.arange(start + 1.6, end - .35, 1.6):
        view = min(frames, key=lambda v: abs(v.time - seconds))
        weighted.setdefault(view.frame, (.6 if view.time <= start + 2 else .1, 'interval'))
    return_frames = [index for index, (_, reason) in weighted.items() if reason == 'return']
    for index, travel in camera_views:
        if index in by_frame:
            # A matched view within one output frame already covers this pose.
            nearest = min(return_frames, key=lambda frame: abs(by_frame[frame].time - by_frame[index].time), default=None)
            if nearest is not None and abs(by_frame[nearest].time - by_frame[index].time) * normal <= 1 / 24:
                index = nearest
            weighted[index] = (2.4 + min(.65, travel), 'camera_view')
    if pans:
        leading = max((index for index in pans if index in by_frame), key=pans.get, default=None)
        if leading is not None:
            weighted[leading] = (3.2, 'pan_start')
    if detail and detail[0] in by_frame:
        index = detail[0]
        weighted[index] = (3.5, 'detail')
        if linked and index not in linked:
            nearest = min(linked, key=lambda known: abs(by_frame[known].time - by_frame[index].time))
            if abs(by_frame[nearest].time - by_frame[index].time) <= .12:
                linked[index] = linked[nearest]

    # Spend the remaining slots on underrepresented stretches of the route.
    # An already covered plan or repeated room should not crowd out a new view.
    middle = []
    candidates = [(by_frame[index], weight, reason) for index, (weight, reason) in weighted.items()]
    chosen = [first.time, last.time]
    while candidates and len(middle) < MAX_MIDDLE:
        gaps = {candidate.frame: min(abs(candidate.time - time) for time in chosen) * normal
                for candidate, _, _ in candidates}
        candidates = [item for item in candidates if gaps[item[0].frame] >= .36]
        if not candidates:
            break
        view, _, reason = max(candidates, key=lambda item: (
            item[2] in GUIDE_EVENTS, item[1] * (1 if item[2] in GUIDE_EVENTS else min(1, gaps[item[0].frame] / 1.4))))
        middle.append((view, reason))
        chosen.append(view.time)
        candidates = [item for item in candidates if abs(item[0].time - view.time) * normal >= .36]
    split = None
    if candidates:
        cut = min(middle, key=lambda item: abs(item[0].time - (start + end) / 2))[0].time
        split = round((cut - start) * normal, 6)
    ordered = [(first, 'first'), *sorted(middle, key=lambda item: item[0].time), (last, 'last')]
    return [
        dict(frame=view.frame, time=round(view.time, 6),
             at=(0 if reason == 'first' else target['seconds'] if reason == 'last'
                 else round((view.time - start) * normal, 6)),
             reason=reason, **({'detail': detail[1]} if detail and view.frame == detail[0] else {}),
             **({'link': {k: value for k, value in linked[view.frame].items()
                                       if k in ('frame', 'time', 'box', 'method')}}
                               if view.frame in linked else {}))
        for view, reason in ordered
    ], split


def analyze_clip(sequence, targets, check=lambda: None, *, inspect_cast=None):
    from .route_events import camera_motion, camera_views, cast_window, choose_detail, detect_pan_starts

    video = cv2.VideoCapture(str(sequence.video), cv2.CAP_FFMPEG)
    try:
        mask = persistent_screen_mask(video, len(sequence.times))
    finally:
        video.release()
    trace = camera_motion(sequence, targets, mask, check)
    trace_times = [item[1] for item in trace]
    camera_events = []
    for target in targets:
        left = bisect_left(trace_times, target['start'] - .000002)
        right = bisect_left(trace_times, target['start'] + target['duration'] - .000002)
        horizontal = [(i, time, dx) for i, time, dx, _ in trace[left:right]]
        vertical = [(i, time, dy) for i, time, _, dy in trace[left:right]]
        motions = camera_views(horizontal)
        for index, score in camera_views(vertical).items():
            motions[index] = max(motions.get(index, 0), score)
        camera_events.append((detect_pan_starts(horizontal), motions))
    extra = {index for events in camera_events for scores in events for index in scores}
    views, shape = sample_frames(sequence, targets, check, mask=mask, extra=extra)
    returns = find_returns(views, shape, check)
    originals = {view.frame: view for view in views}
    plans = []
    for target, (pans, motions) in zip(targets, camera_events):
        selected = select_anchors(views, returns, target, pans=pans, camera_views=motions.items())
        if inspect_cast and selected[0]:
            first, last = selected[0][0]['time'], selected[0][-1]['time']
            local = [view for view in views if first <= view.time <= last]
            if candidates := cast_window(local, returns, selected[0]):
                reading = inspect_cast(candidates)
                if focus := choose_detail(candidates, reading):
                    index, subject = focus
                    if index not in originals:
                        near = min(local, key=lambda view: abs(view.frame - index))
                        originals[index] = replace(near, frame=index, time=sequence.times[index])
                    updated = sorted(originals.values(), key=lambda view: view.time)
                    selected = select_anchors(updated, returns, target, pans=pans, camera_views=motions.items(),
                                              detail=(index, subject.model_dump(mode='json', exclude={'track'})))
        plans.append(selected)
    share_boundaries(views, targets, plans)
    return dict(sampleCount=len(views),
                returns=[dict(fromFrame=group[0]['frame'], fromTime=group[0]['time'],
                              frame=group[0]['into'], time=group[0]['at'],
                              through=group[-1]['at'], method=group[0]['method'],
                              evidence=len(group)) for group in returns],
                scenes=[dict(id=s['id'], anchors=anchors, splitAt=split) for s, (anchors, split) in zip(targets, plans)])


def share_boundaries(views, targets, plans):
    by_frame = {view.frame: view for view in views}
    for i in range(1, len(targets)):
        before, after = targets[i - 1:i + 1]
        left, right = plans[i - 1][0], plans[i][0]
        if not left or not right or abs(before['start'] + before['duration'] - after['start']) > .002:
            continue
        a, b = left[-1], right[0]
        if a['frame'] == b['frame'] or (b['frame'] == a['frame'] + 1 and
                                       (after.get('shareOpening') or by_frame[b['frame']].motion < .08)):
            a['seam'] = True
            right[0] = dict(a, at=0, reason='first')


def earlier_frames(media, row):
    job = row['value']
    with media.store.connect() as db:
        previous = db.execute("""
            SELECT json_extract(document, '$.continuityPlan.scenes') FROM jobs
            WHERE owner=? AND state='done' AND json_extract(document, '$.kind')='continuity'
              AND json_extract(document, '$.projectId')=?
            ORDER BY created DESC
        """, (row['owner'], job['projectId'])).fetchall()
    originals = defaultdict(dict)
    for (plans,) in previous:
        for plan in json.loads(plans or '[]'):
            for anchor in plan['anchors']:
                originals[plan['asset']].setdefault(anchor['frame'], anchor['image'])
    return originals


def analyze(row, context, media):
    from .frame_composition import ROLE
    from .route_events import read_cast
    from .source_frames import SourceFrames

    owner, job = row['owner'], row['value']
    sources = SourceFrames(media)
    targets = job['request']['targets']
    by_source = defaultdict(list)
    for target in targets:
        by_source[target['url']].append(target)
    plan = dict(sourceKey=targets_key(targets), returns=[], scenes=[], sampleCount=0)
    previous_frames = earlier_frames(media, row)
    for i, (url, scenes) in enumerate(by_source.items(), 1):
        context.check()
        asset = ref(url)['assetId']
        seq = sources.sequence(owner, asset)
        digest = media.record(owner, asset)['sha256']
        folder = sources.cache_dir(asset)
        folder.mkdir(parents=True, exist_ok=True)
        windows = [digest, VERSION, [[s['start'], s['duration'], s['seconds'], s['shareOpening']] for s in scenes]]
        reader = job.get('inferenceProfiles', {}).get(ROLE)
        cache = folder / ('continuity-' + fingerprint([windows, reader])[:32] + '.json')
        context.patch(dict(phase='route_analysis', progress=f'Сопоставляем ракурсы · исходник {i} из {len(by_source)}'))
        try:
            result = json.loads(cache.read_text(encoding='utf-8'))
        except (FileNotFoundError, json.JSONDecodeError):
            inspect_cast = (lambda frames: read_cast(context.worker.providers, row, context, sources, asset, frames)) if reader else None
            result = analyze_clip(seq, scenes, context.check, inspect_cast=inspect_cast)
            temporary = cache.with_name(uid() + '.json')
            try:
                temporary.write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')
                temporary.replace(cache)
            finally:
                temporary.unlink(missing_ok=True)
        materialized = {}
        for chunk, target in zip(result['scenes'], scenes):
            for anchor in chunk['anchors']:
                context.check()
                index = anchor['frame']
                if index not in materialized and index in previous_frames[asset]:
                    previous = previous_frames[asset][index]
                    try:
                        media.path(owner, ref(previous))
                        materialized[index] = previous
                    except HTTPException as error:
                        if error.status_code != 404:
                            raise
                if index not in materialized:
                    source = sources.frame(owner, asset, index, False)
                    temporary = media.temporary('.jpg')
                    try:
                        with Image.open(source) as photo:
                            photo = ImageOps.exif_transpose(photo)
                            photo.thumbnail((1920, 1920), Image.Resampling.LANCZOS)
                            photo.convert('RGB').save(temporary, quality=94)
                        materialized[index] = 'srv:' + media.save(owner, temporary, f'Опора {index + 1}.jpg', 'image/jpeg')['assetId']
                    finally:
                        temporary.unlink(missing_ok=True)
                anchor['image'] = materialized[index]
            plan['scenes'].append(dict(chunk, id=target['id'], clip=target['clip'], asset=asset))
        plan['sampleCount'] += result['sampleCount']
        plan['returns'].extend(dict(item, asset=asset) for item in result['returns'])
    context.check()
    return dict(continuityPlan=plan)
