import hashlib
import json
import mimetypes
import os
import subprocess
import threading
import time
import wave
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from fastapi import HTTPException
from PIL import Image

from .caption_overlay import burn_script, caption_filter
from .directing import finish_cuts, grade_filters, mastering, voice_filters
from .model_catalog import enabled_runtime
from .store import uid
from .transitions import video_graph


MUSIC_SLICE_TITLE = 'Музыка сцены'
VIDU_MP3_FRAME_MS = 24  # 1,152 samples at the 48 kHz used by source_audio.
VIDU_MP3_TAIL_MARGIN_MS = 100


def mp3_packet_duration_ms(path, check=lambda: None):
    report = json.loads(process(['ffprobe', '-v', 'error', '-select_streams', 'a:0', '-show_entries',
                                'stream=time_base:packet=duration', '-of', 'json', str(path)], check=check, timeout=30))
    ticks = sum(int(packet['duration']) for packet in report['packets'])
    return 1000 * ticks * Fraction(report['streams'][0]['time_base'])


def audio_cuts(project, basis='result', *, preview=True):
    draft = not preview and project.get('draft')
    quick_export = draft and not project.get('animatic')
    cuts = []
    for scene in project['scenes']:
        takes = {take['id']: take for take in scene['takes']}
        take = takes.get(scene.get('takeId'))
        if preview or (quick_export and take is None):
            take = takes.get(scene.get('previewTakeId')) or take or next(reversed(takes.values()), None)
        draft_seconds = scene['seconds'] if draft and scene.get('source') else draft_scene_seconds(scene)
        seconds = (take['duration'] if take else draft_seconds) if basis == 'result' else scene['seconds']
        cuts.append((scene, take, max(1, round(seconds * 24))))
    return finish_cuts(project, cuts)


def fade_lengths(fader, duration):
    left, right = fader.get('fadeIn', 0), fader.get('fadeOut', 0)
    if left + right > duration:
        scale = duration / (left + right)
        left, right = left * scale, right * scale
    return left, right


def volume_filter(fader, duration, *, gain=1, at=0, start_gain=0, end_gain=0):
    level = fader.get('gain', 1) * gain
    fade_in, fade_out = fade_lengths(fader, duration)
    if not (fade_in or fade_out):
        return f'volume={level}'
    time = f'(t+{at})' if at else 't'
    expression = str(level)
    if fade_out:
        start = duration - fade_out
        expression = f'if(gte({time},{start}),{level}+({end_gain}-{level})*min(1,({time}-{start})/{fade_out}),{expression})'
    if fade_in:
        expression = f'if(lt({time},{fade_in}),{start_gain}+({level}-{start_gain})*{time}/{fade_in},{expression})'
    return f"aeval=exprs='val(0)*({expression})|val(1)*({expression})':c=stereo"


def music_sections(project, cuts):
    if not (bed := project.get('musicBed')):
        return {}
    # Put the same gain at a shared edge even when both scenes have a fade.
    levels, fades, inactive = [], [], []
    for scene, _, frames in cuts:
        fader = scene.get('audioLanes', {}).get('music', {})
        muted = fader.get('muted', False)
        inactive.append(muted)
        levels.append(0 if muted else fader.get('gain', 1))
        fades.append((0, 0) if muted else fade_lengths(fader, frames / 24))
    edges = [0]
    for i, (before, after) in enumerate(zip(levels, levels[1:])):
        left, right = fades[i][1], fades[i + 1][0]
        if inactive[i] or inactive[i + 1]:
            edges.append(0)
        else:
            edges.append((before * right + after * left) / (left + right) if left + right else after)
    edges.append(0)
    sections = {}
    total = sum(frames for _, _, frames in cuts) / 24
    start = 0
    for i, (scene, _, frames) in enumerate(cuts):
        sections[scene['id']] = dict(bed=bed, project=project['id'], start=start / 24, total=total,
                                     entry=edges[i], exit=edges[i + 1])
        start += frames
    return sections


def process(command, check=lambda: None, timeout=1800):
    child = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
    started = time.monotonic()
    try:
        while True:
            check()
            if time.monotonic() - started > timeout:
                raise TimeoutError('Превышено время обработки медиа.')
            try:
                output, error = child.communicate(timeout=1)
                break
            except subprocess.TimeoutExpired:
                continue
        if child.returncode:
            raise RuntimeError(error.decode('utf-8', 'replace')[-1600:])
        return output
    finally:
        if child.poll() is None:
            child.kill()
            child.communicate()


def ffmpeg(args, **kwargs):
    return process(['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error', '-y', *map(str, args)], **kwargs)


def audible_recording(path, role, duration_ms, check):
    """A short impact can be intentional. A single click in a musical bed cannot."""
    import numpy as np

    required = 1 if role == 'effect' else min(12, max(1, duration_ms // 100))
    with wave.open(str(path), 'rb') as recording:
        rate = recording.getframerate()
        window = max(1, rate // 50) * recording.getnchannels()
        while block := recording.readframes(rate):
            check()
            data = np.frombuffer(block, dtype='<i2').astype(np.float32)
            if data.size % window:
                data = np.pad(data, (0, -data.size % window))
            energy = np.mean(data.reshape(-1, window) ** 2, axis=1)
            required -= np.count_nonzero(energy > 16 ** 2)
            if required <= 0:
                return True
    return False


def reject_generated_audio(context):
    context.patch(dict(providerTerminalError=True))
    raise ValueError('Модель вернула пустую или повреждённую аудиозапись.')


def inspect_generated_audio(path, context, *, minimum_ms=0):
    """Check completed downloads only. A transport error must remain resumable."""
    try:
        info = inspect(path)
    except (RuntimeError, ValueError, KeyError):
        reject_generated_audio(context)
    if not info['hasAudio'] or info['hasVideo'] or info['durationMs'] < max(1, minimum_ms):
        reject_generated_audio(context)
    return info


def check_generated_audio(path, role, context, *, minimum_ms=0):
    """Only check newly generated stems, never user material or scripted pauses."""
    info = inspect_generated_audio(path, context, minimum_ms=minimum_ms)
    with TemporaryDirectory(dir=path.parent) as folder:
        decoded = Path(folder) / 'check.wav'
        ffmpeg(['-i', path, '-map', '0:a:0', '-t', '600', '-ar', '24000', '-ac', '2',
                '-c:a', 'pcm_s16le', decoded], check=context.check)
        if not audible_recording(decoded, role, info['durationMs'], context.check):
            reject_generated_audio(context)
    return info


def tempo_filters(speed):
    if speed <= 0:
        raise ValueError('Неверная длительность звука.')
    filters = []
    while speed > 2:
        filters.append('atempo=2')
        speed /= 2
    while speed < .5:
        filters.append('atempo=0.5')
        speed *= 2
    if abs(speed-1) > 1e-8:
        filters.append(f'atempo={speed}')
    return filters


def film_size(resolution, aspect_ratio):
    short = int(resolution.rstrip('p'))
    long = round(short * 16 / 9 / 2) * 2
    return (short, long) if aspect_ratio == '9:16' else (long, short)


def film_filter(width, height, *, high_quality=False):
    if high_quality:
        # Use display aspect ratio and even dimensions for the square-pixel H.264 output.
        scale = (f"scale=w='max(2,trunc(min({width},{height}*dar)/2)*2)':"
                 f"h='max(2,trunc(min({height},{width}/dar)/2)*2)':flags=lanczos")
    else:
        scale = f'scale={width}:{height}:force_original_aspect_ratio=decrease'
    return f'{scale},pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1'


def retime_video(source, spans, frames, output, check, *, with_audio=False, continuous=False):
    filters, labels = [], []
    slopes = []
    for first, last, length in spans:
        if last == first and length == 0:
            continue
        if not (0 <= first < last <= frames and length > 0):
            raise ValueError('Не удалось сохранить границы сцены при подгонке видео к речи.')
        rate = length / (last - first)
        label = ''
        index = len(slopes)
        slopes.append((first, rate))
        if not continuous:
            chain = f'[0:v]fps=24,trim=start_frame={first}:end_frame={last},settb=AVTB,setpts=(PTS-STARTPTS)*{length}/{last-first}'
            if length > last - first:
                # Motion interpolation needs look-ahead at the last source pose.
                chain += ',tpad=stop_mode=clone:stop_duration=0.5,minterpolate=fps=24:mi_mode=mci:mc_mode=aobmc:vsbmc=1'
            else:
                chain += ',fps=24'
            label = f'[v{index}]'
            filters.append(chain + f',tpad=stop_mode=clone:stop_duration=0.5,trim=end_frame={length},setpts=PTS-STARTPTS{label}')
        if with_audio:
            speed = (1 / rate) ** .5
            audio = f'[a{index}]'
            filters.append(f'[0:a]atrim=start={first / 24:.7f}:end={last / 24:.7f},asetpts=PTS-STARTPTS,'
                           f'atempo={speed:.7f},atempo={speed:.7f},apad,atrim=duration={length / 24:.7f}{audio}')
            label += audio
        labels.append(label)
    if continuous:
        # Remap one clock across all segments so interpolation has real frames on both sides of each anchor.
        clock = f'N*{slopes[0][1]:.12f}'
        for (_, previous), (hinge, rate) in zip(slopes, slopes[1:]):
            clock += f'+max(0,N-{hinge})*{rate - previous:.12f}'
        filters.append(f"[0:v]fps=24,settb=AVTB,setpts='round(({clock})/(24*TB))',"
                       'tpad=stop_mode=clone:stop_duration=0.25,minterpolate=fps=24:mi_mode=mci:mc_mode=aobmc:vsbmc=1,'
                       f'trim=end_frame={frames}[out]')
        if with_audio:
            filters.append(''.join(labels) + f'concat=n={len(labels)}:v=0:a=1[sound]')
    else:
        filters.append(''.join(labels) + f'concat=n={len(labels)}:v=1:a={int(with_audio)}[joined]' + ('[sound]' if with_audio else ''))
        # Each span already has its exact frame count. Rebuild the 24 fps clock after concat
        # so FFmpeg 7 cannot widen a cut when an interpolated frame has a longer duration.
        filters.append('[joined]settb=1/24,setpts=N,fps=24[out]')
    sound = ['-map', '[sound]', '-c:a', 'aac'] if with_audio else ['-an']
    ffmpeg(['-i', source, '-filter_complex', ';'.join(filters), '-map', '[out]', *sound, '-frames:v', frames,
            '-c:v', 'libx264', '-preset', 'fast', '-crf', '17', '-pix_fmt', 'yuv420p', output], check=check)
    return output


def native_sound_take(scene, take):
    if not (take or {}).get('syncedVoice'):
        return take
    voice = scene['mix']['voice']
    if not scene.get('audioReset') or (voice['url'] and not voice['muted'] and voice['gain']):
        return None
    takes = {entry['id']: entry for entry in scene['takes']}
    visited = set()
    while take and take.get('syncedVoice') and take['id'] not in visited:
        visited.add(take['id'])
        take = takes.get(take.get('parentTakeId'))
    return take if take and not take.get('syncedVoice') else None


def draft_scene_seconds(scene):
    voice = scene.get('voiceover') or {}
    if voice.get('synthesis') and voice['track'] == scene['mix']['voice']['url']:
        return max(scene['seconds'], voice['seconds'])
    return scene['seconds']


def draft_stills(scene, frames, animatic):
    start, end = (scene['keys'][side]['image'] for side in ('first', 'last'))
    middle = [key for key in scene.get('middleKeys', []) if key['image']]
    opening = start or scene['sketch'] or (scene['frames'][0]['image'] if scene['frames'] else '') or (middle[0]['image'] if middle else '') or end
    if not opening:
        return []
    points = {0: opening}
    if animatic and frames > 3 * 24:
        for frame in middle:
            points[max(1, min(frames - 1, round(frame['at'] * 24)))] = frame['image']
        if end and end != points[max(points)]:
            cues = (scene.get('dialogue') or {}).get('cues', [])
            late = [cue['start'] for cue in cues if cue['start'] >= scene['seconds'] * .6]
            closing = round((max(late) if late else scene['seconds'] * .75) * 24)
            points[min(frames - 1, max(max(points) + 1, closing))] = end
    times = sorted(points)
    return [(points[start], finish - start) for start, finish in zip(times, [*times[1:], frames])]


def dialogue_subtitles(project, durations):
    def clock(seconds):
        hours, rest = divmod(round(seconds * 1000), 3600000)
        minutes, rest = divmod(rest, 60000)
        whole, millis = divmod(rest, 1000)
        return f'{hours:02}:{minutes:02}:{whole:02},{millis:03}'

    offset, entries = 0, []
    names = {v['id']: v['name'] for v in project.get('visuals', [])}
    for scene, duration in zip(project['scenes'], durations):
        shift = scene.get('voiceShift', 0)
        cues = (scene.get('dialogue') or {}).get('cues', []) or [
            line for line in (scene.get('voiceover') or {}).get('lines', []) if line.get('text')]
        title = scene.get('title', '').strip()
        if title:
            length = min(duration, 3, max(0, min((cue['start'] + shift for cue in cues), default=duration)))
            if length >= .5:
                entries.append(f'{len(entries) + 1}\n{clock(offset)} --> {clock(offset + length)}\n{title}\n')
        for cue in sorted(cues, key=lambda cue: cue['start']):
            text = cue['text'].strip()
            start, end = max(0, cue['start'] + shift), min(duration, cue['end'] + shift)
            if text and end > start:
                speaker = names.get(cue.get('character'), cue.get('character'))
                line = f"{speaker}: {text}" if speaker else text
                if title and length < .5 and start < 3:
                    line = title + '\n' + line
                entries.append(f'{len(entries) + 1}\n{clock(offset + start)} --> {clock(offset + end)}\n{line}\n')
        offset += duration
    return '\n'.join(entries)


def inspect(path, *, display_aspect=False):
    data = json.loads(process(['ffprobe', '-v', 'error', '-show_format', '-show_streams', '-of', 'json', str(path)], timeout=30))
    picture = next((s for s in data['streams'] if s['codec_type'] == 'video' and not s.get('disposition', {}).get('attached_pic')), None)
    video = picture or next((s for s in data['streams'] if s['codec_type'] == 'video'), None)
    audio = next((s for s in data['streams'] if s['codec_type'] == 'audio'), None)
    duration = float(data['format'].get('duration', 0))
    width, height = (video.get('width', 0), video.get('height', 0)) if video else (0, 0)
    info = dict(durationMs=round(duration * 1000), width=width, height=height, hasAudio=audio is not None,
                hasVideo=picture is not None, fps=video.get('avg_frame_rate') if video else None)
    if display_aspect and picture and width and height:
        left, _, right = (picture.get('display_aspect_ratio') or '').partition(':')
        ratio = int(left) / int(right) if left.isdigit() and right.isdigit() and int(left) and int(right) else width / height
        rotation = next((item['rotation'] for item in picture.get('side_data_list', []) if 'rotation' in item), 0)
        info['displayAspect'] = 1 / ratio if rotation % 180 == 90 else ratio
    return info


class Media:
    def __init__(self, store, vault=None):
        from .frame_depth import FrameDepth
        self.store = store
        self.config = store.config
        self.frame_depth = FrameDepth(self.config.data)
        self.vault = vault
        self.audio_locks = [threading.Lock() for _ in range(12)]
        self.music_lock = threading.Lock()

    def runtime_for(self, owner):
        document = self.vault.catalog(owner) if self.vault else None
        return enabled_runtime(document, self.config.runtime)

    def save(self, owner, path, name=None, mime=None, metadata=None, *, project_id=None):
        from .project_files import working_job
        path = Path(path)
        media_id = uid()
        suffix = path.suffix.lower()
        mime = mime or mimetypes.guess_type(path.name)[0] or 'application/octet-stream'
        target = self.config.data / 'media' / (media_id + suffix)
        if path.resolve() != target.resolve():
            path.replace(target)
        try:
            with target.open('rb') as content:
                digest = hashlib.file_digest(content, 'sha256').hexdigest()
            with self.store.connect() as db:
                db.execute('INSERT INTO media VALUES(?,?,?,?,?,?,?,?)', (media_id, owner, target.name, name or path.name,
                           mime, target.stat().st_size, digest, json.dumps(metadata or {})))
                job = working_job.get()
                if job:
                    project_id = job['value']['projectId']
                if project_id:
                    if db.execute('SELECT 1 FROM deleted_projects WHERE owner=? AND project=?', (owner, project_id)).fetchone():
                        raise HTTPException(409, 'Проект уже удалён.')
                    db.execute('INSERT OR IGNORE INTO project_media VALUES(?,?,?)', (owner, project_id, media_id))
        except BaseException:
            target.unlink(missing_ok=True)
            raise
        return {'assetId': media_id}

    def path(self, owner, ref):
        if isinstance(ref, dict) and 'publicPath' in ref:
            path = (self.config.root / 'public' / str(ref['publicPath'])).resolve()
            base = (self.config.root / 'public').resolve()
            if path.is_relative_to(base) and path.is_file() and path.suffix in ('.mp4', '.webp', '.png', '.jpg', '.jpeg', '.mp3', '.wav', '.webm', '.ogg'):
                return path
        if isinstance(ref, dict) and 'assetId' in ref:
            with self.store.connect() as db:
                row = db.execute('SELECT path FROM media WHERE id=? AND owner=?', (ref['assetId'], owner)).fetchone()
            if row:
                path = self.config.data / 'media' / row['path']
                if path.is_file():
                    return path
        raise HTTPException(404, 'Медиафайл недоступен.')

    def record(self, owner, media_id):
        with self.store.connect() as db:
            row = db.execute('SELECT * FROM media WHERE id=? AND owner=?', (media_id, owner)).fetchone()
        if not row:
            raise HTTPException(404, 'Файл не найден.')
        return dict(row) | {'metadata': json.loads(row['metadata'])}

    def temporary(self, extension):
        from .project_files import working_job
        folder = self.config.data / 'tasks'
        job = working_job.get()
        if job:
            folder = folder / job['id']
            folder.mkdir(exist_ok=True)
        return folder / (uid() + extension)

    def conform_video(self, owner, path, info, expected_ms, check=lambda:None, *, max_extra_ms=44, snap_to_frame=False):
        """Some API encoders include the end point as an extra 24-fps frame."""
        frames = expected_ms * 24 / 1000
        if info['fps'] != '24/1' or not expected_ms or not snap_to_frame and abs(frames - round(frames)) > .0001:
            return path,info,None
        frame_count = max(1, round(frames))
        if snap_to_frame:
            expected_ms = round(frame_count * 1000 / 24)
        if not 39 <= info['durationMs']-expected_ms <= max_extra_ms:
            return path,info,None
        out=self.temporary('.mp4')
        try:
            # A rounded-up millisecond limit can include the frame at the exclusive end.
            ffmpeg(['-i',path,'-map','0:v:0','-map','0:a?','-t',expected_ms/1000,'-r','24','-frames:v',frame_count,
                    '-c:v','libx264','-crf','16','-preset','fast','-pix_fmt','yuv420p','-c:a','aac','-movflags','+faststart',out], check=check)
            corrected=inspect(out)
            if abs(corrected['durationMs']-expected_ms)>2:
                raise ValueError('Не удалось согласовать конец клипа со шкалой.')
            return out,corrected,info['durationMs']
        except BaseException:
            out.unlink(missing_ok=True)
            raise

    def remove_video_audio(self, path, check):
        out = self.temporary('.mp4')
        try:
            ffmpeg(['-i', path, '-map', '0:V:0', '-c:v', 'copy', '-an', '-movflags', '+faststart', out], check=check)
            info = inspect(out)
            out.replace(path)
            return info
        finally:
            out.unlink(missing_ok=True)

    def anchor_ending(self, owner, movie, info, closing, check):
        """Reference-only generation guides appearance. Land on the selected final pose."""
        frames = max(1, round(info['durationMs'] * 24 / 1000))
        fade = min(6, frames - 1)
        out = self.temporary('.mp4')
        filters = ['[0:v]fps=24,setsar=1[shot]',
                   '[1:v]' + film_filter(info['width'], info['height']) + ',format=yuva420p' +
                   (f',fade=t=in:s={frames - 1 - fade}:n={fade}:alpha=1' if fade else '') + '[still]',
                   '[shot][still]overlay=shortest=1[v]']
        try:
            ffmpeg(['-i', movie, '-loop', '1', '-framerate', '24', '-i', self.path(owner, closing),
                    '-filter_complex_threads', '1', '-filter_complex', ';'.join(filters), '-map', '[v]',
                    '-map', '0:a?', '-t', info['durationMs'] / 1000, '-c:v', 'libx264', '-crf', '16',
                    '-pix_fmt', 'yuv420p', '-c:a', 'copy', '-movflags', '+faststart', out], check=check)
            return out, inspect(out)
        except BaseException:
            out.unlink(missing_ok=True)
            raise

    def depth_picture(self, owner, ref, *, details=False):
        return self.frame_depth.picture(self.path(owner, ref), details=details)

    def frame_objects(self, owner, ref, *, overview=True):
        return self.frame_depth.objects(self.path(owner, ref), overview=overview)

    def picture(self, owner, ref, aspect_ratio=None):
        from io import BytesIO
        path = self.path(owner, ref)
        source = path
        if 'clipEnd' in ref:
            end = ref['clipEnd']
            for start in dict.fromkeys((max(ref['clipStart'], end - 1), ref['clipStart'])):
                frame = ffmpeg(['-ss', start, '-t', end - start, '-i', path, '-map', '0:v:0', '-an',
                                '-vf', "scale='min(iw,1536)':-2,reverse", '-frames:v', 1,
                                '-c:v', 'mjpeg', '-f', 'image2pipe', 'pipe:1'])
                if frame:
                    source = BytesIO(frame)
                    break
            else:
                raise ValueError('Не удалось прочитать последний кадр связанного клипа.')
        with Image.open(source) as image:
            image = image.convert('RGB')
            image.thumbnail((1536, 1536))
            if aspect_ratio:
                from PIL import ImageOps
                size = (864, 1536) if aspect_ratio == '9:16' else (1536, 864)
                image = ImageOps.pad(image, size, color='black')
            output = BytesIO()
            image.save(output, 'JPEG', quality=95)
            return output.getvalue()

    def poster(self, owner, path, ms=0, check=lambda: None):
        target = self.temporary('.jpg')
        ffmpeg(['-ss', ms / 1000, '-i', path, '-frames:v', '1', '-vf', 'scale=832:-2:out_range=full,format=yuvj420p', target], check=check)
        return self.save(owner, target, 'Кадр.jpg', 'image/jpeg')

    def clip(self, owner, source, resolution='540p', minimum=0, check=lambda: None, *, short_side=False,
             aspect_ratio=None, silent=False, limit_to_source=False):
        path = self.path(owner, source['video'])
        info = inspect(path)
        start = source['startMs']
        duration = source['endMs'] - start
        if start < 0 or duration <= 0 or source['endMs'] > info['durationMs'] + 150:
            raise ValueError('Отрывок выходит за границы исходника.')
        height = int(resolution.rstrip('p'))
        scale = (f"scale='if(lt(iw,ih),{height},-2)':'if(lt(iw,ih),-2,{height})'"
                 if short_side else f'scale=-2:{height}')
        if aspect_ratio:
            scale = film_filter(*film_size(resolution, aspect_ratio))
        target = self.temporary('.mp4')
        duration_s = max(minimum, duration / 1000)
        pad = max(0, duration_s - duration / 1000)
        bounded = f'trim=duration={duration / 1000},setpts=PTS-STARTPTS,' if pad and limit_to_source else ''
        ffmpeg(['-ss', start / 1000, '-i', path, '-t', duration_s,
                '-vf', f'{bounded}{scale},setsar=1,tpad=stop_mode=clone:stop_duration={pad}',
                '-map', '0:v:0', *(['-an'] if silent else ['-map', '0:a?', '-af', f'apad=pad_dur={pad}']), '-r', '24', '-c:v', 'libx264',
                '-pix_fmt', 'yuv420p', '-crf', '20', '-preset', 'fast', '-c:a', 'aac', '-movflags', '+faststart', target], check=check)
        return target

    def source_audio(self, owner, source, check=lambda: None, *, compressed=False, mp3=False, pad_to_ms=0):
        path = self.path(owner, source.get('audio') or source['video'])
        info = inspect(path)
        start, end = source['startMs'], source['endMs']
        if not info['hasAudio']:
            raise ValueError('В исходном отрывке нет звуковой дорожки.')
        if start < 0 or end <= start or end > info['durationMs'] + 2:
            raise ValueError('Отрывок звука выходит за границы исходника.')
        out = self.temporary('.mp3' if mp3 else '.m4a' if compressed else '.wav')
        encoding = (['-c:a', 'libmp3lame', '-b:a', '128k'] if mp3 else
                    ['-c:a', 'aac', '-b:a', '96k'] if compressed else ['-c:a', 'pcm_s16le'])
        duration_ms = end - start
        filters = 'apad'
        if pad_to_ms > duration_ms:
            filters = f'aformat=sample_rates=48000:channel_layouts=stereo,atrim=duration={duration_ms / 1000},apad'
        try:
            ffmpeg(['-ss', start / 1000, '-i', path, '-t', max(duration_ms, pad_to_ms) / 1000, '-map', '0:a:0',
                    '-vn', '-af', filters, '-ar', '48000', '-ac', '2', *encoding, out], check=check)
            return out
        except BaseException:
            out.unlink(missing_ok=True)
            raise

    def vidu_reference_audio(self, owner, source, bounds, check=lambda: None):
        minimum, maximum = (round(seconds * 1000) for seconds in bounds)
        clip = self.source_audio(owner, source, check=check, mp3=True)
        try:
            # Some readers count the Xing header frame as well as the encoded audio packets.
            duration = mp3_packet_duration_ms(clip, check)
            if minimum <= duration and duration + VIDU_MP3_FRAME_MS <= maximum:
                return clip
            clip.unlink()
            trimmed_end = source['startMs'] + maximum - VIDU_MP3_TAIL_MARGIN_MS
            if duration < minimum or trimmed_end >= source['endMs']:
                raise ValueError('Длительность MP3 после кодирования вышла за пределы Vidu.')

            tail = self.source_audio(owner, dict(source, startMs=trimmed_end), check=check)
            try:
                with wave.open(str(tail), 'rb') as pcm:
                    silent = not any(pcm.readframes(pcm.getnframes()))
            finally:
                tail.unlink(missing_ok=True)
            if not silent:
                raise ValueError(f'В конце записи есть звук. MP3 с этой записью превышает лимит Vidu {maximum / 1000:g} с. '
                                 'Выберите модель с более длинным аудиореференсом или укоротите запись.')

            clip = self.source_audio(owner, dict(source, endMs=trimmed_end), check=check, mp3=True)
            duration = mp3_packet_duration_ms(clip, check)
            if duration < minimum or duration + VIDU_MP3_FRAME_MS > maximum:
                raise ValueError('Длительность подготовленного MP3 вышла за пределы Vidu.')
            return clip
        except BaseException:
            clip.unlink(missing_ok=True)
            raise

    def download(self, owner, url, kind, check=lambda: None):
        parsed = httpx.URL(url)
        if parsed.scheme != 'https' or not parsed.host or parsed.username or parsed.password:
            raise ValueError('Провайдер вернул некорректный адрес результата.')
        import ipaddress
        import socket
        for _, _, _, _, address in socket.getaddrinfo(parsed.host, 443):
            if not ipaddress.ip_address(address[0]).is_global:
                raise ValueError('Недопустимый адрес результата провайдера.')
        path = self.temporary({'image': '.png', 'video': '.mp4', 'audio': '.mp3'}[kind])
        try:
            for attempt in range(3):
                check()
                try:
                    with httpx.stream('GET', url, timeout=120, follow_redirects=False) as response:
                        response.raise_for_status()
                        with path.open('wb') as output:
                            count = 0
                            for data in response.iter_bytes(1024 * 1024):
                                check()
                                count += len(data)
                                if count > 4 * 1024 ** 3:
                                    raise ValueError('Результат превышает 4 ГБ.')
                                output.write(data)
                    return path
                except httpx.TransportError:
                    if attempt == 2:
                        raise
                    path.unlink(missing_ok=True)
                    time.sleep(attempt + 1)
        except BaseException:
            path.unlink(missing_ok=True)
            raise

    def music_source(self, owner, section, check):
        from .studio import fingerprint, ref
        bed = section['bed']
        original = self.path(owner, ref(bed['url']))
        directory = self.config.data / 'tasks' / 'mix-preview' / fingerprint([owner, section['project']]) / 'music-source'
        decoded = directory / (fingerprint(bed['url']) + '.wav')
        if not decoded.exists():
            with self.music_lock:
                if not decoded.exists():
                    directory.mkdir(parents=True, exist_ok=True)
                    scratch = directory / (uid() + '.wav')
                    try:
                        # Seek in PCM so the same sample continues on both sides of a picture cut.
                        ffmpeg(['-i', original, '-map', '0:a:0', '-ar', 48000, '-ac', 2, '-c:a', 'pcm_s16le', scratch], check=check)
                        scratch.replace(decoded)
                    finally:
                        scratch.unlink(missing_ok=True)
        return decoded

    def mix_audio(self, owner, scene, take, muted, duration, first_input=0, solo=None, lane='', *, music=None, check=lambda: None):
        """Use identical clip bounds, offsets and tempo in the monitor and MP4."""
        from .studio import audio_lane_muted, ref
        args, filters, audio = [], [], []
        tracks = {}
        origin = scene['mix']['origin']
        source = scene.get('source')
        # Use the audio from the parent of a local picture edit to avoid extra AAC generations.
        seen = set()
        while take and take.get('edit') and take['id'] not in seen:
            seen.add(take['id'])
            parent = next((t for t in scene['takes'] if t['id'] == take.get('parentTakeId')), None)
            if not parent or abs(parent['duration'] - take['duration']) > .025:
                break
            take = parent
        synced_voice = (take or {}).get('syncedVoice')
        layers = []
        for role, layer in scene['mix'].items():
            clip = None
            if role == 'origin' and not layer['url']:
                clip = source
            elif role == 'voice' and synced_voice and layer['url'] == synced_voice and not take.get('audioDriven'):
                clip = take
            layers.append((role, layer, clip))
        if scene.get('_room'):
            room = scene['_room']
            layers = [(role, layer, clip) for role, layer, clip in layers if role != 'ambience' or layer['url'] != room['url']]
            layers.append(('room', room, None))
        for number, sound in enumerate(scene.get('folderSounds', [])):
            if sound.get('url') and sound.get('at', 0) < duration:
                layers.append((f'folder-sound-{number}', {**sound, 'muted': False, 'folder': True}, None))
        native_take = native_sound_take(scene, take)
        # Some imported edits select the original clip itself as their take.
        same = (native_take and source and all(native_take[k] == source[k] for k in ('url', 'start', 'duration')))
        if native_take and native_take.get('hasAudio') is not False and not (
                same and not origin['url'] and not origin['muted'] and origin['gain'] and not muted.get('source')):
            layers.append(('take', dict(url='', muted=False, gain=1), native_take))
        for role, layer, clip in layers:
            group = {'voice': 'voice', 'take': 'model'}.get(role, 'effects')
            folder_role = layer.get('role') if layer.get('folder') else None
            solo_role = 'music' if folder_role == 'music' else 'ambience' if folder_role else role
            if (solo and solo != solo_role) or (lane and lane != group):
                continue
            if role == 'music' and music and not solo:
                continue
            fallback = {'muted': scene.get('muteTake', False)} if group == 'model' else {}
            fader = scene.get('audioLanes', {}).get(group, fallback)
            if not solo and (layer['muted'] or not layer['gain'] or (role == 'origin' and muted.get('source')) or
                             fader.get('muted') or not fader.get('gain', 1) or
                             (not lane and audio_lane_muted(muted, group))):
                continue
            material = clip['url'] if clip else layer['url']
            if not material:
                continue
            media_ref = ref(material)
            path = self.path(owner, media_ref)
            record = self.record(owner, media_ref['assetId']) if 'assetId' in media_ref else {}
            meta = record.get('metadata', {})
            if 'hasAudio' not in meta:
                meta = inspect(path)
            if not meta['hasAudio']:
                continue
            offset = clip['start'] if clip else layer.get('offset', 0)
            if folder_role == 'effect' and offset >= meta.get('durationMs', 0) / 1000 > 0:
                continue
            # Legacy timeline music slices were saved with this title before they had a metadata flag.
            music_slice = (role == 'music' and offset == 0 and meta.get('durationMs') and
                           (meta.get('timelineMusic') or record.get('name') == MUSIC_SLICE_TITLE + '.wav'))
            if not music_slice and (role in ('music', 'ambience', 'room') or folder_role in ('music', 'ambience')):
                offset %= max(.001, meta['durationMs'] / 1000)
                args += ['-stream_loop', '-1']
            args += ['-ss', offset]
            chain = ['aresample=48000', 'aformat=channel_layouts=stereo']
            if clip:
                args += ['-t', clip['duration']]
                chain.extend(tempo_filters(clip['duration'] / duration))
            elif music_slice and abs(meta['durationMs'] / 1000 - duration) > .001:
                chain.extend(tempo_filters(meta['durationMs'] / 1000 / duration))
            args += ['-i', path]
            index = first_input + len(audio)
            if layer.get('folder') and (at := layer.get('at', 0)):
                chain.append(f'adelay={round(at * 1000)}:all=1')
            if role == 'voice':
                chain += voice_filters(scene)
            shift = (scene.get('voiceShift', 0) if role == 'voice' else scene.get('effectsShift', 0)
                     if role == 'ambience' or folder_role == 'effect' else 0)
            if shift > 0:
                chain.append(f'adelay={round(shift * 48000)}S:all=1')
            elif shift < 0:
                chain += [f'atrim=start={-shift}', 'asetpts=PTS-STARTPTS']
            chain += ['apad', f'atrim=duration={duration}', 'asetpts=PTS-STARTPTS',
                      volume_filter({} if solo else fader, duration, gain=1 if solo else layer['gain'])]
            filters.append(f'[{index}:a:0]' + ','.join(chain) + f'[a{index}]')
            tracks[role] = len(audio)
            audio.append(f'[a{index}]')
        if music and not solo and (not lane or lane == 'music'):
            bed = music['bed']
            fader = scene.get('audioLanes', {}).get('music', {})
            play_to = min(bed['duration'], music['total'])
            audible = (lane or not audio_lane_muted(muted, 'music')) and not fader.get('muted') and (
                fader.get('gain', 1) or music['entry'] and fader.get('fadeIn') or music['exit'] and fader.get('fadeOut'))
            if audible and bed['gain'] and music['start'] < play_to:
                path = self.music_source(owner, music, check)
                args.extend(['-ss', f"{music['start']:.9f}", '-i', path])
                index = first_input + len(audio)
                master = volume_filter(bed, play_to, at=music['start'])
                region = volume_filter(fader, duration, start_gain=music['entry'], end_gain=music['exit'])
                filters.append(f'[{index}:a:0]aformat=channel_layouts=stereo,apad,atrim=duration={duration},'
                               f'asetpts=PTS-STARTPTS,{master},{region}[a{index}]')
                if scene.get('_duck'):
                    tracks['filmMusic'] = len(audio)
                audio.append(f'[a{index}]')
        if audio:
            beds = [index for role, index in tracks.items() if role in ('music', 'ambience', 'room', 'filmMusic') or role.startswith('folder-sound-')]
            if 'voice' in tracks and beds and (scene.get('_duck') or (scene.get('voiceover') or {}).get('track') == scene['mix']['voice']['url']):
                speech = tracks['voice']
                keys = [f'[keyvoice{i}]' for i in beds]
                filters.append(audio[speech] + f'asplit={1 + len(beds)}[narration]' + ''.join(keys))
                audio[speech] = '[narration]'
                for i, sidechain in zip(beds, keys):
                    output = f'[bed{i}]'
                    filters.append(audio[i] + sidechain + 'sidechaincompress=threshold=0.035:ratio=6:attack=15:release=250' + output)
                    audio[i] = output
            filters.append(''.join(audio) + f'amix=inputs={len(audio)}:duration=longest:normalize=0,'
                           f'alimiter=limit=0.95:level=0:latency=1,atrim=duration={duration},aformat=channel_layouts=stereo[mix]')
        else:
            filters.append(f'anullsrc=r=48000:cl=stereo,atrim=duration={duration}[mix]')
        return args, filters

    def soundtrack_preview(self, owner, project, basis='result', lane='', *, motion=False):
        from .studio import fingerprint
        muted = project.get('audioMuted', {})
        clips, inputs = audio_cuts(project, 'source' if motion else basis), []
        if motion:
            clips = [(scene, None, frames) for scene, _, frames in clips]
            muted = {**muted, 'model': True}
        music = music_sections(project, clips)
        for scene, take, frames in clips:
            inputs.append((scene['id'], scene.get('source'), scene['mix'], scene.get('folderSounds'), take, native_sound_take(scene, take),
                           scene.get('muteTake'), (scene.get('voiceover') or {}).get('track'), frames, scene.get('audioLanes'),
                           scene.get('_room'), scene.get('acoustics'), scene.get('voiceShift'), scene.get('effectsShift'),
                           (scene.get('script'), scene.get('direction')) if scene.get('acoustics') == 'auto' else None))
        if not clips:
            raise HTTPException(400, 'В проекте пока нет сцен.')
        directory = self.config.data / 'tasks' / 'mix-preview' / fingerprint([owner, project['id']]) / 'soundtrack'
        key = fingerprint(['film-mix-v6', muted, lane, inputs, project.get('musicBed'), project.get('finish')])
        target = directory / (key + '.m4a')
        with self.audio_locks[int(key[:4], 16) % len(self.audio_locks)]:
            if not target.exists():
                directory.mkdir(parents=True, exist_ok=True)
                with TemporaryDirectory(dir=directory) as temporary:
                    folder = Path(temporary)
                    listing = []
                    for index, (scene, take, frames) in enumerate(clips):
                        args, filters = self.mix_audio(owner, scene, take, muted, frames / 24, lane=lane, music=music.get(scene['id']))
                        name = f'{index}.wav'
                        ffmpeg([*args, '-filter_complex', ';'.join(filters), '-map', '[mix]', '-ar', 48000,
                                '-ac', 2, '-c:a', 'pcm_s16le', folder / name])
                        listing.append(f"file '{name}'")
                    source = folder / 'cuts.txt'
                    source.write_text('\n'.join(listing), encoding='utf-8')
                    encoded = folder / 'mix.m4a'
                    ffmpeg(['-f', 'concat', '-safe', '1', '-i', source, *(mastering(project) if not lane else []), '-c:a', 'aac', '-b:a', '192k',
                            '-movflags', '+faststart', encoded])
                    encoded.replace(target)
                for old in directory.glob('*.m4a'):
                    if old != target and time.time() - old.stat().st_mtime > 3600:
                        try:
                            old.unlink(missing_ok=True)
                        except PermissionError:
                            pass
        return target

    def preview_audio(self, owner, project, scene, basis, solo, pending_seconds=None, *, scene_only=False, lane=''):
        from .studio import fingerprint
        take = next((t for t in scene['takes'] if t['id'] == scene['takeId']), None)
        if scene['takes'] and (not solo or basis == 'result' and solo == 'voice'):
            take = next((t for t in scene['takes'] if t['id'] == scene.get('previewTakeId')), take or scene['takes'][-1])
        duration = pending_seconds or ((take['duration'] if take else draft_scene_seconds(scene))
                                       if basis == 'result' else scene['seconds'])
        muted = project.get('audioMuted', {})
        if scene_only:
            muted = dict(muted, source=True)
        clips = audio_cuts(project, basis) if (project.get('musicBed') or project.get('finish')) and not solo else []
        if clips:
            scene = next((s for s, _, _ in clips if s['id'] == scene['id']), scene)
        if pending_seconds:
            clips = [(shot, clip, max(1, round(duration * 24)) if shot['id'] == scene['id'] else frames)
                     for shot, clip, frames in clips]
        music = music_sections(project, clips).get(scene['id'])
        key = fingerprint(['selected-voice-v9', scene.get('source'), take, scene['mix'], scene.get('folderSounds'), scene.get('muteTake'),
                           (scene.get('voiceover') or {}).get('track'), muted, duration, solo, lane,
                           native_sound_take(scene, take), scene.get('audioLanes'), music, scene.get('_room'), scene.get('_duck'),
                           scene.get('voiceShift'), scene.get('effectsShift'), scene.get('acoustics'),
                           (scene.get('script'), scene.get('direction')) if scene.get('acoustics') == 'auto' else None])
        directory = self.config.data / 'tasks' / 'mix-preview' / fingerprint([owner, project['id']]) / fingerprint([scene['id'], basis, solo, scene_only, lane])
        target = directory / (key + '.m4a')
        with self.audio_locks[int(directory.name[:4], 16) % len(self.audio_locks)]:
            if not target.exists():
                directory.mkdir(parents=True, exist_ok=True)
                args, filters = self.mix_audio(owner, scene, take, muted, duration, solo=solo, lane=lane, music=music)
                tmp = directory / (uid() + '.tmp.m4a')
                try:
                    ffmpeg([*args, '-filter_complex', ';'.join(filters), '-map', '[mix]', '-t', duration,
                            '-c:a', 'aac', '-b:a', '160k', '-movflags', '+faststart', tmp])
                    tmp.replace(target)
                finally:
                    tmp.unlink(missing_ok=True)
                for old in directory.glob('*.m4a'):
                    # A seek may still be reading the previous version.
                    if old != target and time.time() - old.stat().st_mtime > 3600:
                        try:
                            old.unlink(missing_ok=True)
                        except PermissionError:
                            pass
        return target

    def render(self, owner, project, check=lambda: None, on_progress=lambda value: None, *, music=None, preview=False):
        if not project['scenes']:
            raise ValueError('В проекте нет сцен.')
        width, height = film_size(project['resolution'], project.get('aspectRatio'))
        clips, stems = [], []
        durations = []
        cuts = audio_cuts(project, preview=False)
        scale = film_filter(width, height, high_quality=not preview)
        video_codec = ['-c:v', 'libx264', '-profile:v', 'high', '-crf', '20' if preview else '16',
                       '-preset', 'fast' if preview else 'medium', '-pix_fmt', 'yuv420p', '-bf', '0']
        intermediate_audio = 'pcm_s16le' if preview else 'pcm_s24le'
        audio_bitrate = '192k' if preview else '320k'
        if music is None:
            music = music_sections(project, cuts)
        try:
            for index, (scene, take, frames) in enumerate(cuts):
                check()
                on_progress(f'Сборка сцены {index + 1} из {len(project["scenes"])}')
                from .studio import ref
                clip = take or (scene.get('source') if project.get('draft') else None)
                duration = frames / 24
                durations.append(duration)
                args, filters = [], []
                source_label = '[0:v]'
                video = [scale, 'fps=24', f'tpad=stop_mode=clone:stop={frames}', *grade_filters(project), 'format=yuv420p']
                if clip:
                    args = ['-ss', float(clip['start']), '-i', self.path(owner, ref(clip['url']))]
                else:
                    if not project.get('draft'):
                        raise ValueError(f'Для сцены «{scene["name"]}» выберите видеоклип или опорный кадр.')
                    stills = draft_stills(scene, frames, project.get('animatic'))
                    if not stills:
                        args = ['-f', 'lavfi', '-i', f'color=black:s={width}x{height}:r=24']
                    for image, _ in stills:
                        args.extend(['-loop', '1', '-framerate', '24', '-i', self.path(owner, ref(image))])
                    if len(stills) > 1:
                        for number, (_, count) in enumerate(stills):
                            filters.append(f'[{number}:v]{video[0]},format=yuv420p,trim=end_frame={count},setpts=PTS-STARTPTS[still{number}]')
                        filters.append(''.join(f'[still{i}]' for i in range(len(stills))) + f'concat=n={len(stills)}:v=1:a=0[boards]')
                        source_label, video = '[boards]', video[1:]
                # Render the exact sample count separately. A different video demux clock must never
                # shorten a voice or drop the tail of an audio bed on a picture-only edit.
                audio_args, audio_filters = self.mix_audio(owner, scene, take, project.get('audioMuted', {}), duration,
                                                           music=music.get(scene['id']), check=check)
                stem = self.temporary('.wav')
                stems.append(stem)
                audio_filters.append(f'[mix]aresample=48000,apad,atrim=end_sample={frames * 2000}[stem]')
                ffmpeg([*audio_args, '-filter_complex_threads', '1', '-filter_complex', ';'.join(audio_filters),
                        '-map', '[stem]', '-ac', '2', '-c:a', intermediate_audio, stem], check=check)
                filters.extend(video_graph(project, index, frames, (width, height), video, args,
                                           clips[-1] if clips else None, durations[-2] if index else 0, source_label))
                target = self.temporary('.nut')
                clips.append(target)
                ffmpeg([*args, '-filter_complex_threads', '1', '-filter_complex', ';'.join(filters), '-map', '[v]',
                        '-frames:v', frames, *video_codec, '-an', target], check=check)
            listing, soundtrack = self.temporary('.txt'), self.temporary('.txt')
            for manifest, files in ((listing, clips), (soundtrack, stems)):
                manifest.write_text('\n'.join(
                    "file '" + str(clip).replace('\\', '/').replace("'", "'\\''") + "'\n" +
                    f'duration {round(duration * 24) / 24:.9f}'
                    for clip, duration in zip(files, durations)), encoding='utf-8')
            output = self.temporary('.mp4')
            caption_path = None
            try:
                caption_args = []
                maps = ['-map', '0:v:0', '-map', '1:a:0']
                output_codec = ['-c:v', 'copy']
                finish = project.get('finish', {})
                if finish.get('burnSubtitles') and (overlay := burn_script(project, durations, width, height)):
                    caption_path = self.temporary('.ass')
                    caption_path.write_text(overlay, encoding='utf-8')
                    output_codec = ['-vf', caption_filter(caption_path), *video_codec]
                    on_progress('Наложение субтитров')
                elif (project.get('animatic') or finish.get('subtitles')) and (captions := dialogue_subtitles(project, durations)):
                    caption_path = self.temporary('.srt')
                    caption_path.write_text(captions, encoding='utf-8')
                    caption_args = ['-i', caption_path]
                    maps += ['-map', '2:s:0', '-c:s', 'mov_text', '-disposition:s:0', 'default']
                ffmpeg(['-f', 'concat', '-safe', '0', '-i', listing, '-f', 'concat', '-safe', '0', '-i', soundtrack,
                        *caption_args, *maps, *mastering(project),
                        *output_codec, '-c:a', 'aac', '-profile:a', 'aac_low', '-b:a', audio_bitrate,
                        '-ar', '48000', '-ac', '2', '-movflags', '+faststart', output], check=check)
                info = inspect(output)
                if abs(info['durationMs'] - sum(durations) * 1000) > 300:
                    raise ValueError('Не совпала длительность собранного фильма.')
            except BaseException:
                output.unlink(missing_ok=True)
                raise
            finally:
                listing.unlink(missing_ok=True)
                soundtrack.unlink(missing_ok=True)
                if caption_path:
                    caption_path.unlink(missing_ok=True)
            return output, info
        finally:
            for clip in clips + stems:
                clip.unlink(missing_ok=True)

    def preview_film(self, owner, project, scene):
        from .studio import fingerprint
        selected = scene.get('previewTakeId') or scene.get('takeId')
        take = next((t for t in scene['takes'] if t['id'] == selected), None)
        if not take and scene['takes']:
            take = scene['takes'][-1]
        shot = dict(scene, takeId=take['id'] if take else '')
        source = dict(project, scenes=[shot], draft=True)
        for key in ('introTransition', 'outroTransition'):
            source.pop(key, None)
        # A version review can select a different take length from the saved montage.
        preview = dict(project, scenes=[shot if item['id'] == shot['id'] else item for item in project['scenes']])
        cuts = audio_cuts(preview)
        music = music_sections(preview, cuts)
        shot = next(s for s, _, _ in cuts if s['id'] == shot['id'])
        source['scenes'] = [shot]
        if project.get('finish'):
            source['finish'] = {**project['finish'], 'ambience': ''}
        version = fingerprint(['selected-voice-v10', shot, project.get('finish'), project.get('audioMuted'), project.get('aspectRatio'),
                               project['resolution'], music.get(scene['id'])])
        directory = self.config.data / 'tasks' / 'mix-preview' / fingerprint([owner, project['id']]) / fingerprint([scene['id'], 'movie'])
        target = directory / (version + '.mp4')
        with self.audio_locks[int(version[:4], 16) % len(self.audio_locks)]:
            if not target.exists():
                directory.mkdir(parents=True, exist_ok=True)
                path, _ = self.render(owner, source, music=music, preview=True)
                path.replace(target)
                for old in directory.glob('*.mp4'):
                    if old != target and time.time() - old.stat().st_mtime > 3600:
                        try:
                            old.unlink(missing_ok=True)
                            old.with_suffix('.review.json').unlink(missing_ok=True)
                        except PermissionError:
                            pass
        return target
