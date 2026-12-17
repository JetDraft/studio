"""Read real source frames from a completed local analysis or an uploaded video."""
import csv
import json
import math
from dataclasses import dataclass
from fractions import Fraction
from functools import lru_cache
from pathlib import Path
from threading import Lock, Semaphore

from fastapi import HTTPException
from PIL import Image

from .media import ffmpeg, process
from .store import uid


@dataclass
class Sequence:
    times: list
    files: list | None
    root: Path | None
    video: Path
    shift: float
    info: dict


class SourceFrames:
    def __init__(self, media):
        self.media = media
        self.locks = [Lock() for _ in range(32)]
        self.decoders = Semaphore(3)
        self.cached_index = lru_cache(maxsize=6)(self._index)

    def cache_dir(self, media_id):
        return self.media.config.data / 'tasks' / 'source-frames' / media_id

    def take_strip(self, owner, project_id, take, count):
        from .studio import fingerprint, ref
        folder = self.media.config.data / 'tasks' / 'take-strips' / fingerprint([owner, project_id])
        target = folder / (fingerprint([take['url'], take['start'], take['duration'], count]) + '.jpg')
        with self.locks[hash(target) % len(self.locks)], self.decoders:
            if target.is_file():
                return target
            path = self.media.path(owner, ref(take['url']))
            folder.mkdir(parents=True, exist_ok=True)
            temp = folder / (uid() + '.jpg')
            try:
                # Pad the tail for clips with fewer decoded frames than tiles.
                filters = (f"fps={count / take['duration']:.12g}:start_time=0:round=up,"
                           f"scale=128:72:force_original_aspect_ratio=increase,crop=128:72,setsar=1,"
                           f"tpad=stop_mode=clone:stop={count},tile={count}x1")
                ffmpeg(['-ss', take['start'], '-t', take['duration'], '-i', path, '-map', '0:v:0',
                        '-an', '-vf', filters, '-frames:v', 1, '-threads', 1, '-q:v', 4, temp])
                temp.replace(target)
            finally:
                temp.unlink(missing_ok=True)
        return target

    def sequence(self, owner, media_id):
        row = self.media.record(owner, media_id)
        if not row['mime'].startswith('video/') and not row['metadata'].get('width'):
            raise HTTPException(415, 'Нужен видеоисточник.')
        with self.locks[hash(media_id) % len(self.locks)]:
            return self.cached_index(owner, media_id, row['sha256'], row['metadata'].get('frameAnalysis'))

    def _index(self, owner, media_id, digest, preferred):
        video = self.media.path(owner, {'assetId': media_id})
        with self.media.store.connect() as db:
            jobs = db.execute("""SELECT id FROM jobs WHERE owner=? AND
                json_extract(document, '$.kind')='analyze' AND
                json_extract(document, '$.request.media.assetId')=? ORDER BY (id=?) DESC, created DESC""",
                (owner, media_id, preferred or '')).fetchall()
        files, root, shift = None, None, 0.
        for job in jobs:
            base = self.media.config.data / 'tasks' / job['id'] / 'analysis'
            if not (base / 'manifest.json').is_file() or not (base / 'frames.csv').is_file():
                continue
            manifest = json.loads((base / 'manifest.json').read_text(encoding='utf-8-sig'))
            if manifest.get('source_sha256') != digest or manifest.get('status') != 'complete':
                continue
            with (base / 'frames.csv').open(encoding='utf-8-sig', newline='') as stream:
                rows = list(csv.DictReader(stream))
            if len(rows) != manifest.get('video', {}).get('decoded_frames'):
                continue
            times = [float(row['time_s']) for row in rows]
            files = [row['file'] for row in rows]
            root = base.resolve()
            break
        else:
            folder = self.cache_dir(media_id)
            folder.mkdir(parents=True, exist_ok=True)
            cached = folder / 'index.json'
            if cached.is_file():
                data = json.loads(cached.read_text(encoding='utf-8'))
                times, shift = data['times'], data['shift']
            else:
                data = json.loads(process(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_frames',
                    '-show_entries', 'frame=best_effort_timestamp_time:stream=avg_frame_rate:format=start_time',
                    '-of', 'json', str(video)], timeout=7200))
                if not data.get('frames'):
                    raise HTTPException(422, 'В источнике нет декодируемых кадров.')
                rate = data['streams'][0].get('avg_frame_rate', '0/0')
                step = 1 / float(Fraction(rate)) if rate not in ('0/0', '0/1', '0', 'N/A') else 1 / 24
                times = []
                for frame in data['frames']:
                    value = frame.get('best_effort_timestamp_time')
                    times.append(float(value) if value not in (None, 'N/A') else (times[-1] + step if times else 0))
                first = times[0]
                shift = first - float(data.get('format', {}).get('start_time', first))
                times = [t - first for t in times]
                tmp = folder / (uid() + '.json')
                tmp.write_text(json.dumps({'times': times, 'shift': shift}, separators=(',', ':')), encoding='utf-8')
                tmp.replace(cached)
        if not times or any(not math.isfinite(t) for t in times) or any(a > b for a, b in zip(times, times[1:])):
            raise HTTPException(422, 'Невозможно прочитать таймкоды кадров.')
        count = len(times)
        step = times[-1] / (count - 1) if count > 1 else 0
        regular = all(abs(t - i * step) <= .000002 for i, t in enumerate(times))
        info = {'count': count, 'step': step} if regular else {'count': count, 'times': times}
        return Sequence(times, files, root, video, shift, info)

    def frame(self, owner, media_id, index, thumb):
        sequence = self.sequence(owner, media_id)
        if not 0 <= index < len(sequence.times):
            raise HTTPException(404, 'Кадр выходит за пределы источника.')
        original = None
        if sequence.files is not None:
            candidate = (sequence.root / sequence.files[index]).resolve()
            if candidate.is_relative_to(sequence.root) and candidate.is_file():
                original = candidate
        if original and not thumb:
            return original
        folder = self.cache_dir(media_id)
        target = folder / (f'{index}-thumb.jpg' if thumb else f'{index}.png')
        if target.is_file():
            return target
        folder.mkdir(parents=True, exist_ok=True)
        with self.locks[hash(target) % len(self.locks)], self.decoders:
            if target.is_file():
                return target
            tmp = folder / (uid() + target.suffix)
            try:
                if original:
                    with Image.open(original) as image:
                        image.thumbnail((200, 128))
                        image.convert('RGB').save(tmp, quality=82)
                else:
                    t = sequence.times[index]
                    # Seek inside the interval preceding the target PTS so rounding cannot skip it.
                    before = (sequence.times[index - 1] + t) / 2 if index else 0
                    start = max(0., sequence.shift + before)
                    args = ['-ss', f'{start:.9f}', '-i', sequence.video, '-map', '0:v:0', '-frames:v', 1]
                    if thumb:
                        args += ['-vf', 'scale=200:128:force_original_aspect_ratio=decrease', '-q:v', 4]
                    ffmpeg([*args, '-threads', 1, tmp])
                tmp.replace(target)
            finally:
                tmp.unlink(missing_ok=True)
        return target
