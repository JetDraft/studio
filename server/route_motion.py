"""Align changes in apparent subject size within the original keyframe intervals."""

import json
from math import exp, hypot, isfinite, log

import cv2
import numpy as np

from .frame_composition import FIGURE_KINDS
from .route_timing import FPS


def guide_figures(store, owner, job):
    """Use the readings for the exact rendered guides in the submitted request."""
    request = job['request']
    source = request['referenceVideo']['video'].get('assetId')
    if not source:
        return {}
    with store.connect() as db:
        rows = db.execute("""SELECT document FROM jobs WHERE owner=? AND state='done'
            AND json_extract(document, '$.projectId')=? AND json_extract(document, '$.sceneId')=?
            AND json_extract(document, '$.kind')='image'
            AND json_extract(document, '$.spec.continuityGuide.assetId')=?""",
                          (owner, job['projectId'], job['sceneId'], source)).fetchall()
    readings = {result.get('output'): result for (record,) in rows if (result := json.loads(record)).get('frameComposition')}
    origin = request['referenceVideo']['startMs'] / 1000
    figures = {}
    for guide in request['images']:
        if not (asset := guide.get('media', {}).get('assetId')) or not (result := readings.get('srv:' + asset)):
            continue
        mark = result['spec']['continuityGuide']
        composition = result['frameComposition']
        if abs(mark['time'] - origin - guide['at']) > .06 or composition['viewport'] != [0, 0, 1000, 1000]:
            continue
        boxes = [subject['box'] for subject in composition['subjects'] if subject['kind'] in FIGURE_KINDS]
        figures[guide['at']] = sorted(boxes, key=lambda b: -(b[2] - b[0]) * (b[3] - b[1]))[:3]
    return figures


def read_motion(path, start, end, check):
    capture = cv2.VideoCapture(str(path), cv2.CAP_FFMPEG)
    frames = []
    try:
        fps = capture.get(cv2.CAP_PROP_FPS)
        if not capture.isOpened() or not isfinite(fps) or fps < 1:
            return frames
        first = max(0, round(start * fps))
        stop = max(first, round(end * fps))
        step = max(1, round(fps / 30))
        capture.set(cv2.CAP_PROP_POS_FRAMES, first)
        for index in range(first, stop):
            if index % 12 == 0:
                check()
            if not capture.grab():
                break
            if (index - first) % step:
                continue
            ok, image = capture.retrieve()
            if not ok:
                break
            time = capture.get(cv2.CAP_PROP_POS_MSEC) / 1000
            if not isfinite(time) or (time <= 0 and index):
                time = index / fps
            if frames and time <= frames[-1][0]:
                return []
            width, height = image.shape[1], image.shape[0]
            scale = min(1., 640 / max(width, height))
            thumbnail = cv2.resize(image, (round(width * scale), round(height * scale)), interpolation=cv2.INTER_AREA)
            frames.append((time, cv2.cvtColor(thumbnail, cv2.COLOR_BGR2GRAY)))
    finally:
        capture.release()
    return frames


def figure_transform(before, after, points, window):
    moved, status, _ = cv2.calcOpticalFlowPyrLK(before, after, points, None, winSize=(window, window), maxLevel=2)
    if moved is None or status is None:
        return None
    back, returned, _ = cv2.calcOpticalFlowPyrLK(after, before, moved, None, winSize=(window, window), maxLevel=2)
    if back is None or returned is None:
        return None
    valid = (status[:, 0] > 0) & (returned[:, 0] > 0) & (np.linalg.norm(back[:, 0] - points[:, 0], axis=1) < 1.4)
    if valid.sum() < 6:
        return None
    matrix, inliers = cv2.estimateAffinePartial2D(points[valid, 0], moved[valid, 0], ransacReprojThreshold=1.7,
                                                  maxIters=800, confidence=.98)
    return matrix if matrix is not None and inliers.sum() >= max(6, valid.sum() * .25) else None


def scale_trace(frames, box):
    """Follow the interior of a figure and measure its similarity transform."""
    if len(frames) < 6:
        return []
    height, width = frames[0][1].shape
    box = np.asarray(box, dtype=float) * np.array([width, height, width, height]) / 1000
    trace = [(frames[0][0], 0.)]
    for (_, before), (when, after) in zip(frames, frames[1:]):
        left, top, right, bottom = box
        w, h = right - left, bottom - top
        if w < 12 or h < 16 or not (2 <= left < right <= width - 2 and 2 <= top < bottom <= height - 2):
            break
        mask = np.zeros_like(before)
        center = (round((left + right) / 2), round(top + .57 * h))
        cv2.ellipse(mask, center, (round(w * .46), round(h * .33)), 0, 0, 360, 255, -1)
        points = cv2.goodFeaturesToTrack(before, 80, .018, 2, mask=mask, blockSize=3)
        if points is None or len(points) < 6:
            break
        window = max(13, min(31, 2 * round(w * .25) + 1))
        matrix = figure_transform(before, after, points, window)
        if matrix is None and len(trace) >= 4:
            recent = trace[-1][1] - trace[-3][1]
            if abs(recent) >= log(1.24):
                # Reduce a large predicted step before trying the same flow in a normalized view.
                warp = cv2.getRotationMatrix2D(center, 0, exp(-recent))
                normalized = cv2.warpAffine(after, warp, (width, height))
                if (measured := figure_transform(before, normalized, points, window)) is not None:
                    matrix = cv2.invertAffineTransform(warp) @ np.vstack((measured, [0, 0, 1]))
        if matrix is None:
            break
        rate = hypot(matrix[0, 0], matrix[1, 0])
        if not .65 <= rate <= 1.80:
            break
        center = matrix[:, :2] @ ((box[:2] + box[2:]) / 2) + matrix[:, 2]
        extent = np.array([w, h]) * rate / 2
        box = np.r_[center - extent, center + extent]
        trace.append((when, trace[-1][1] + log(rate)))
    return trace


def scale_knots(source, take, length, *, leaves_view=False):
    """Fit a few bounded speed changes between two fixed guide frames."""
    if min(len(source), len(take)) < 8 or length < 9:
        return None
    source_t, source_y = np.asarray(source).T
    take_t, take_y = np.asarray(take).T
    sign = 1 if source_y[-1] > 0 else -1
    source_y, take_y = source_y * sign, take_y * sign
    if any(y[-1] < log(1.45) or y[-1] < .78 * np.abs(np.diff(y)).sum() for y in (source_y, take_y)):
        return None
    source_y, take_y = np.maximum.accumulate(source_y), np.maximum.accumulate(take_y)
    positions = np.arange(1, min(length, round(source_t[-1]) + 1))
    sizes = np.interp(positions, source_t, source_y)
    unique, indices = np.unique(take_y, return_index=True)
    matches = np.rint(np.interp(sizes, unique, take_t[indices])).astype(int)
    near_end = leaves_view and 0 < length - source_t[-1] <= 2.6 and take_t[-1] < length - 1
    min_tail = 1 if near_end else 3
    choices = [(int(t), int(j)) for t, j, size in zip(positions, matches, sizes)
               if 3 <= t <= length - min_tail and 3 <= j <= length - min_tail and 2 <= abs(t - j) <= 10
               and log(1.16) <= size <= unique[-1] and abs(np.interp(j, take_t, take_y) - size) <= .14]
    def error(knots):
        target, observed = zip(*knots)
        lookup = np.interp(positions, target, observed)
        return float(np.mean(np.abs(sizes - np.interp(lookup, take_t, take_y))))

    knots = [(0, 0), (length, length)]
    before = error(knots)
    if near_end and sign > 0 and abs(source_y[-1] - take_y[-1]) <= log(1.55):
        visible, observed = min(length - 1, round(source_t[-1])), round(take_t[-1])
        if (2 <= visible - observed <= 6 and .40 * visible <= observed
                and length - observed <= 6 * (length - visible)
                and min(source_y[-1] - source_y[-3], take_y[-1] - take_y[-3]) > log(1.24)):
            # The finishing guide is empty. Keep the last visible pose until the subject leaves in the source.
            knots.insert(1, (visible, observed))
    best = error(knots)
    for _ in range(3):
        selected = None
        improved = best - .012
        for choice in choices:
            trial = sorted([*knots, choice])
            widths = [(b[0] - a[0], b[1] - a[1]) for a, b in zip(trial, trial[1:])]
            if not all(target >= 3 and .40 * target <= actual <= 3.0 * target for target, actual in widths[:-1]):
                continue
            tail, tail_actual = widths[-1]
            if not (tail >= min_tail and .40 * tail <= tail_actual <= (6 if near_end and tail < 3 else 3) * tail):
                continue
            if (value := error(trial)) < improved:
                selected, improved = trial, value
        if not selected:
            break
        knots, best = selected, improved
    return (knots, before, best) if before >= .09 and best <= .72 * before else None


def scale_segments(path, source, request, figures, frames, occupied, check):
    origin = request['referenceVideo']['startMs'] / 1000
    guides = request['images']
    fixed = sorted({(min(frames - 1, round(item['at'] * FPS)), item['at']) for item in guides})
    spans, details = [], []
    for (first, at), (end, next_at) in zip(fixed, fixed[1:]):
        if end - first < 9 or not (boxes := figures.get(at)) or any(first < b and a < end for a, b in occupied):
            continue
        originals = read_motion(source, origin + at, origin + next_at, check)
        result = read_motion(path, first / FPS, (end + 1) / FPS, check)
        if (not originals or not result or abs(originals[0][0] - origin - at) > .06
                or abs(result[0][0] - first / FPS) > .02):
            continue
        candidates = []
        for box in boxes:
            check()
            original_trace = [((time - origin - at) * FPS, y) for time, y in scale_trace(originals, box)]
            take_trace = [((time - first / FPS) * FPS, y) for time, y in scale_trace(result, box)]
            if proposal := scale_knots(original_trace, take_trace, end - first,
                                       leaves_view=len(boxes) == 1 and figures.get(next_at) == []):
                candidates.append(proposal)
        if not candidates:
            continue
        knots, before, after = max(candidates, key=lambda item: item[1] - item[2])
        target, mapped = np.asarray(knots).T
        if any(np.max(np.abs(np.interp(target, *np.asarray(other).T) - mapped)) > 2 for other, _, _ in candidates):
            continue
        spans.append((first, end, [(first + j0, first + j1, t1 - t0)
                                   for (t0, j0), (t1, j1) in zip(knots, knots[1:])]))
        details.append(dict(start=first / FPS, end=end / FPS,
                            points=[dict(at=(first + t) / FPS, fromTime=(first + j) / FPS) for t, j in knots[1:-1]],
                            errorBefore=round(before, 3), fitError=round(after, 3)))
    return spans, details
