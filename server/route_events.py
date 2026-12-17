"""Find source instants that are easy to miss between regular reshoot guides."""

import json
import re
from bisect import bisect_left, bisect_right
from collections import defaultdict

import cv2
import numpy as np
from pydantic import BaseModel, Field

from .frame_composition import FIGURE_KINDS, ROLE, Subject
from .studio import fingerprint


CAST_SCAN = """Review numbered original video frames in their supplied order. A low-contrast person
or creature walking into view near the lower frame edge is still a separate subject. Inspect the
far end of passages and the floor near both sides of the viewpoint. Ignore HUDs, screen portraits,
reflections, still prone bodies, objects on the floor and the first-person hands or equipment.
List genuinely visible, small or partly occluded standing, crouching, or moving figures separately.
Use the same short track ID for the same individual across these neighboring frames only.
For each visible figure measure its visible box [left, top, right, bottom] on the whole image, 0–1000.
Never infer it into a frame where it is absent. Use Russian for name and pose. Return only a JSON object
as {"frames":[{"number":1,"figures":[{"track":"a","kind":"person","name":"…",
"pose":"…","box":[100,300,150,450]}]}]}. Include each supplied frame number once, with an empty list
if it contains no such figure."""


class Figure(Subject):
    track: str = Field(min_length=1, max_length=40)


class Reading(BaseModel):
    number: int
    figures: list[Figure] = Field(max_length=24)


class CastReadings(BaseModel):
    frames: list[Reading] = Field(max_length=16)


def background_shift(before, after, mask):
    points = cv2.goodFeaturesToTrack(before, maxCorners=150, qualityLevel=.014, minDistance=5, mask=mask)
    if points is None or len(points) < 18:
        return 0., 0.
    moved, valid, _ = cv2.calcOpticalFlowPyrLK(before, after, points, None)
    if moved is None or valid is None:
        return 0., 0.
    back, back_valid, _ = cv2.calcOpticalFlowPyrLK(after, before, moved, None)
    if back is None or back_valid is None:
        return 0., 0.
    consistent = ((valid[:, 0] > 0) & (back_valid[:, 0] > 0)
                  & (np.linalg.norm(back[:, 0] - points[:, 0], axis=1) < 1.25))
    if consistent.sum() < 14:
        return 0., 0.
    dx, dy = np.median((moved[:, 0] - points[:, 0])[consistent], axis=0)
    return float(dx) / before.shape[1], float(dy) / before.shape[0]


def detect_pan_starts(motion):
    """Select the first visible frame of a sustained turn following a pause."""
    if len(motion) < 4:
        return {}
    result = {}
    i = 1
    while i < len(motion):
        frame, time, dx = motion[i]
        dt = max(.001, time - motion[i - 1][1])
        if abs(dx) / dt < .44:
            i += 1
            continue
        direction = 1 if dx > 0 else -1
        before = [abs(item[2]) for item in motion[max(0, i - 8):i] if time - item[1] <= .22]
        end = i + 1
        total = abs(dx)
        last_active = time
        while end < len(motion) and motion[end][1] - last_active <= .105 and motion[end][1] - time <= .8:
            _, at, shift = motion[end]
            if shift * direction > .005:
                total += shift * direction
                last_active = at
            elif shift * direction < -.012:
                break
            end += 1
        # Short flashes, a wobble, or a continuation of an already moving pan
        # should not consume a guide that could hold a new composition.
        if len(before) >= 3 and sum(before) < .038 and total >= .16 and last_active - time >= .068:
            onset = i
            while onset > 1 and time - motion[onset - 1][1] <= .1:
                _, previous_at, previous_shift = motion[onset - 1]
                previous_dt = max(.001, previous_at - motion[onset - 2][1])
                if previous_shift * direction / previous_dt < .23:
                    break
                onset -= 1
            result[motion[onset][0]] = total
        i = end
    return result


def camera_views(motion):
    """Find the last clear view reached by a camera sweep or before it reverses."""
    times = [time for _, time, _ in motion]
    views = {}
    for i in range(3, len(motion) - 3):
        frame, time, change = motion[i]
        elapsed = time - times[i - 1]
        if not 0 < elapsed <= .09:
            continue
        left = bisect_left(times, time - .40, hi=i)
        before = [item[2] for item in motion[left:i + 1]]
        right = bisect_right(times, time + .16, lo=i + 1)
        after = [item[2] for item in motion[i + 1:right]]
        if len(after) < 3:
            continue
        travel = abs(sum(before))
        remaining = sum(abs(dx) for dx in after)
        if (travel >= .22 and travel >= .8 * sum(abs(dx) for dx in before)
                and abs(change) / elapsed >= .62 and remaining <= .036):
            views[frame] = travel - remaining

        near = bisect_left(times, time - .16, lo=left, hi=i)
        entry = before[near - left:]
        heading = sum(entry)
        sign = 1 if heading > 0 else -1
        reversal = -sum(after) * sign
        # A direction change can fall between sampled frames, leaving a nearly still frame at its tip.
        if (abs(heading) >= .050 and reversal >= .065 and change * sign >= -.004
                and sum(max(0., dx * sign) for dx in after) <= .012
                and sum(dx * sign > .004 for dx in entry) >= 3 and sum(dx * sign < -.004 for dx in after) >= 3):
            views[frame] = max(views.get(frame, 0), abs(heading) + reversal)
    return views


def camera_motion(sequence, targets, mask, check):
    frames = set()
    times = sequence.times
    rate = 1 / 35
    for target in targets:
        left = max(0, bisect_right(times, target['start'] + .000002) - 1)
        end = bisect_left(times, target['start'] + target['duration'] - .000002)
        k = left
        while k < end:
            frames.add(k)
            k = bisect_left(times, times[k] + rate, lo=k + 1, hi=end)
    if not frames:
        return []
    video = cv2.VideoCapture(str(sequence.video), cv2.CAP_FFMPEG)
    previous, previous_time = None, 0
    reading = []
    clahe = cv2.createCLAHE(clipLimit=1.6, tileGridSize=(8, 8))
    height, width = mask.shape
    uniform = (min(540, width), max(1, round(height * min(540, width) / width)))
    motion_mask = cv2.resize(mask, uniform, interpolation=cv2.INTER_NEAREST)
    try:
        for index in range(max(frames) + 1):
            if index % 30 == 0:
                check()
            if not video.grab():
                break
            if index not in frames:
                continue
            ok, picture = video.retrieve()
            if not ok:
                continue
            gray = cv2.cvtColor(cv2.resize(picture, uniform, interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
            gray = clahe.apply(gray)
            stamp = times[index]
            dx, dy = background_shift(previous, gray, motion_mask) if previous is not None and stamp - previous_time <= .1 else (0., 0.)
            previous, previous_time = gray, stamp
            reading.append((index, stamp, dx, dy))
    finally:
        video.release()
    return reading


def cast_window(frames, returns, anchors):
    """Inspect a short run of original views, including the time after a return."""
    if len(frames) < 10:
        return []
    by_index = {frame.frame: frame for frame in frames}
    partial = [
        [item for item in group if item['into'] in by_index]
        for group in returns if group[0]['method'] == 'region'
    ]
    return_path = max(partial, key=len, default=[])
    if len(return_path) >= 4:
        start = return_path[0]['at'] + .32
        stop = min(frames[-1].time - .12, return_path[-1]['at'] + .16)
    else:
        pairs = list(zip(anchors, anchors[1:]))
        if not pairs:
            return []
        first, last = max(pairs, key=lambda pair: pair[1]['time'] - pair[0]['time'])
        if last['time'] - first['time'] < .9:
            return []
        start, stop = first['time'], last['time']
    samples = [view for view in frames if start <= view.time <= stop]
    if len(samples) < 3:
        return []
    chosen = [samples[i].frame for i in np.linspace(0, len(samples) - 1, min(8, len(samples)), dtype=int)]
    # Include the immediately preceding source pose. A small, briefly visible
    # figure can change its stance between adjacent samples after a turn.
    return sorted(set(chosen + [index - 1 for index in chosen[1:] if index > chosen[0] + 1]))


def choose_detail(frames, reading):
    """Use a visible witness of a new figure, with evidence in neighboring samples."""
    tracks = defaultdict(list)
    for entry in reading.frames:
        for figure in entry.figures:
            if figure.kind not in FIGURE_KINDS:
                continue
            left, top, right, bottom = figure.box
            if not (24 <= bottom - top <= 280 and 12 <= right - left <= 200):
                continue
            tracks[figure.track].append((entry.number, figure))
    choices = []
    for observations in tracks.values():
        observations.sort(key=lambda item: item[0])
        if len(observations) < 2 or observations[0][0] == 1:
            continue
        # Ignore a head-sized hint if the next source view shows a clearly
        # recognizable silhouette, then prefer the earliest clear view.
        max_height = max(figure.box[3] - figure.box[1] for _, figure in observations)
        height = max_height * .62 if max_height < 58 else max(58, max_height * .62)
        number, figure = next((number, figure) for number, figure in observations
                              if figure.box[3] - figure.box[1] >= height)
        choices.append((len(observations), number, figure))
    if not choices:
        return None
    _, number, figure = min(choices, key=lambda item: (item[0], item[1]))
    return frames[number - 1], figure


def read_cast(engine, row, context, sources, asset, frame_numbers):
    from .assistant_files import image_input
    from .inference import director_call
    from .prompts import ROUTER_MODEL
    from .voiceover import COMPLETED_STEP, fal_step

    owner = row['owner']
    signature = fingerprint([asset, frame_numbers, row['value']['inferenceProfiles'][ROLE], CAST_SCAN])
    cache = sources.cache_dir(asset) / ('cast-' + signature[:32] + '.json')
    try:
        return CastReadings.model_validate_json(cache.read_text(encoding='utf-8'))
    except (FileNotFoundError, ValueError):
        pass
    context.patch(dict(phase='route_cast', progress='Проверяем видимость фигур между опорами'))
    pictures = [image_input(sources.frame(owner, asset, frame, False))['image_url'] for frame in frame_numbers]
    body = dict(model=ROUTER_MODEL, temperature=0, max_tokens=3600, system_prompt=CAST_SCAN,
                prompt=f'The samples are in order from 1 to {len(frame_numbers)}. List the visible figures in each sample.',
                image_urls=pictures)
    reply = director_call(engine, row, context, ROLE, 'route-cast-' + signature[:24], fal_step, 'openrouter/router/vision', body)
    output = re.sub(r'^\s*```(?:json)?\s*|\s*```\s*$', '', reply['output'].strip())
    try:
        readings = CastReadings.model_validate_json(output)
        if sorted(frame.number for frame in readings.frames) != list(range(1, len(frame_numbers) + 1)):
            raise ValueError('Номера исходных кадров в ответе не совпали.')
    except ValueError:
        context.patch(dict(providerTerminalError=True, submissionState='completed'))
        raise ValueError('Не удалось проверить фигуры в исходном видео.') from None
    from .store import uid
    tmp = cache.with_name(uid() + '.json')
    try:
        tmp.write_text(readings.model_dump_json(), encoding='utf-8')
        tmp.replace(cache)
    finally:
        tmp.unlink(missing_ok=True)
    context.patch(dict(COMPLETED_STEP, directorReply=None, stepRequestId=None, phase='route_analysis',
                       providerState=None, queuePosition=None))
    return readings
