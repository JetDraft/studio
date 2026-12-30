"""Server-side equivalents of the editor's trim and split operations."""
from .store import uid
from .studio import selected_key

FRAME = 1 / 24


def current_frame(scene, at):
    frames = scene['frames']
    if scene.get('storyboard') and scene.get('source'):
        frames = [frame for frame in frames if frame.get('origin')]
    previous = next((frame['image'] for frame in reversed(frames) if frame['at'] <= at + .0001), '')
    return (previous or (frames[0]['image'] if frames and scene.get('storyboard') else '')
            or (scene.get('source') or {}).get('poster') or scene['sketch'] or scene['keys']['first']['image'])


def slice_dialogue(dialogue, start, end):
    def relative(at):
        return max(0, min(end - start, at - start))

    cues = []
    for cue in dialogue['cues']:
        if cue['end'] <= start or cue['start'] >= end:
            continue
        if cue.get('words'):
            words = [dict(word, start=relative(word['start']), end=relative(word['end'])) for word in cue['words']
                     if start <= (word['start'] + word['end']) / 2 < end]
            if words:
                cues.append(dict(cue, words=words, start=words[0]['start'], end=words[-1]['end'],
                                 text=''.join(word['text'] for word in words).strip()))
        else:
            partial = cue['start'] < start or cue['end'] > end
            cues.append(dict(cue, start=relative(cue['start']), end=relative(cue['end']),
                             kind='uncertain' if partial and cue['kind'] == 'speech' else cue['kind']))
    return dict(dialogue, cues=cues, status='no_speech' if dialogue['status'] == 'ready' and not cues else dialogue['status'])


def last_take_version(scene):
    return max([len(scene['takes']), scene.get('lastTakeVersion', 0), *(take.get('version', 1) for take in scene['takes'])])


def _slice_scene(scene, start, end):
    first, last = current_frame(scene, start), current_frame(scene, max(start, end - FRAME))
    length = end - start
    part = dict(scene, seconds=length, revision=scene['revision'] + 1, takeId='', takes=[],
                lastTakeVersion=last_take_version(scene))
    part.pop('takeLocked', None)
    if start:
        part.pop('title', None)
    if (at := (scene.get('direction') or {}).get('at')) is not None:
        part['direction'] = dict(scene['direction'])
        if start <= at < end:
            part['direction']['at'] = at - start
        else:
            for field in ('at', 'beat', 'sound'):
                part['direction'].pop(field, None)
    part.pop('voiceover', None)
    part.pop('previewTakeId', None)
    part['mix'] = {track: dict(layer, offset=layer.get('offset', 0) + start) if layer['url'] else layer
                   for track, layer in scene['mix'].items()}
    for field in ('soundBindings', 'folderSounds'):
        if field in scene:
            part[field] = [dict(sound, at=max(0, sound['at'] - start),
                                offset=sound.get('offset', 0) + max(0, start - sound['at']))
                           for sound in scene[field] if sound['at'] < end]
    if scene.get('source'):
        part['source'] = dict(scene['source'], start=scene['source']['start'] + start, duration=length, poster=first)
    if scene.get('dialogue'):
        part['dialogue'] = slice_dialogue(scene['dialogue'], start, end)
    frames = scene['frames']
    opening = [{'at': 0, 'image': first}] if first and not any(
        frame['at'] == start and (not scene.get('storyboard') or frame.get('origin')) for frame in frames) else []
    if opening and scene.get('storyboard'):
        opening[0].update(id=uid(), origin='image')
    part['frames'] = opening + [dict(frame, at=frame['at'] - start) for frame in frames if start <= frame['at'] < end]
    part['keys'] = dict(first=scene['keys']['first'] if start == 0 else dict(image=first, sketch='', chosen=False),
                        last=scene['keys']['last'] if end == scene['seconds'] else dict(image=last, sketch='', chosen=False))
    if 'middleKeys' in scene:
        picked = []
        if selected_key(scene, 'first'):
            picked.append({'at': 0} | scene['keys']['first'])
        picked.extend(frame for frame in scene['middleKeys'] if frame['image'])
        if selected_key(scene, 'last'):
            picked.append({'at': max(0, scene['seconds'] - FRAME)} | scene['keys']['last'])
        kept = sorted((dict(key, at=key['at'] - start, id=key.get('id') or uid(), chosen=True) for key in picked
                       if start <= key['at'] and (key['at'] < end or key['at'] == end == scene['seconds'])), key=lambda key: key['at'])
        empty = dict(image='', sketch='', chosen=False)
        pending = [dict(frame, at=frame['at'] - start) for frame in scene['middleKeys']
                   if not frame['image'] and start <= frame['at'] < end]
        part.update(keys=dict(first=kept[0] if kept else empty, last=kept[-1] if len(kept) > 1 else empty),
                    middleKeys=sorted([*kept[1:-1], *pending], key=lambda frame: frame['at']))
    return part


def trim_scene(scene, start, end):
    """Trim the editing timeline without dropping existing take selections or media."""
    part = _slice_scene(scene, start, end)
    selected = next((take for take in scene['takes'] if take['id'] == scene['takeId']), None)
    output_length = selected['duration'] if selected else scene['seconds']
    voice = scene.get('voiceover')
    first, fraction = start / scene['seconds'], part['seconds'] / scene['seconds']

    def span(clip):
        return dict(start=clip['start'] + clip['duration'] * first, duration=clip['duration'] * fraction)

    if scene.get('source'):
        part['source'].update(span(scene['source']))
    part.update(takes=[dict(take, **span(take)) for take in scene['takes']], takeId=scene['takeId'])
    if 'takeLocked' in scene:
        part['takeLocked'] = scene['takeLocked']
    if 'previewTakeId' in scene:
        part['previewTakeId'] = scene['previewTakeId']
    if voice:
        voice_start, length = voice['seconds'] * first, voice['seconds'] * fraction
        part['voiceover'] = dict(voice, seconds=length, lines=[
            dict(line, start=max(0, line['start'] - voice_start), end=min(length, line['end'] - voice_start))
            for line in voice['lines'] if line['start'] < voice_start + length and line['end'] > voice_start])
    for track, layer in scene['mix'].items():
        if layer['url']:
            track_length = voice['seconds'] if voice and track == 'voice' and voice['track'] == layer['url'] else output_length
            part['mix'][track]['offset'] = layer.get('offset', 0) + track_length * first
    return part


def split_scene(scene, at):
    parts = []
    for start, end in ((0, at), (at, scene['seconds'])):
        part = trim_scene(scene, start, end)
        if start:
            part.update(id=uid(), name=scene['name'] + ' · 2', transitionIn=dict(type='cut', frames=12))
            part.pop('transitionStart', None)
        else:
            part.pop('transitionEnd', None)
        parts.append(part)
    return parts
