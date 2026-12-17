"""Local speech analysis and scene-relative dialogue used by the editor and video requests."""
import hashlib
import json
import math
import re
import tempfile
from pathlib import Path

from .media import ffmpeg, process
from .voice_catalog import VOICES


SCRIPT_FIELD = re.compile(
    r'(?<!\w)(?:(?P<music>non_diegetic_music|music|score|музыка(?: за кадром)?)|'
    r'(?P<sound>overall_soundscape|sound(?: design)?|audio|sfx|ambience|звук(?:овая (?:ремарка|партитура))?|аудио|шумы)|'
    r'(?P<visual>motion|camera|visuals?|action|dialogue|камера|движение|действие|реплики))\s*[:：][ \t]*', re.I)


def script_fields(script):
    """Yield labelled directions and unlabelled narrative in the author's order."""
    pending = None
    for line in script.splitlines():
        markers = list(SCRIPT_FIELD.finditer(line))
        prefix = (line[:markers[0].start()] if markers else line).strip()
        if prefix:
            yield pending, '', prefix
        pending = None
        for index, marker in enumerate(markers):
            end = markers[index + 1].start() if index + 1 < len(markers) else len(line)
            body = line[marker.end():end].strip()
            yield marker.lastgroup, marker.group(), body
            if not body and index == len(markers) - 1:
                pending = marker.lastgroup


def speech_configured(runtime):
    return bool(runtime.get('speechPython') or runtime.get('analysisPython')) and bool(runtime.get('speechModel'))


def speech_cache_name(owner, digest, runtime, language):
    identity = [owner, digest, runtime.get('speechModel'), runtime.get('japaneseSpeechModel'), language, 'speech-alignment-v7']
    return hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest() + '.json'


def transcript(media, owner, media_ref, info, digest, context, language='auto'):
    if not info['hasAudio']:
        return dict(status='no_audio', phrases=[])
    config, runtime = media.config, media.runtime_for(owner)
    if not speech_configured(runtime):
        return dict(status='unavailable', phrases=[])
    model = runtime['speechModel']
    japanese = runtime.get('japaneseSpeechModel')
    from .studio import fingerprint
    cache = config.data / 'tasks' / 'speech-cache' / fingerprint([owner, digest])
    cache.mkdir(parents=True, exist_ok=True)
    target = cache / speech_cache_name(owner, digest, runtime, language)
    legacy = cache.parent / target.name
    if not target.exists() and legacy.is_file():
        legacy.replace(target)
    if target.is_file():
        return json.loads(target.read_text(encoding='utf-8'))
    context.patch(dict(phase='transcribing', progress='Whisper · распознаём речь на языке оригинала'))
    with tempfile.TemporaryDirectory(dir=cache) as temp:
        pcm, result = Path(temp) / 'mono.f32', Path(temp) / 'transcript.json'
        ffmpeg(['-i', media.path(owner, media_ref), '-map', '0:a:0', '-vn', '-af',
                'aresample=16000:async=1:first_pts=0', '-ac', '1', '-ar', '16000', '-f', 'f32le', pcm],
               check=context.check, timeout=86400)
        process([runtime.get('speechPython') or runtime['analysisPython'], str(config.root / 'server/speech_task.py'),
                 '--pcm', str(pcm), '--model', model, '--output', str(result),
                 '--device', runtime.get('speechDevice','cpu'), '--compute', runtime.get('speechCompute','int8'), '--language',language,
                 *(['--japanese', japanese] if japanese else [])],
                check=context.check, timeout=86400)
        doc = json.loads(result.read_text(encoding='utf-8'))
        context.check()
        result.replace(target)
        return doc


def scene_dialogue(doc, start, length):
    end = start + length
    cues = []
    for phrase in doc['phrases']:
        if phrase['end'] <= start or phrase['start'] >= end:
            continue
        # A word crossing a cut belongs to exactly one shot. Retain original spacing for CJK.
        selected = [w for w in phrase['words'] if start <= (w['start'] + w['end']) / 2 < end]
        if phrase['words'] and not selected:
            continue
        kind = phrase['kind']
        if selected and not phrase.get('checked') and kind == 'speech' and (min(w['confidence'] for w in selected) < .20 or
                                              sum(w['confidence'] for w in selected) / len(selected) < .68):
            kind = 'uncertain'
        def relative(at):
            return min(length, round(max(0, at - start), 4))
        cue = dict(start=relative(selected[0]['start'] if selected else phrase['start']),
                   end=relative(selected[-1]['end'] if selected else phrase['end']), kind=kind, speaker='unknown',
                   text=''.join(w['text'] for w in selected).strip() if kind != 'vocal' else '')
        if selected and kind != 'vocal':
            cue['words'] = [dict(start=relative(w['start']), end=relative(w['end']), text=w['text']) for w in selected]
        if phrase.get('alternative') and start <= (phrase['start']+phrase['end'])/2 < end:
            cue['alternative'] = phrase['alternative']
        if phrase.get('language'):
            cue['language'] = phrase['language']
        if cue['end'] > cue['start']:
            cues.append(cue)
    languages = {c['language'] for c in cues if c.get('language')}
    return dict(status=('ready' if cues else 'no_speech') if doc['status'] == 'ready' else doc['status'],
                language=next(iter(languages)) if len(languages)==1 else doc.get('language',''), cues=cues,
                languageMode=doc.get('languageMode','auto'), **({'engine':doc['engine']} if doc.get('engine') else {}))


def speech_summary(doc, scenes):
    return dict(status=doc['status'], language=doc.get('language',''),
                cues=sum(len(s['dialogue']['cues']) for s in scenes), message=doc.get('message',''))


def validation_error(dialogue, length):
    def time(v):
        return type(v) in (float,int) and math.isfinite(v) and 0 <= v <= length + .00011
    if (not isinstance(dialogue, dict) or dialogue.get('status') not in ('ready','no_speech','no_audio','unavailable','error')
            or not isinstance(dialogue.get('language'),str) or not isinstance(dialogue.get('cues'),list)
            or not isinstance(dialogue.get('edited',False),bool)):
        return True
    for cue in dialogue['cues']:
        if (not isinstance(cue,dict) or not time(cue.get('start')) or not time(cue.get('end')) or cue['end'] <= cue['start']
                or cue.get('kind') not in ('speech','uncertain','vocal') or cue.get('speaker') not in ('on','off','unknown')
                or not isinstance(cue.get('language',''),str) or not isinstance(cue.get('alternative',''),str)
                or not isinstance(cue.get('character',''), str)
                or cue.get('voiceGender') not in (None, 'female', 'male')
                or not isinstance(cue.get('text'),str) or (cue['kind'] == 'speech' and not cue['text'].strip())):
            return True
        words = cue.get('words', [])
        if not isinstance(words,list) or any(not isinstance(w,dict) or not isinstance(w.get('text'),str) or not time(w.get('start'))
                or not time(w.get('end')) or not cue['start'] <= w['start'] <= w['end'] <= cue['end'] for w in words):
            return True
    return False


def performance_prompt(scene, seconds, visuals=(), *, h3=False):
    dialogue = scene.get('dialogue') or {}
    cues = sorted(dialogue.get('cues', []), key=lambda cue: cue['start'])
    if not cues:
        return ''
    ratio = seconds / scene['seconds']
    language = dialogue.get('language')
    lines = [] if h3 else [f"Original dialogue ({language if language and language != 'und' else 'original language'}), times from clip start. "
             "Keep each on-camera speaker's face and mouth clearly visible from the first word through the last. "
             "Stage the lip movements and pauses to these exact lines, including when filming without sound. "
             "Keep listeners' mouths still. Do not invent words or subtitles."]
    speakers = {'on':'visible speaker', 'off':'off-screen voice; no lip movement', 'unknown':'voice; lip-sync only if visibly speaking'}
    speaker_ids = {}
    for cue in cues:
        delivery = ('say ' + json.dumps(cue['text'],ensure_ascii=False) if cue['kind'] == 'speech' else
                    'nonverbal vocalization' if cue['kind'] == 'vocal' else 'indistinct voice; preserve the timing without guessing words')
        spoken = cue.get('language') or dialogue.get('language')
        tag = f' [{spoken}]' if spoken and spoken not in ('mul','und') else ''
        identity = cue.get('character', '')
        name = next((v['name'] for v in visuals if v['id'] == identity or
                     identity and (v.get('sharedFrom') or {}).get('visualId') == identity), identity)
        character = (' ' + name) if name else ''
        if h3:
            number = speaker_ids.setdefault(name or cue['speaker'], len(speaker_ids) + 1)
            character += f' (S{number})'
            tag = ''
            if cue['kind'] == 'speech':
                label = VOICES[spoken][0] if spoken in VOICES else spoken
                language_tag = f'[{label}] ' if label and label not in ('auto', 'und', 'mul') else ''
                voiceover = cue['speaker'] == 'off'
                verb = 'says in an off-screen voiceover' if voiceover else 'says'
                delivery = f"{verb} <d>{language_tag}{cue['text']}</d>"
                if voiceover:
                    delivery += " On-screen listeners keep their lips closed."
            lines.append(f"{cue['start'] * ratio:.3f}–{cue['end'] * ratio:.3f}s, {speakers[cue['speaker']]}{character}: {delivery}")
            continue
        lines.append(f"{cue['start'] * ratio:.3f}–{cue['end'] * ratio:.3f}s,{tag} {speakers[cue['speaker']]}{character}: {delivery}.")
        if not h3 and cue['kind'] == 'speech' and len(cue.get('words',[])) > 1 and cue['speaker'] != 'off':
            lines.append('Articulation onsets: ' + ', '.join(
                f"{w['start'] * ratio:.3f}s {w['text'].strip()}" for w in cue['words']) + '.')
    return '\n'.join(lines)


def visual_prompt(scene, seconds, budget):
    script = scene['script'].strip()
    if any(c['kind']=='speech' for c in (scene.get('dialogue') or {}).get('cues',[])):
        # An old shot report may contain a visual lip-reading guess. Preserve the author's
        # original report in storage while keeping that guess out of the spoken instructions.
        script = re.sub(r'''(?i)\b(?:(?:lips?|mouth)\b[^.!?\n"“«:]{0,65}?\b(?:say|says|mouths)|(?:he|she|the speaker|the character)\s+(?:says?|shouts?|whispers?|mouths?))\s*[:,]?\s*["“«][^"”»\n]{1,500}["”»]''',
                        'Mouth movement follows the timed dialogue', script)
    # Existing detailed reports use source-absolute time. Bring the action timeline ahead of technical notes.
    sections = re.split(r'(?m)(?=^\s*\d+\.\s+[A-Za-z][^:\n]{1,55}:)', script)
    if len(sections) <= 2:
        return script[:budget]
    def priority(section):
        title = section.partition(':')[0].strip().lower()
        if 'timeline' in title: return 1
        if 'overview' in title: return 0
        if 'action' in title or 'movement' in title: return 2
        return 3
    selected = []
    for section in sorted(filter(str.strip, sections), key=priority):
        section = section.strip()
        if (scene.get('dialogue') or {}).get('cues') and re.match(r'\d+\.\s*Audio/dialogue:', section, re.I) and 'No reliable dialogue transcription was supplied' in section:
            continue
        if scene.get('source'):
            origin = scene['source']['start']
            duration = scene['source']['duration']
            def relative(match):
                value = float(match[1]) - origin
                return f'{min(1, max(0, value / duration)) * seconds:.3f}s' if -.001 <= value <= duration + .001 else match[0]
            section = re.sub(r'(?i)\b(\d+(?:\.\d+)?)\s*(?:seconds\b|sec\b|s\b)', relative, section)
        selected.append(section)
    return '\n'.join(selected)[:budget]
