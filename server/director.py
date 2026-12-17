"""Local, non-destructive editing. Only studio owners can create and review derived cuts."""
import time
import json
from threading import Lock
from typing import Literal

from fastapi import Depends, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field

from .media import audio_cuts, dialogue_subtitles, ffmpeg, film_filter, inspect, retime_video
from .store import event, find_scene, uid
from .studio import fingerprint, key, ref


class Edit(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    takeId: str
    revision: int
    kind: Literal['insert', 'retime']
    start: float = Field(ge=0)
    end: float = Field(gt=0)
    target: float = Field(0, ge=0)
    sourceProject: str = ''
    sourceScene: str = ''
    sourceTake: str = ''
    sourceStart: float = Field(0, ge=0)


def choose(scene, take_id):
    take = next((t for t in scene['takes'] if t['id'] == take_id), None)
    if not take:
        raise HTTPException(404, 'Дубль не найден. Обновите монтаж.')
    return take


def make_edit(media, account, project, scene, body):
    parent = choose(scene, body.takeId)
    source = media.path(account, ref(parent['url']))
    info = inspect(source)
    frames = round(parent['duration'] * 24)
    a, b, target, offset = [round(t * 24) for t in (body.start, body.end, body.target, body.sourceStart)]
    if not 0 <= a < b <= frames or not info['hasVideo']:
        raise HTTPException(422, 'Выберите интервал внутри дубля, хотя бы в один кадр.')
    edit = dict(kind=body.kind, start=a/24, end=b/24)
    start = parent.get('start', 0)
    base = ['-ss', start, '-t', frames/24, '-i', source]
    picture, output = media.temporary('.mp4'), media.temporary('.mp4')
    try:
        if body.kind == 'insert':
            _, other = media.store.scene(account, body.sourceProject, body.sourceScene)
            insert = other.get('source') if body.sourceTake == '@source' else choose(other, body.sourceTake)
            if not insert:
                raise HTTPException(404, 'Исходный клип больше не доступен.')
            path = media.path(account, ref(insert['url']))
            real = inspect(path)
            if (not real['hasVideo'] or offset + b - a > round(insert['duration'] * 24) or
                    offset + b - a > round((real['durationMs'] / 1000 - insert['start']) * 24) + 1):
                raise HTTPException(422, 'Перебивка длиннее доступного фрагмента. Сократите интервал или сдвиньте начало.')
            edit.update(sourceName=other['name'], sourceStart=offset/24)
            width, height = info['width'] // 2 * 2, info['height'] // 2 * 2
            scale = film_filter(width, height, high_quality=True)
            filters = (f'[0:v]{scale},fps=24,tpad=stop_mode=clone:stop=2,trim=end_frame={frames},setpts=N/(24*TB)[base];'
                       f'[1:v]{scale},fps=24,tpad=stop_mode=clone:stop=2,trim=end_frame={b-a},setpts=(N+{a})/(24*TB)[cut];'
                       f"[base][cut]overlay=enable='gte(n,{a})*lt(n,{b})':eof_action=pass:repeatlast=1[v]")
            ffmpeg([*base, '-ss', insert['start'] + offset/24, '-t', (b-a)/24, '-i', path, '-filter_complex', filters,
                    '-map', '[v]', '-frames:v', frames, '-an', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-crf', 15, picture])
        else:
            if not 0 < a < b or not 0 < target < frames:
                raise HTTPException(422, 'Событие и его новая позиция должны быть внутри плана.')
            edit.update(target=target/24)
            # Trim only the picture. The sound and the duration of the shot stay fixed.
            clip = media.temporary('.mkv')
            try:
                ffmpeg([*base, '-an', '-vf', f'fps=24,trim=end_frame={b}', '-c:v', 'ffv1', clip])
                retime_video(clip, [(0, a, target), (a, b, frames-target)], frames, picture, lambda: None, continuous=True)
            finally:
                clip.unlink(missing_ok=True)
        ffmpeg(['-i', picture, *base, '-map', '0:v:0', '-map', '1:a:0?', '-c:v', 'copy', '-c:a', 'aac',
                '-b:a', '320k', '-t', frames/24, '-movflags', '+faststart', output])
        meta = inspect(output)
        if abs(meta['durationMs']/1000 - frames/24) > .09 or not meta['hasVideo']:
            raise HTTPException(422, 'Не удалось сохранить длину плана. Проверьте исходный фрагмент.')
        poster = media.poster(account, output)
        asset = media.save(account, output, scene['name'] + ' · монтаж.mp4', 'video/mp4', meta, project_id=project['id'])
        return dict(id=uid(), url=key(asset), poster=key(poster), duration=frames/24, start=0, hasAudio=meta['hasAudio'],
                    model='local/' + body.kind, edit=edit, parentTakeId=parent['id'], parentVersion=parent.get('version', 1),
                    **{k: parent[k] for k in ('syncedVoice', 'audioDriven', 'reshootResolution', 'reshootRevision') if k in parent})
    finally:
        picture.unlink(missing_ok=True)
        output.unlink(missing_ok=True)


def attach(app, owner, store, media):
    route = '/api/projects/{project_id}/scenes/{scene_id}'
    scan_lock = Lock()

    @app.post(route + '/edit-take')
    def edit_take(project_id: str, scene_id: str, body: Edit, account=Depends(owner)):
        project, scene = store.scene(account, project_id, scene_id)
        if scene['revision'] != body.revision:
            raise HTTPException(409, 'Сцена изменилась. Откройте её заново.')
        parent = choose(scene, body.takeId)
        take = make_edit(media, account, project, scene, body)
        with store.transaction() as db:
            workspace = store.workspace(account, db, include_jobs=False)['workspace']
            _, latest = find_scene(workspace, project_id, scene_id)
            if latest['revision'] != scene['revision'] or choose(latest, body.takeId) != parent:
                raise HTTPException(409, 'Во время сборки сцена изменилась. Проверьте исходный дубль.')
            take['version'] = 1 + max([latest.get('lastTakeVersion', 0), *(
                t.get('version', i+1) for i, t in enumerate(latest['takes']))])
            latest['takes'].append(take)
            event(workspace, 'Перебивка' if body.kind == 'insert' else 'Подгонка движения', latest['name'], project_id)
            store.write_workspace(account, workspace, db)
        return {'take': take}

    @app.get(route + '/review-window')
    def review_window(project_id: str, scene_id: str, takeId: str, account=Depends(owner)):
        project, scene = store.scene(account, project_id, scene_id)
        center = choose(scene, takeId)
        index = project['scenes'].index(scene)
        clips = []
        # Render the real scene mixes first so timeline music offsets and ambience survive the cuts.
        for i in range(max(0, index-1), min(index+2, len(project['scenes']))):
            shot = project['scenes'][i]
            take = center if i == index else next((t for t in shot['takes'] if t['id'] == shot['takeId']), None)
            if not take:
                continue
            frames = max(1, round(take['duration'] * 24))
            count = frames if i == index else min(30, frames)
            path = media.preview_film(account, project, dict(shot, previewTakeId=take['id']))
            clips.append((str(path), frames-count if i < index else 0, count))
        if len(clips) == 1:
            return FileResponse(clips[0][0], media_type='video/mp4')
        token = fingerprint(clips)
        folder = media.config.data / 'tasks' / 'mix-preview' / fingerprint([account, project_id]) / 'cuts'
        target = folder / (token + '.mp4')
        with media.audio_locks[int(token[:4], 16) % len(media.audio_locks)]:
            if not target.exists():
                folder.mkdir(parents=True, exist_ok=True)
                args, graph = [], []
                for i, (path, start, length) in enumerate(clips):
                    args.extend(['-ss', start/24, '-i', path])
                    graph += [f'[{i}:v]fps=24,tpad=stop_mode=clone:stop=2,trim=end_frame={length},setpts=PTS-STARTPTS[v{i}]',
                              f'[{i}:a]apad,atrim=duration={length/24},asetpts=PTS-STARTPTS[a{i}]']
                graph.append(''.join(f'[v{i}][a{i}]' for i in range(len(clips))) + f'concat=n={len(clips)}:v=1:a=1[v][a]')
                tmp = media.temporary('.mp4')
                try:
                    ffmpeg([*args, '-filter_complex', ';'.join(graph), '-map', '[v]', '-map', '[a]', '-c:v', 'libx264',
                            '-preset', 'veryfast', '-crf', 18, '-c:a', 'aac', '-b:a', '192k', '-movflags', '+faststart', tmp])
                    tmp.replace(target)
                finally:
                    tmp.unlink(missing_ok=True)
                for old in folder.glob('*.mp4'):
                    try:
                        if old != target and time.time() - old.stat().st_mtime > 3600:
                            old.unlink(missing_ok=True)
                    except PermissionError:
                        pass
        return FileResponse(target, media_type='video/mp4')

    @app.get(route + '/review')
    def review(project_id: str, scene_id: str, takeId: str, account=Depends(owner)):
        from .review import scan, review_speech
        project, scene = store.scene(account, project_id, scene_id)
        take = choose(scene, takeId)
        focus = dict(scene, previewTakeId=takeId)
        film = media.preview_film(account, project, focus)
        cache = film.with_suffix('.review.json')
        with scan_lock:
            if cache.is_file():
                try:
                    return json.loads(cache.read_text(encoding='utf8'))
                except (ValueError, OSError):
                    pass
            report = scan(film, take['duration'], scene=scene)
            try:
                review_speech(media.config, film, scene, report)
            except Exception:
                report['speechUnavailable'] = True
            try:
                cache.write_text(json.dumps(report, ensure_ascii=False), encoding='utf8')
            except OSError:
                pass
            return report

    @app.get('/api/projects/{project_id}/subtitles')
    def subtitles(project_id: str, account=Depends(owner)):
        projects = store.workspace(account, include_jobs=False)['workspace']['projects']
        project = next((p for p in projects if p['id'] == project_id), None)
        if project is None:
            raise HTTPException(404, 'Фильм не найден.')
        text = dialogue_subtitles(project, [frames/24 for _, _, frames in audio_cuts(project, preview=False)])
        if not text:
            raise HTTPException(422, 'Добавьте размеченные реплики или титры.')
        return PlainTextResponse(text, headers={'Content-Disposition': 'attachment; filename="subtitles.srt"'})
