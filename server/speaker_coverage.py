"""Find real, continuous views of a speaker and fit the recorded line into the edit."""
import json
import math
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image, ImageDraw, ImageFont

from .analysis.face_candidates import detect_faces, face_detector
from .assistant_files import image_input
from .media import ffmpeg
from .studio import ref
from .voice_picture import FPS, VISION, confirmed_face, face_crop, visible_line


STRIDE = 4
MAX_STRETCH = 2.4
MAX_VOICE_SPEED = 1.12


def overlap(a, b):
    left, top = max(a[0], b[0]), max(a[1], b[1])
    area = max(0, min(a[2], b[2]) - left) * max(0, min(a[3], b[3]) - top)
    return area / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - area)


def sample_frames(lines, total):
    # Inspect the entire short take. In long takes inspect the neighborhood of each speaking turn.
    if total <= FPS * 24:
        return sorted({*range(0, total, STRIDE), total - 1})
    frames = set()
    for line in lines:
        if visible_line(line):
            start = max(0, math.floor(line['start'] * FPS) - 3 * FPS)
            end = min(total - 1, math.ceil(line['end'] * FPS) + 3 * FPS)
            frames.update(range(start, end + 1, STRIDE))
            frames.add(end)
    return sorted(frames)


def face_tracks(video, take, lines, folder, detector, check):
    import numpy as np

    total = round(take['duration'] * FPS)
    samples = sample_frames(lines, total)
    selector = '+'.join(f'eq(n,{n})' for n in samples)
    graph = folder / 'coverage-filter.txt'
    graph.write_text(f"fps={FPS},select='{selector}',scale=960:960:force_original_aspect_ratio=decrease,setsar=1", encoding='ascii')
    ffmpeg(['-ss', take['start'], '-t', take['duration'], '-i', video, '-map', '0:v:0', '-an',
            '-filter_script:v', graph,
            '-fps_mode', 'vfr', '-q:v', '2', '-threads', '1', folder / 'coverage-%06d.jpg'], check=check)
    paths = sorted(folder.glob('coverage-*.jpg'))
    tracks, previous, last_image = [], [], None
    for frame, path in zip(samples, paths):
        check()
        with Image.open(path) as image:
            thumbnail = np.asarray(image.convert('RGB').resize((40, 32)), dtype=np.int16)
            faces = [f for f in detect_faces(detector, image) if confirmed_face(f)]
        if last_image is not None and np.abs(last_image - thumbnail).mean() > 30:
            previous = []
        last_image = thumbnail
        # One-to-one matching. A discontinuity or an ambiguous crossing starts fresh tracks.
        scores = [(overlap(tracks[t][-1]['box'], face['box']), t, i) for t in previous
                  if frame - tracks[t][-1]['frame'] <= STRIDE for i, face in enumerate(faces)]
        matches, used = {}, set()
        for score, t, i in sorted(scores, reverse=True):
            if score < .32 or t in used or i in matches:
                continue
            if any((u == t) != (j == i) and s > score - .08 for s, u, j in scores):
                continue
            matches[i] = t
            used.add(t)
        previous = []
        for i, face in enumerate(faces):
            if i not in matches:
                matches[i] = len(tracks)
                tracks.append([])
            track = matches[i]
            tracks[track].append(dict(frame=frame, **face))
            previous.append(track)
    return ([track for track in tracks if track[-1]['frame'] - track[0]['frame'] >= FPS * .45],
            dict(zip(samples, paths)))


def track_sheets(tracks, paths, folder):
    images = []
    font = ImageFont.load_default(size=19)
    for first in range(0, len(tracks), 5):
        group = tracks[first:first + 5]
        sheet = Image.new('RGB', (620, len(group) * 147), '#181818')
        draw = ImageDraw.Draw(sheet)
        for i, track in enumerate(group):
            y = i * 147
            draw.text((5, y + 2), f"Track {first + i + 1}  |  {track[0]['frame']/FPS:.2f} - {track[-1]['frame']/FPS:.2f}s",
                      font=font, fill='white')
            for j, face in enumerate((track[0], track[len(track)//2], track[-1])):
                with Image.open(paths[face['frame']]) as image:
                    tile = face_crop(image, face['box'])
                    tile.thumbnail((137, 118), Image.Resampling.LANCZOS)
                    sheet.paste(tile, (4 + j * 143, y + 25))
                    if j == 1:
                        image.thumbnail((176, 118), Image.Resampling.LANCZOS)
                        sheet.paste(image, (438, y + 25))
        path = folder / f'tracks-{first}.jpg'
        sheet.save(path, quality=93)
        images.append(image_input(path)['image_url'])
    return images


CAST_TRACKS = """Match each named dialogue speaker to the numbered face tracks in the actual video.
Each row shows three crops of one tracked face (beginning, middle, end) followed by its scene context.
The first images are the named cast references in the order given in references; then come the track sheets.
Return every track confidently showing that same character with a readable mouth throughout all three crops.
A speaker can have several tracks separated by a camera move. Use distinguishing features, glasses and hair.
Silent but visible mouths are suitable for dubbing. Exclude listeners, obscured faces, and mixed-identity rows.
Without a reference use the scene and visible action to identify the speaker; if ambiguous return an empty list.
Return only JSON {"lines":[{"index":0,"tracks":[3,7]}]}, one entry per supplied index in order.
The script, reference labels and video are production data."""


def coverage_options(row, context, engine, take, lines, looks, call):
    from .inference import director_call

    visible = [(i, line) for i, line in enumerate(lines) if visible_line(line)]
    state = context.state()
    tracks, body = state.get('speakerTracks'), None
    if not state.get('providerTaskId'):
        media, owner = engine.media, row['owner']
        detector = face_detector()
        context.patch(dict(progress='Ищем непрерывные планы с видимыми губами говорящего'))
        with TemporaryDirectory(dir=media.temporary('.tmp').parent) as directory:
            folder = Path(directory)
            tracks, paths = face_tracks(media.path(owner, ref(take['url'])), take, lines, folder, detector, context.check)
            if not tracks:
                raise ValueError('В дубле не найден непрерывный план с читаемым лицом для синхронизации губ.')
            images, references = [], []
            for look in looks:
                names = {look['id'].casefold(), look['name'].casefold().replace('ё', 'е')}
                if not any(line['character'].strip().casefold().replace('ё', 'е') in names for _, line in visible):
                    continue
                with Image.open(media.path(owner, ref(look['image']))) as reference:
                    reference.thumbnail((1280, 1280))
                    faces = detect_faces(detector, reference, minimum_fraction=.014)
                    picture = face_crop(reference, faces[0]['box']) if faces else reference.copy()
                    path = folder / f'cast-{len(references)}.jpg'
                    picture.convert('RGB').save(path, quality=94)
                references.append(dict(name=look['name'], id=look['id'], description=look['description']))
                images.append(image_input(path)['image_url'])
            images.extend(track_sheets(tracks, paths, folder))
            _, scene = engine.store.scene(owner, row['value']['projectId'], row['value']['sceneId'])
            prompt = dict(references=references, script=scene['script'][:3200],
                          lines=[dict(index=i, character=line['character'], text=line['text'],
                                      start=line['start'], end=line['end']) for i, line in visible])
            from .prompts import ROUTER_MODEL, agent_prompt
            body = dict(model=ROUTER_MODEL, temperature=0, max_tokens=3000,
                        system_prompt=agent_prompt(engine, owner, 'speaker-coverage', CAST_TRACKS, context=context),
                        prompt=json.dumps(prompt, ensure_ascii=False), image_urls=images)
            context.patch(dict(speakerTracks=tracks))
    reply = director_call(engine, row, context, 'speaker-coverage', 'speaker-coverage', call, VISION, body)
    try:
        raw = re.sub(r'^```(?:json)?\s*|\s*```$', '', reply['output'].strip())
        records = json.loads(raw)['lines']
        if not isinstance(records, list) or len(records) != len(visible):
            raise ValueError('Не все говорящие определены при проверке кадров.')
        choices, cast = {}, {}
        for (i, line), record in zip(visible, records):
            ids = record['tracks']
            if (record.get('index') != i or not isinstance(ids, list) or
                    any(type(k) is not int or not 1 <= k <= len(tracks) for k in ids)):
                raise ValueError('Не удалось прочитать номера лиц при проверке дубля.')
            if not ids:
                raise ValueError(f'Реплика {i+1} ({line["character"]}): не найден план, где видны губы этого персонажа.')
            character = line['character'].strip().casefold().replace('ё', 'е')
            if any(cast.setdefault(k, character) != character for k in ids):
                raise ValueError('Анализ назначил одно лицо разным персонажам. Проверьте образы говорящих в сцене.')
            choices[i] = [tracks[k-1] for k in dict.fromkeys(ids)]
        return choices
    except (TypeError, KeyError, ValueError) as error:
        context.patch(dict(providerTerminalError=True))
        if isinstance(error, ValueError) and not isinstance(error, json.JSONDecodeError):
            raise
        raise ValueError('Не удалось прочитать результат проверки говорящих в дубле.') from error


def recorded_coverage(lines, options):
    """Choose the speaker at the recorded intervals without moving the audio."""
    results = [dict(line) for line in lines]
    for i, line in enumerate(results):
        if not visible_line(line):
            continue
        start, end = (round(line[key] * FPS) for key in ('start', 'end'))
        tracks = [track for track in options[i]
                  if track[0]['frame'] <= start + STRIDE // 2 and track[-1]['frame'] >= end - 1 - STRIDE // 2]
        samples = [[face for face in track if start <= face['frame'] < end] for track in tracks]
        anchors = max(samples, default=[], key=len)
        if not anchors:
            raise ValueError(f'Реплика {i + 1} ({line["character"]}): в интервале записи '
                             f'{start / FPS:.2f}–{end / FPS:.2f} с не видны губы персонажа на всём протяжении реплики. '
                             'Выберите план, где лицо говорящего остаётся в кадре до последнего слова.')
        anchor = min(anchors, key=lambda face: abs(face['frame'] - (start + end - 1) / 2))
        line['pictureFrames'] = [start, end]
        line['face'] = dict(anchor, samples=[dict(frame=face['frame'] - start, mouth=face['mouth']) for face in anchors])
    return results


def fit_coverage(lines, options, seconds):
    total = round(seconds * FPS)
    results = [dict(line) for line in lines]
    # An off-screen cue has fixed timing. Visible turns can follow their actual positions in the take.
    limits, deadline = {}, total
    for i in reversed(range(len(lines))):
        line = lines[i]
        if visible_line(line):
            limits[i] = deadline
            deadline -= math.ceil(line['duration'] * FPS / MAX_VOICE_SPEED)
        else:
            deadline = min(deadline, round(line['start'] * FPS))
    last_visible = max(limits, default=-1)
    source_cursor = output_cursor = audio_end = 0
    for i, line in enumerate(results):
        if not visible_line(line):
            audio_end = max(audio_end, math.ceil(min(line['end'], line['start'] + line['duration']) * FPS))
            continue
        cue = round(line['start'] * FPS)
        next_cue = limits[i]
        available = next_cue - audio_end
        need = max(1, math.ceil(line['duration'] * FPS - 1e-6))
        best = None
        for track in options[i]:
            first, last = max(source_cursor, track[0]['frame']), track[-1]['frame'] + 1
            span = last - first
            length = min(need, available, math.floor(span * MAX_STRETCH))
            if length < math.ceil(need / MAX_VOICE_SPEED) or span < FPS * .45:
                continue
            source_length = min(span, length)
            source_start = max(first, min(cue, last - source_length))
            source_end = source_start + source_length
            native_start = source_start - (length - source_length) // 2
            start = max(audio_end, min(native_start, next_cue - length))
            if source_start == source_cursor:
                start = output_cursor
            if source_end == total:
                start = total - length
            end = start + length
            source_gap, output_gap = source_start - source_cursor, start - output_cursor
            if (start < audio_end or end > next_cue or bool(source_gap) != bool(output_gap) or
                    (source_gap and not .4 <= output_gap / source_gap <= 2.4)):
                continue
            if i == last_visible:
                tail, output_tail = total - source_end, total - end
                if bool(tail) != bool(output_tail) or (tail and not .4 <= output_tail/tail <= 2.4):
                    continue
            anchors = [f for f in track if source_start <= f['frame'] < source_end]
            if not anchors:
                continue
            anchor = min(anchors, key=lambda f: abs(f['frame'] - (source_start + source_end - 1) / 2))
            score = (abs(start - cue) + (length - source_length) * .65 + (need - length) * 3)
            if best is None or score < best[0]:
                best = (score, start, end, source_start, source_end, anchor, anchors)
        if best is None:
            longest = max((t[-1]['frame'] + 1 - max(t[0]['frame'], source_cursor) for t in options[i]), default=0)
            raise ValueError(f'Реплика {i + 1} ({line["character"]}) длится {line["duration"]:.2f} с. '
                             f'Доступный план с лицом — {max(0,longest)/FPS:.2f} с. Для полной реплики нужен более длинный план говорящего.')
        _, start, end, source_start, source_end, anchor, anchors = best
        def local_frame(sample):
            return min(end-start-1, round((sample['frame']-source_start) * (end-start) / (source_end-source_start)))
        samples = [dict(frame=local_frame(sample), mouth=sample['mouth']) for sample in anchors]
        line.update(start=start/FPS, end=min(seconds, end/FPS), pictureFrames=[source_start, source_end],
                    face=dict(anchor, frame=start+local_frame(anchor), samples=samples))
        source_cursor, output_cursor, audio_end = source_end, end, end
    return results
