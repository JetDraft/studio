"""Check the selected mouth throughout the spoken clip and correct small measured lags."""
import json
import math

import cv2
import numpy as np
from PIL import Image

from .analysis.face_candidates import detect_faces, face_detector
from .media import ffmpeg, inspect, process, retime_video
from .speaker_coverage import overlap
from .voice_picture import FPS


def tracked_lip_edits(original, processed, samples, check):
    size = 512
    by_frame = {sample['frame']: sample['mouth'] for sample in samples}
    selector = '+'.join(f'eq(n,{n})' for n in sorted(by_frame))
    def pixels(path):
        raw = ffmpeg(['-i', path, '-an', '-vf', f"fps={FPS},select='{selector}',scale={size}:{size},format=gray",
                      '-fps_mode', 'vfr', '-threads','1', '-f','rawvideo','pipe:1'], check=check)
        return np.frombuffer(raw, np.uint8).reshape((-1,size,size))
    before, after = pixels(original), pixels(processed)
    changed = []
    for n, a, b in zip(sorted(by_frame), before, after):
        x1, y1, x2, y2 = [round(v * size) for v in by_frame[n]]
        difference = cv2.absdiff(a,b)
        mouth = difference[y1:y2, x1:x2]
        cheek = difference[max(0, y1-(y2-y1)):y1, x1:x2]
        if mouth.size and cheek.size and (mouth > 12).mean() >= max(.025, 1.4 * (cheek > 12).mean()):
            changed.append(n)
    return len(changed) >= max(2, math.ceil(len(by_frame)*.12)) and changed[-1] - changed[0] >= 3


def speaker_crops(source, face, anchor, folder, check):
    clip = folder / 'face-review.mp4'
    ffmpeg(['-i', source, '-an', '-vf', 'fps=25,scale=960:960:force_original_aspect_ratio=decrease:force_divisible_by=2',
            '-c:v', 'libx264', '-crf', '16', '-preset', 'veryfast', clip], check=check)
    capture = cv2.VideoCapture(str(clip))
    try:
        count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
        anchor = min(count - 1, round(anchor * 25 / FPS))
        samples = sorted({*range(0, count, 4), anchor, count - 1})
        detector = face_detector()
        detections = {}
        for i in samples:
            check()
            capture.set(cv2.CAP_PROP_POS_FRAMES, i)
            valid, frame = capture.read()
            if not valid:
                raise ValueError('Не удалось прочитать кадр для проверки синхронности речи.')
            image = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
            detections[i] = [f['box'] for f in detect_faces(detector, image)]
        found = {}
        for sequence in ([i for i in samples if i >= anchor], [i for i in reversed(samples) if i <= anchor]):
            previous = face['box']
            for i in sequence:
                box = max(detections[i], key=lambda b: overlap(previous, b), default=None)
                if box is not None and overlap(previous, box) >= .24:
                    found[i] = previous = box
        if anchor not in found or len(found) < len(samples) * .8 or max(np.diff(sorted(found)), default=0) > 9:
            raise ValueError('Лицо говорящего теряется во время реплики. Синхронность губ не подтверждена.')
        frames = sorted(found)
        boxes = np.array([found[i] for i in frames])
        width, height = image.size
        box = np.stack([np.interp(range(count), frames, side) for side in boxes.T]) * np.array([[width],[height],[width],[height]])
        centers = np.stack([(box[0]+box[2])/2, (box[1]+box[3])/2, np.maximum(box[2]-box[0], box[3]-box[1])/2])
        path = folder / 'face-crops.npy'
        crops = np.lib.format.open_memmap(path, mode='w+', dtype=np.uint8, shape=(count,224,224,3))
        capture.set(cv2.CAP_PROP_POS_FRAMES, 0)
        for i in range(count):
            if i % 12 == 0:
                check()
            valid, frame = capture.read()
            if not valid:
                raise ValueError('Неполный видеоряд при проверке губ.')
            x, y, radius = np.median(centers[:, max(0,i-6):min(count,i+7)], axis=1)
            # Same crop geometry as the original SyncNet evaluation pipeline (crop_scale=0.4).
            pad = math.ceil(radius * 1.8)
            frame = cv2.copyMakeBorder(frame, pad,pad,pad,pad,cv2.BORDER_CONSTANT,value=(110,110,110))
            x, y = x + pad, y + pad
            tile = frame[int(y-radius):int(y+1.8*radius), int(x-1.4*radius):int(x+1.4*radius)]
            crops[i] = cv2.resize(tile, (224,224))
        del crops
        return path
    finally:
        capture.release()


def measure_lips(config, clip, audio, face, anchor, folder, check):
    crops = speaker_crops(clip, face, anchor, folder, check)
    wave = folder / 'review-16k.wav'
    ffmpeg(['-i', audio, '-ac', '1', '-ar', '16000', wave], check=check)
    runtime = config.runtime
    result = process([runtime['syncCheckPython'], config.root / 'server/analysis/lip_timing.py',
                      runtime['syncCheckModel'], crops, wave], check=check)
    return json.loads(result)


def compensate_lag(clip, frames, lag, output, check):
    # Keep both boundary poses, easing the offset in/out at the ends of the speaking turn.
    edge = min(frames // 3, max(6, abs(lag) * 3))
    cuts = [(0, edge, edge + lag), (edge, frames - edge, frames - 2 * edge), (frames - edge, frames, edge - lag)]
    retime_video(clip, cuts, frames, output, check)


def review_timing(config, clip, audio, face, anchor, frames, folder, check):
    if not config.runtime.get('syncCheckModel') or not config.runtime.get('syncCheckPython') or frames < FPS:
        return None
    def measurement(path):
        result = measure_lips(config, path, audio, face, anchor, folder, check)
        if not result or result['confidence'] < 2 or result['distance'] > 13:
            raise ValueError('Движения губ не подтверждают произнесённую фразу. Новый дубль не установлен.')
        return result
    before = measurement(clip)
    report = dict(before=before, after=before)
    if abs(before['lag']) <= 1:
        return report
    if abs(before['lag']) >= before['window'] or abs(before['lag']) > 4:
        raise ValueError(f'Проверка обнаружила сдвиг губ на {abs(before["lag"])*40} мс. Новый дубль не установлен.')
    corrected = folder / 'corrected.mp4'
    compensate_lag(clip, frames, round(before['lag'] * FPS / 25), corrected, check)
    after = measurement(corrected)
    if abs(after['lag']) > 1 or abs(inspect(corrected)['durationMs'] - frames * 1000 / FPS) > 2:
        raise ValueError('После коррекции губы и голос расходятся больше чем на один кадр. Новый дубль не установлен.')
    corrected.replace(clip)
    report['after'] = after
    return report
