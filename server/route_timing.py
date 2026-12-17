"""Align motion within timed reshoot guides."""

from math import isfinite

import cv2
import numpy as np

from .media import inspect, retime_video
from .route_events import background_shift, detect_pan_starts

FPS = 24


def pan_trace(path, boundary, check):
    view = cv2.VideoCapture(str(path), cv2.CAP_FFMPEG)
    measurements = []
    try:
        fps = view.get(cv2.CAP_PROP_FPS)
        if not view.isOpened() or not isfinite(fps) or fps <= 0:
            return measurements
        first = max(0, int((boundary - .64) * fps))
        stop = max(first + 1, round((boundary + .92) * fps))
        view.set(cv2.CAP_PROP_POS_FRAMES, first)
        # Give nearby hands or props little influence over the camera estimate.
        mask = np.zeros((304, 540), np.uint8)
        mask[16:180, 14:526] = 255
        exposure = cv2.createCLAHE(clipLimit=1.6, tileGridSize=(8, 8))
        previous = None
        for index in range(first, stop):
            if index % 12 == 0:
                check()
            ok, frame = view.read()
            if not ok:
                break
            photo = cv2.resize(frame, (540, 304), interpolation=cv2.INTER_AREA)
            gray = exposure.apply(cv2.cvtColor(photo, cv2.COLOR_BGR2GRAY))
            change, _ = background_shift(previous, gray, mask) if previous is not None else (0., 0.)
            measurements.append((index, index / fps, change))
            previous = gray
    except cv2.error as error:
        raise ValueError('Не удалось измерить движение камеры в видео.') from error
    finally:
        view.release()
    return measurements


def turn_segment(total, target, observed, neighbors):
    """Retiming stays between neighboring guides and leaves total duration fixed."""
    if target == observed or abs(target - observed) > round(.42 * FPS):
        return None
    left = max([0, min(target, observed) - 17, *(n + 1 for n in neighbors if n < target)])
    right = min([total, max(target, observed) + 18, *(n for n in neighbors if n > target)])
    if not (left + 2 < min(observed, target) <= max(observed, target) < right - 2):
        return None
    if not (.44 <= (observed - left) / (target - left) <= 2.25
            and .44 <= (right - observed) / (right - target) <= 2.25):
        return None
    return left, observed, target, right


def alignment_spans(frames, segments, scale_intervals=()):
    intervals = [*scale_intervals, *((left, right, [(left, observed, target - left), (observed, right, right - target)])
                                     for left, observed, target, right in segments)]
    spans = []
    cursor = 0
    for left, right, mapped in sorted(intervals):
        if left < cursor:
            continue
        if cursor < left:
            spans.append((cursor, left, left - cursor))
        spans.extend(mapped)
        cursor = right
    if cursor < frames:
        spans.append((cursor, frames, frames - cursor))
    return spans


def turn_segments(path, source, request, frames, check):
    guides = request['images']
    events = [item['at'] for item in guides if item.get('event') == 'pan_start']
    pins = [min(frames - 1, round(item['at'] * FPS)) for item in guides]
    origin = request['referenceVideo']['startMs'] / 1000
    segments, details = [], []
    for at in events:
        expected = min(frames - 1, round(at * FPS))
        original_flow = pan_trace(source, origin + at, check)
        direct = [dx for _, t, dx in original_flow if origin + at <= t <= origin + at + .24]
        direction = float(sum(direct))
        if abs(direction) < .04:
            continue
        take_flow = pan_trace(path, at, check)
        speeds = {index: dx for index, _, dx in take_flow}
        starts = [index for index in detect_pan_starts(take_flow) if abs(index - expected) <= round(.42 * FPS)
                  and speeds[index] * direction > 0]
        if not starts:
            continue
        observed = min(starts, key=lambda index: abs(index - expected))
        if segment := turn_segment(frames, expected, observed, pins):
            if segments and segments[-1][3] > segment[0]:
                continue
            segments.append(segment)
            details.append(dict(source=at, before=observed / FPS, after=expected / FPS))
    return segments, details


def align_route(path, info, source, request, figures, output, check):
    from .route_motion import scale_segments

    if info['fps'] != '24/1':
        return {}
    frames = round(info['durationMs'] * FPS / 1000)
    turns, timing = turn_segments(path, source, request, frames, check)
    occupied = [(begin, end) for begin, _, _, end in turns]
    try:
        intervals, scales = scale_segments(path, source, request, figures, frames, occupied, check)
    except cv2.error as error:
        raise ValueError('Не удалось отследить масштаб фигур в видео.') from error
    changes = {}
    if timing:
        changes['routeTiming'] = timing
    if scales:
        changes['routeScaleTiming'] = scales
    if not changes:
        return {}
    retime_video(path, alignment_spans(frames, turns, intervals), frames, output, check,
                 with_audio=info['hasAudio'], continuous=bool(scales))
    result = inspect(output)
    if abs(result['durationMs'] - info['durationMs']) > 2 or result['hasAudio'] != info['hasAudio']:
        raise ValueError('Не удалось сохранить шкалу времени дубля после синхронизации движения.')
    return changes
