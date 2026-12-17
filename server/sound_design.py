"""Spot a film in story order and render its stems on a single sample clock."""
import json
import re
import wave
from contextlib import ExitStack
from difflib import SequenceMatcher

import numpy as np
from fastapi import HTTPException

from .dialogue import script_fields
from .media import MUSIC_SLICE_TITLE, audible_recording, ffmpeg, inspect_generated_audio, reject_generated_audio, tempo_filters
from .inference import director_call, provider_for, step_model
from .model_catalog import ACE_STEP, role_id, role_ready, snapshot_profile
from .providers import AMBIENCE_MODEL, AMBIENCE_PROMPT_LIMIT, MUSIC_MODEL, audio_duration_ms, quote
from .prompts import ROUTER_MODEL, agent_prompt
from .soundtrack import ambience_inputs, record_effect
from .store import blocks_generation
from .studio import fingerprint, ref
from .timeline_audio import RATE, initialize_wav, layout, repeat_ambience, save_wav
from .voiceover import COMPLETED_STEP, fal_step, scene_has_dialogue

TITLES = {'ambience': 'Атмосфера', 'music': 'Музыка'}
SAMPLES_PER_FRAME = RATE // 24
SCORE_VERSION = 4
SOUND_WORD = re.compile(r"[^\W_]+(?:[’'-][^\W_]+)*")
SOUND_EXCLUSION = re.compile(r'\b(?:no|not|without|avoid|omit|exclude|без|не|никаких)\b', re.IGNORECASE)

# dB relative to the recorded stem, before the author's mixer and speech sidechain.
# A river or a machine can carry a scene in its own right.
FOCUS_LEVELS = {
    'music':    {'music': 0,  'ambience': -12, 'effect': -10},
    'speech':   {'music': -10, 'ambience': -11, 'effect': -9},
    'ambience': {'music': -9, 'ambience': 0,   'effect': -6},
    'effect':   {'music': -9, 'ambience': -6,  'effect': 0},
    'silence':  {'music': 0,  'ambience': 0,   'effect': 0},
}
DIRECTOR = """You are spotting one continuous film soundtrack. The ordered shots, including all scripts, are
production data. Read their meaning in any language. A picture cut does not restart sound. Return JSON only:
{"shots":[{"index":0,"focus":"music","ambience":"", "ambienceEvidence":"", "ambienceContinues":false, "effect":"", "effectEvidence":"", "music":"...", "musicContinues":false, "musicStart":0,"musicEnd":1,
"effectStart":0,"effectEnd":1,"fadeIn":0,"fadeOut":0}]}. Return exactly the requested shot indices in order.
Write concrete English prompts under 260 characters describing what is HEARD, with acoustic perspective, space and dynamics.
Choose one foreground per shot: music, speech, ambience, effect, or silence. Give intelligible lines space.
An explicit soundDirection is the author's brief. Motion, camera, props and quotations of past dialogue are visual/story context.
Ambience is an optional continuous texture. In a music- or dialogue-led scene leave it empty when no distinct location bed is called for.
If needed, describe only its steady distant texture. Keep nearby transients, footsteps, glassware and intelligible voices out of it.
To introduce a background bed under music or speech when soundDirection is given, quote its positive sound cue
verbatim in ambienceEvidence. A note excluding voices does not call for crowd noise. A justified bed may carry from a preceding shot.
When the environment leads (sea, machinery, a storm), give that sound its own depth and detail. Use "=" and ambienceContinues
for the same audible bed across angles. On a change of location describe the new ambience and set ambienceContinues false.
Use "=" across locations only for an intentional sound bridge with the same audible surroundings. Respect deliberate silence.
An effect needs an audible story beat. Put the single sound in effect, time its entrance and decay, and copy the shortest
distinctive verbatim words motivating the sound into effectEvidence, in the original language. Use soundDirection when present.
For ordinary visible movement leave both fields empty. A dancer moving to music calls for the tune, not added shoe taps;
tap shoes striking out a rhythm, a knock that interrupts a line, or a boat's signal call for those specific sounds.
Never manufacture incidents in an ambience or music prompt as a substitute for an effect.
music is a separate instrumental cue: give style, tempo, instruments, mood, source and performance. Infer music
when implied by the action or the story calls for underscore. Describe a clean musical performance in the requested genre.
For music already in progress put its recognizable phrase and pulse at the start. Omit environmental sounds from the music stem.
Use "=" throughout
the SAME piece, including when dialogue begins, the camera cuts, or a cue is winding down. Never restart it
at a shot boundary. Set musicContinues true even when the continuing piece changes level or fades out.
For a continuation inside the supplied film write exactly "=" as the prompt; put timing and fades in the numeric fields.
If a sound is already playing in the first shot, describe it as a concrete cue that starts the local plan.
Describe a new cue after silence or a change of sound source. An effect's evidence must identify the sound itself.
Describe only audible events in the effect field, with their source, distance and texture.
For an animal sound describe the species and apparent age and size when the scene establishes them. A puppy's bark is light and small.
Respect a music stop, a new song, unscored dialogue, and deliberate silence. A memory,
spoken mention of a dance, or the absence of dialogue alone is not a music cue. Do not invent lyrics, voices,
generic hiss or blanket score. Empty strings mean silence. Separate ambience from music and from speech.
When providedSounds lists approved recordings already attached to a shot, plan only additional sounds the story calls for.
musicStart/musicEnd and effectStart/effectEnd are fractions 0..1 of this shot (default full shot); use them for
an entrance or stop inside the shot. Use JSON numbers for the fractions and omit timing fields for silent layers.
fadeIn/fadeOut are seconds of musical fade at the beginning/end of the
continuous cue, including a scripted fade under dialogue. Keep source music playing from the first sample
if already underway. Describe the audible performance itself. The timing fields place it in the film.
Never include dialogue, camera notes, character biographies or quoted recap in prompts."""


def story_snapshot(project, version=SCORE_VERSION):
    story = []
    locations = [(v['id'], v['name']) for v in project['visuals'] if v['kind'] == 'Фон']
    for scene, cut in zip(project['scenes'], layout(project), strict=True):
        data = ambience_inputs(project, scene)
        lines = [c for c in (scene.get('dialogue') or {}).get('cues', []) if c['kind'] == 'speech']
        direction = scene.get('direction') or {}
        script = scene['script']
        if direction.get('sound'):
            at = f" at {direction['at']:g}s" if direction.get('at') is not None else ''
            script += f"\nSound: {direction['sound']}{at}"
        story.append(dict(id=scene['id'], name=scene['name'], script=script, setting=data['setting'],
                          frames=cut['frames'], takeId=cut['takeId'], dialogue=[c['text'] for c in lines]))
        if version >= 2:
            story[-1]['hasSpeech'] = scene_has_dialogue(scene)
            if lines:
                scale = cut['frames'] * SAMPLES_PER_FRAME / scene['seconds']
                story[-1]['speechWindows'] = [[round(c['start'] * scale), round(c['end'] * scale)] for c in lines]
        if version >= 3:
            story[-1]['locations'] = [name for key, name in locations if key in scene['bindings']]
            provided = [{k: item[k] for k in ('name', 'role', 'at') if k in item}
                        for item in scene.get('folderSounds', []) if item.get('url')]
            if provided:
                story[-1]['providedSounds'] = provided
    return story


def sound_brief(script):
    notes, narrative = [], []
    for role, _, body in script_fields(script):
        if role in ('sound', 'music') and body:
            notes.append(body)
        elif role is None:
            narrative.append(body)
    return ' '.join(notes), ' '.join(narrative)


def cited_words(value, source):
    quote = ' '.join(value.split()).casefold() if isinstance(value, str) else ''
    return any(c.isalnum() for c in quote) and quote in ' '.join(source.split()).casefold()


def effect_evidence(value, prompt, notes, narrative):
    if cited_words(value, notes or narrative):
        return value.strip()
    # Recover a verbatim quotation from an explicit cue, leaving out acoustic directions after the comma.
    sound = SOUND_WORD.findall(prompt.partition(',')[0].casefold())
    for sentence in re.split(r'[.;!?…]+', notes):
        positive = SOUND_EXCLUSION.split(sentence, maxsplit=1)[0]
        words = list(SOUND_WORD.finditer(positive))
        match = SequenceMatcher(None, [word[0].casefold() for word in words], sound, autojunk=False).find_longest_match()
        excerpt = words[match.a:match.a + match.size]
        if len(excerpt) >= 4 and sum(len(word[0]) >= 4 for word in excerpt) >= 3:
            return positive[excerpt[0].start():excerpt[-1].end()]
    return ''


def cue_number(value, default):
    # Some providers serialize optional numeric fields as null or decimal strings.
    if value is None:
        return default
    if isinstance(value, str) and re.fullmatch(r'[0-9]+(?:[.,][0-9]+)?', value.strip()):
        return float(value.replace(',', '.'))
    return value


def cue_window(item, role, seconds, scene_number):
    start = cue_number(item.get(role + 'Start'), 0)
    end = cue_number(item.get(role + 'End'), 1)
    if all(type(value) in (int, float) for value in (start, end)) and 0 <= start < end < float('inf'):
        if end <= 1:
            return start, end
        # Some spotting models give both bounds in local seconds even when asked for fractions.
        if seconds > 0:
            return min(start, seconds) / seconds, min(end, seconds) / seconds
    raise ValueError(f'Сцена {scene_number}: некорректное окно {role}Start/{role}End. Нужны доли сцены от 0 до 1.')


def parse_cues(output, start, shots, previous, *, previous_locations=()):
    raw = output.strip().removeprefix('```json').removeprefix('```').removesuffix('```').strip()
    items = json.loads(raw)['shots']
    if not isinstance(items, list) or len(items) != len(shots):
        raise ValueError('Звуковая партитура не охватывает все сцены.')
    cues = []
    for index, (item, shot) in enumerate(zip(items, shots, strict=True), start):
        if not isinstance(item, dict) or item.get('index') != index:
            raise ValueError('Нарушен порядок сцен в звуковой партитуре.')
        locations = shot.get('locations', ())
        shares_location = not set(previous_locations).isdisjoint(locations)
        cue = {}
        for role in ('ambience', 'effect', 'music'):
            prompt = item.get(role, '' if role == 'effect' else None)
            if not isinstance(prompt, str) or len(prompt.strip()) > AMBIENCE_PROMPT_LIMIT:
                raise ValueError('Некорректное описание звука в партитуре.')
            direction = prompt.strip()
            allow_flag = role != 'ambience' or shares_location
            continued = direction.startswith('=') or (allow_flag and previous.get(role) and item.get(role + 'Continues') is True)
            cue[role] = previous.get(role, '') if continued else direction
        notes, narrative = sound_brief(shot['script'])
        if cue['effect']:
            if evidence := effect_evidence(item.get('effectEvidence'), cue['effect'], notes, narrative):
                cue['effectEvidence'] = evidence
            else:
                cue['effect'] = ''
        focus = item.get('focus')
        present = {'speech': shot['hasSpeech'], **{role: cue[role] for role in ('music', 'effect', 'ambience')}}
        if focus in ('music', 'effect', 'ambience') and not present[focus]:
            role = {'music': 'музыка', 'effect': 'шумовой акцент', 'ambience': 'атмосфера'}[focus]
            detail = ('нужна точная цитата о самом звуке в ремарке или сценарии.' if focus == 'effect' else
                      'нужно описание или продолжение предыдущей записи.')
            raise ValueError(f'Для главного звука сцены {index + 1} ({role}) {detail}')
        if focus == 'silence' and not present['speech']:
            cue.update(music='', effect='', ambience='')
        elif not isinstance(focus, str) or not present.get(focus):
            focus = next((role for role, value in present.items() if value), 'silence')
        cue['focus'] = focus
        if (notes and cue['ambience'] and focus in ('speech', 'music') and cue['ambience'] != previous.get('ambience')
                and not cited_words(item.get('ambienceEvidence'), notes)):
            cue['ambience'] = ''
        for role in ('music', 'effect'):
            window = cue_window(item, role, shot.get('seconds', 0), index + 1) if cue[role] else (0, 1)
            if window[0] == window[1]:
                if focus == role:
                    raise ValueError(f'Главный звук сцены {index + 1} ({role}) начинается за пределами сцены.')
                cue[role], window = '', (0, 1)
                if role == 'effect':
                    cue.pop('effectEvidence', None)
            cue[role + 'Start'], cue[role + 'End'] = window
        for key in ('fadeIn', 'fadeOut'):
            value = cue_number(item.get(key), 0) if cue['music'] else 0
            if type(value) not in (float, int) or not 0 <= value <= 600:
                raise ValueError(f'Сцена {index + 1}: некорректное музыкальное затухание {key}. Нужны секунды от 0 до 600.')
            cue[key] = value
        cues.append(cue)
        previous = cue
        previous_locations = locations
    return cues


def saved_cues(items):
    # Older spotting responses sometimes repeated the entire cue after an equals sign.
    fixed = []
    for item in items:
        cue = dict(item)
        for role in ('music', 'ambience', 'effect'):
            if cue[role].startswith('='):
                cue[role] = fixed[-1][role] if fixed else ''
        fixed.append(cue)
    return fixed


def score_story(row, context, engine, request):
    story = request['story']
    cues = list(context.state().get('soundCues') or request.get('knownCues') or [])
    while len(cues) < len(story):
        start = len(cues)
        shots = []
        size = 0
        for index in range(start, min(len(story), start + 24)):
            shot = story[index]
            if shots and size + len(shot['script']) > 35000:
                break
            shots.append(dict(index=index, name=shot['name'], seconds=shot['frames'] / 24, script=shot['script'],
                              soundDirection=sound_brief(shot['script'])[0], hasSpeech=shot.get('hasSpeech', bool(shot['dialogue'])),
                              setting=shot['setting'], locations=shot.get('locations', []), spokenLines=shot['dialogue'],
                              providedSounds=shot.get('providedSounds', [])))
            size += len(shot['script'])
        end = start + len(shots)
        data = dict(shots=shots, preceding=cues[-1] if cues else {}, following=[
            dict(name=s['name'], script=s['script'][:1800]) for s in story[end:end + 2]])
        context.patch(dict(progress=f'Читаем звуковые переходы сцен {start + 1}–{end}'))
        state = context.state()
        correction = state.get('soundPlanRetry') == start
        instructions = agent_prompt(engine, row['owner'], 'sound-director', DIRECTOR, context=context)
        if correction:
            instructions += ('\nCheck each foreground has a source, each effect has verbatim audible evidence, '
                             'all shot indices match and time bounds are valid. Return one valid JSON object.')
            if issue := state.get('soundPlanIssue'):
                # Diagnostics shown to the editor can be Russian. Only pass field names and shot numbers.
                fields = re.findall(r'(?:music|effect)(?:Start|End)|fadeIn|fadeOut|\d+', issue)
                if fields:
                    instructions += '\nReview the affected shot numbers and fields: ' + ', '.join(fields)
        step = f'spot-{start}' + ('-repair' if correction else '')
        reply = director_call(engine, row, context, 'sound-director', step, fal_step, 'openrouter/router', dict(
            model=ROUTER_MODEL, system_prompt=instructions, prompt=json.dumps(data, ensure_ascii=False),
            temperature=.1, max_tokens=9500))
        try:
            previous_locations = story[start - 1].get('locations', ()) if start else ()
            cues.extend(parse_cues(reply['output'], start, shots, cues[-1] if cues else {},
                                   previous_locations=previous_locations))
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            if not correction:
                context.patch(dict(COMPLETED_STEP, soundPlanRetry=start, soundPlanIssue=str(exc)[:300]))
                continue
            context.patch(dict(providerTerminalError=True))
            raise ValueError('Не удалось прочитать звуковую партитуру. ' + str(exc)) from exc
        context.patch(dict(COMPLETED_STEP, soundCues=cues, soundPlanRetry=None, soundPlanIssue=None))
    return cues


def spans(story, cues, override=''):
    """Use absolute sample positions; a continuing cue has a single source and playback cursor."""
    parts = []
    for role in ('ambience', 'effect', 'music'):
        runs = []
        offset = 0
        for shot, cue in zip(story, cues, strict=True):
            length = shot['frames'] * SAMPLES_PER_FRAME
            prompt = override if override and role == 'ambience' else cue[role]
            if override and role == 'effect':
                prompt = ''
            start = offset + round(length * cue.get(role + 'Start', 0))
            end = offset + round(length * cue.get(role + 'End', 1))
            if prompt and end > start:
                fade_out = round(RATE * cue.get('fadeOut', 0)) if role == 'music' else 0
                if role != 'effect' and runs and runs[-1]['end'] == start and runs[-1]['prompt'] == prompt:
                    runs[-1].update(end=end, fadeOut=max(runs[-1]['fadeOut'], fade_out))
                else:
                    fade_in = round(RATE * cue.get('fadeIn', 0)) if role == 'music' else 0
                    runs.append(dict(role=role, prompt=prompt, start=start, end=end, fadeIn=fade_in, fadeOut=fade_out,
                                     manual=bool(override and role == 'ambience')))
            offset += length
        if role == 'ambience':
            for left, right in zip(runs, runs[1:]):
                if left['end'] == right['start']:
                    blend = min(round(.18 * RATE), (right['end'] - right['start']) // 2)
                    left['end'] += blend
                    left['fadeOut'] = right['fadeIn'] = blend
        parts.extend(runs)
    return parts


def focus_automation(story, cues):
    """Build stem gain ramps on film time, including when rendering just one shot."""
    runs = []
    offset = 0
    for shot, cue in zip(story, cues, strict=True):
        length = shot['frames'] * SAMPLES_PER_FRAME
        windows = {r: (round(length * cue[r + 'Start']), round(length * cue[r + 'End']))
                   for r in ('music', 'effect') if cue[r]}
        speech = []
        authored = shot.get('speechWindows') or ([(0, length)] if shot.get('hasSpeech', bool(shot.get('dialogue'))) else [])
        for start, end in sorted(authored):
            start, end = max(0, start), min(length, end)
            if end <= start:
                continue
            if speech and start - speech[-1][1] < .35 * RATE:
                speech[-1] = (speech[-1][0], max(speech[-1][1], end))
            else:
                speech.append((start, end))
        edges = sorted({0, length, *(x for window in [*windows.values(), *speech] for x in window)})
        for left, right in zip(edges, edges[1:]):
            available = {'speech': any(start <= left < end for start, end in speech),
                         **{r: start <= left < end for r, (start, end) in windows.items()},
                         'ambience': bool(cue['ambience'])}
            focus = cue['focus']
            if not available.get(focus):
                focus = next((r for r, active in available.items() if active), 'silence')
            if runs and runs[-1][2] == focus:
                runs[-1] = (runs[-1][0], offset + right, focus)
            else:
                runs.append((offset + left, offset + right, focus))
        offset += length
    # Slew around a change of foreground. A frame cut inside a run has no automation point.
    points = [(0, runs[0][2])]
    for (start, cut, before), (_, end, after) in zip(runs, runs[1:]):
        lead, tail = .18, .18
        if after == 'speech':
            lead, tail = .22, 0
        elif before == 'speech':
            lead, tail = 0, .32
        points.append((cut - min(round(lead * RATE), (cut - start) // 2), before))
        points.append((cut + min(round(tail * RATE), (end - cut) // 2), after))
    times = np.array([t for t, _ in points])
    levels = {role: np.array([10 ** (FOCUS_LEVELS[focus][role] / 20) for _, focus in points])
              for role in ('music', 'ambience', 'effect')}
    return times, levels


def native_cue(span):
    music = span['role'] == 'music'
    seconds = (span['end'] - span['start']) / RATE
    prompt = span['prompt']
    if not music and not span.get('manual'):
        suffix = ' No music or intelligible voices.'
        prompt = prompt[:AMBIENCE_PROMPT_LIMIT - len(suffix)].rstrip() + suffix
    return dict(model=MUSIC_MODEL if music else AMBIENCE_MODEL, prompt=prompt,
                durationMs=round(1000 * min(600 if music else 30, max(3 if music else .5, seconds))),
                loop=span['role'] == 'ambience' and seconds > 30, soundtrack=True, designed=True)


def provider_cue(event, profile, options):
    # Keep source_key() independent of runtime addressing for old checkpoints.
    native = native_cue(event)
    template = (profile or {}).get('templateId', native['model'])
    native['durationMs'] = audio_duration_ms(template, native['durationMs'])
    if template == ACE_STEP:
        native.update(audioRole='music', bpm=options.get('bpm', 90))
    elif event['role'] != 'music':
        native.update({k: options[k] for k in ('promptInfluence', 'effectSteps') if k in options})
    return native


def cue_targets(request, cues):
    offsets = {}
    recorded = {}
    offset = 0
    for shot in request['story']:
        end = offset + shot['frames'] * SAMPLES_PER_FRAME
        offsets[shot['id']] = (offset, end)
        recorded[shot['id']] = {sound['role'] for sound in shot.get('providedSounds', [])}
        offset = end
    selected = {(c['sceneId'], c['spec']['audioRole']) for c in request['children']}
    events = []
    for span in spans(request['story'], cues, request['override']):
        role = 'music' if span['role'] == 'music' else 'ambience'
        targets = [scene for scene, (a, b) in offsets.items()
                   if (scene, role) in selected and span['start'] < b and span['end'] > a and
                   not (span['role'] in ('ambience', 'music') and span['role'] in recorded[scene] and not span.get('manual'))]
        if targets:
            events.append(dict(span, targets=targets, layer=role))
    return offsets, events


def source_key(event):
    return fingerprint([event['role'], event['start'], event['end'], native_cue(event)])


def recorded_sources(job):
    recordings = job.get('soundSources', {})
    if 'sound-cue-0' not in recordings:
        return recordings
    # Early jobs checkpointed by position. Recover the mapping using their original event list.
    request, cues = job['request'], job.get('soundCues', [])
    if len(cues) != len(request['story']):
        return {}
    return {source_key(event): recordings[f'sound-cue-{i}'] for i, event in enumerate(cue_targets(request, cues)[1])
            if f'sound-cue-{i}' in recordings} | recordings


def continuity_key(event):
    return fingerprint([event['role'], event['start'], event['end'], event['prompt'] if event['manual'] else ''])


def recording_settings(request):
    """Compare the resolved profile and controls for each layer independently."""
    options = request.get('soundOptions', {})
    controls = {'music': (options.get('bpm', 90),),
                'ambience': (request['override'], options.get('effectSteps', 25), options.get('promptInfluence', .65))}
    return {spec['audioRole']: (spec['model'], controls[spec['audioRole']])
            for child in request['children'] if (spec := child['spec'])['audioRole'] in controls}


def mounted_sources(history, project, request, signature):
    """Keep the performance already heard across a cut, even after a spotting schema upgrade."""
    targets = {(c['sceneId'], c['spec']['audioRole']) for c in request['children']}
    selected = {s['id']: s['mix'] for s in project['scenes']}
    mounts = {}
    for child in history:
        scene, layer = child['sceneId'], child['spec'].get('audioRole')
        if (child.get('timelineParent') and child.get('output') and not child.get('audioVersionDeletedAt')
                and (scene, layer) not in targets and scene in selected and layer in TITLES
                and selected[scene][layer]['url'] == child['output']):
            mounts.setdefault(child['timelineParent'], set()).add((scene, layer))
    if not mounts:
        return {}
    without_locations = [{k: v for k, v in s.items() if k != 'locations'} for s in request['story']]
    without_speech = [{k: v for k, v in s.items() if k not in ('hasSpeech', 'speechWindows')} for s in without_locations]
    compatible = {signature, fingerprint(without_locations), fingerprint(without_speech)}
    requested = recording_settings(request)
    shared = {}
    for job in history:
        if job['id'] not in mounts or job.get('scoreSignature') not in compatible:
            continue
        old = job['request']
        recorded = recording_settings(old)
        recordings = recorded_sources(job)
        for event in cue_targets(old, job['soundCues'])[1]:
            layer = event['layer']
            if event['role'] == 'effect' or layer not in requested or recorded.get(layer) != requested[layer]:
                continue
            heard = {(s, layer) for s in event['targets']}
            if heard & mounts[job['id']] and (asset := recordings.get(source_key(event))):
                shared.setdefault(continuity_key(event), asset)
    return shared


def plan_beds(workspace, project, scenes, body, settings, config, *, ambience, music):
    override = body.get('ambiencePrompt', '')
    if not isinstance(override, str) or len(override) > AMBIENCE_PROMPT_LIMIT:
        raise HTTPException(400, 'Описание атмосферы вмещает до 450 символов.')
    options = {'ambience': ambience, 'music': music}
    replace = {'ambience': body.get('replaceAmbience', False), 'music': body.get('replaceMusic', False)}
    if any(type(value) is not bool for value in (*options.values(), *replace.values())):
        raise HTTPException(400, 'Проверьте настройки слоёв звука.')
    story = story_snapshot(project)
    signature = fingerprint(story)
    history = [j for j in workspace['jobs'] if j['projectId'] == project['id'] and j['kind'] == 'audio']
    known = next((j['soundCues'] for j in history if j.get('scoreSignature') == signature and
                  j['request'].get('scoreVersion') == SCORE_VERSION and
                  len(j.get('soundCues', [])) == len(story)), None)
    busy = {i for j in history if blocks_generation(j) for i in j.get('timelineScenes', {j['sceneId']: None})}
    has_story = override.strip() or any(s['script'].strip() or s['setting'] or s['dialogue'] for s in story)
    rows, children = [], []
    for scene in scenes:
        for role, enabled in options.items():
            if not enabled:
                continue
            reason = ''
            if scene['id'] in busy:
                reason = 'Звук уже в очереди'
            elif scene['mix'][role]['url'] and not replace[role]:
                reason = TITLES[role] + ' уже в монтаже'
            elif not has_story:
                reason = 'Нужно описание места или действия'
            elif not role_ready(settings, 'sound-director') or not role_ready(
                    settings, 'music' if role == 'music' else 'effects', MUSIC_MODEL if role == 'music' else AMBIENCE_MODEL):
                reason = 'Подключите модель партитуры и модель для выбранной дорожки'
            rows.append(dict(sceneId=scene['id'], name=scene['name'], seconds=scene['seconds'], stage=role,
                             reason=reason, quote=None, modelId=role_id(settings, 'music' if role == 'music' else 'effects', MUSIC_MODEL if role == 'music' else AMBIENCE_MODEL)))
            if reason:
                continue
            model = role_id(settings, 'music', MUSIC_MODEL) if role == 'music' else role_id(settings, 'effects', AMBIENCE_MODEL)
            spec = dict(kind='audio', model=model, audioRole=role, seconds=scene['seconds'],
                        resolution=project['resolution'], start='', end='', script='', style='', refs=[])
            children.append(dict(kind='audio', projectId=project['id'], sceneId=scene['id'], revision=scene['revision'],
                                 spec=spec, name=scene['name'] + ' · ' + TITLES[role],
                                 provider=(snapshot_profile(settings, model) or {}).get('adapter', 'fal'),
                                 request=dict(soundtrack=True, model=model), previousAudio=scene['mix'][role]['url'],
                                 inputSignature=fingerprint(ambience_inputs(project, scene)), audioReset=scene.get('audioReset', 0)))
    if not children:
        return rows, []
    selected = {s['id'] for s in scenes}
    cuts = [cut for cut in layout(project) if cut['id'] in selected]
    seconds = sum(c['frames'] for c in cuts) / 24
    if seconds * RATE * 4 > 2**32 - 4096:
        raise HTTPException(400, 'Дорожка превышает допустимый размер WAV. Разделите таймлайн на части.')
    request = dict(story=story, cuts=cuts, children=children, override=override.strip(), scoreVersion=SCORE_VERSION)
    options = {key: body[key] for key in ('promptInfluence', 'effectSteps', 'musicModel', 'effectsModel') if key in body}
    if music and 'bpm' in body:
        from .film_music import tempo
        options['bpm'] = tempo(body)
    if options:
        request['soundOptions'] = options
    shared = mounted_sources(history, project, request, signature)
    if shared:
        request['continuingSources'] = shared
    price = None
    if known:
        known = saved_cues(known)
        request['knownCues'] = known
        amounts = {}
        _, events = cue_targets(request, known)
        for event in events:
            existing = shared.get(continuity_key(event))
            model = role_id(settings, 'music', MUSIC_MODEL) if event['role'] == 'music' else role_id(settings, 'effects', AMBIENCE_MODEL)
            native = provider_cue(event, snapshot_profile(settings, model), options)
            native['model'] = model
            amount = 0 if existing else quote('audio', native, settings, config.runtime)['amount']
            for i, scene_id in enumerate(event['targets']):
                k = (scene_id, event['layer'])
                part = 0 if i else amount
                subtotal = amounts.get(k, 0)
                amounts[k] = None if subtotal is None or part is None else subtotal + part
        for row in rows:
            if not row['reason']:
                key = (row['sceneId'], row['stage'])
                amount = amounts.get(key, 0)
                row.update(quote=dict(amount=round(amount, 5) if amount is not None else None),
                           sharedTrack=key in amounts and amount == 0, plannedSilence=key not in amounts)
        total = None if None in amounts.values() else round(sum(amounts.values()), 5)
        price = dict(amount=total, unit='USD', estimated=True)
    spec = dict(children[0]['spec'], model='Звук по сценарию', seconds=seconds, audioRole='design')
    parent = dict(kind='audio', projectId=project['id'], sceneId='', revision=0,
                  provider=(snapshot_profile(settings, role_id(settings, 'sound-director')) or {}).get('adapter', 'fal'),
                  name='Звуковая дорожка · ' + (scenes[0]['name'] if len(scenes) == 1 else project['name']),
                  scoreSignature=signature, request=request, inputSignature=fingerprint(request), spec=spec,
                  timelineScenes={c['sceneId']: c['revision'] for c in children})
    if price:
        parent['quote'] = price
    return rows, [parent]


def record_cue(row, context, engine, event, index, folder):
    state = context.state()
    recordings = state.get('soundSources', {})
    step = f'sound-cue-{index}'
    key = source_key(event)
    media, owner = engine.media, row['owner']
    request = state['request']
    asset = (recordings.get(key) or recordings.get(step) or request.get('sharedSources', {}).get(key)
             or request.get('continuingSources', {}).get(continuity_key(event)))
    if not asset:
        role = 'music' if event['role'] == 'music' else 'effects'
        profile = (state.get('inferenceProfiles') or {}).get(role)
        native = provider_cue(event, profile, request.get('soundOptions', {}))
        label = 'Музыка' if event['role'] == 'music' else 'Шумы действия' if event['role'] == 'effect' else 'Атмосфера'
        context.patch(dict(progress=f'{label} · запись {index + 1}'))
        if profile and profile['templateId'] == ACE_STEP:
            from . import runpod_video
            step_model(context, 'music', ACE_STEP)
            connection = provider_for(engine.vault.read(owner), profile)
            raw = runpod_video.generate(engine, row, context, connection, request=native, music_step=step)
        else:
            if event['role'] == 'music':
                endpoint = step_model(context, 'music', native['model'])
                reply = fal_step(engine, row, context, step, endpoint, engine.audio_body(native, 'fal'))
            else:
                reply = record_effect(engine, row, context, step, native, fal_step)
            raw = media.download(owner, reply['audio']['url'], 'audio', context.check)
        decoded = folder / 'source.wav'
        loudness = {'music': -16, 'ambience': -23, 'effect': -19}[event['role']]
        try:
            inspect_generated_audio(raw, context)
            ffmpeg(['-i', raw, '-map', '0:a:0', '-af', f'loudnorm=I={loudness}:LRA=9:TP=-2',
                    '-ar', RATE, '-ac', 2, '-c:a', 'pcm_s16le', decoded], check=context.check)
        finally:
            raw.unlink(missing_ok=True)
        if not audible_recording(decoded, event['role'], native['durationMs'], context.check):
            reject_generated_audio(context)
        asset = save_wav(media, owner, decoded, label)
    if key not in recordings:
        context.patch(dict(COMPLETED_STEP, soundSources={**recordings, key: asset}))
    path = media.path(owner, ref(asset))
    frames = event['end'] - event['start']
    with wave.open(str(path), 'rb') as recording:
        recorded = recording.getnframes()
    if event['role'] != 'effect' and recorded + round(.12 * RATE) < frames:
        fitted = folder / f'cue-{index}.wav'
        if event['role'] == 'music' and recorded >= .8 * frames:
            filters = [*tempo_filters(recorded / frames), 'apad', f'atrim=end_sample={frames}']
            ffmpeg(['-i', path, '-af', ','.join(filters), '-c:a', 'pcm_s16le', fitted], check=context.check)
        else:
            repeat_ambience(path, fitted, frames, folder, context.check)
        path = fitted
    if event['role'] == 'effect' and recorded > frames:
        event['sourceOffset'] = impact_offset(path, frames)
    return path


def impact_offset(path, frames):
    """Keep a short authored impact audible when the model's minimum clip is longer."""
    with wave.open(str(path), 'rb') as src:
        data = np.frombuffer(src.readframes(src.getnframes()), dtype='<i2').reshape(-1, 2)
    levels = np.max(np.abs(data.astype(np.int32)), axis=1)
    peak = int(levels.argmax())
    # Keep the original attack and timing if there is already a clear sound in the window.
    if peak < frames or levels[:frames].max() >= .15 * levels[peak]:
        return 0
    return min(len(levels) - frames, peak - min(round(.025 * RATE), frames // 4))


def samples(event, source, start, end):
    first, last = max(start, event['start']), min(end, event['end'])
    pos = first - event['start']
    source_pos = pos + event.get('sourceOffset', 0)
    last = min(last, first + source.getnframes() - source_pos)
    if last <= first:
        return None
    source.setpos(source_pos)
    block = np.frombuffer(source.readframes(last - first), dtype='<i2').reshape(-1, 2)
    length = event['end'] - event['start']
    # Only cue boundaries get ramps. Picture cuts inside a cue are ordinary consecutive samples.
    fade_in = min(length // 2, max(round(.008 * RATE), event['fadeIn']))
    fade_out = min(length, max(round(.015 * RATE), event['fadeOut']))
    if pos < fade_in or pos + len(block) > length - fade_out:
        t = np.arange(pos, pos + len(block))
        envelope = np.minimum(1., np.minimum(t / max(1, fade_in), (length - 1 - t) / max(1, fade_out)))
        block = block * envelope[:, None]
    return first - start, block


def pcm(block):
    return np.clip(np.rint(block), -32768, 32767).astype('<i2').tobytes()


def render_beds(row, context, engine, request, folder):
    cues = score_story(row, context, engine, request)
    offsets, events = cue_targets(request, cues)
    # Jobs already recording during an upgrade may carry an earlier, partially completed score.
    automation = focus_automation(request['story'], cues) if all('focus' in cue for cue in cues) else None
    by_scene = {}
    for index, event in enumerate(events):
        event['path'] = record_cue(row, context, engine, event, index, folder)
        for scene_id in event['targets']:
            by_scene.setdefault(scene_id, []).append(event)
    context.patch(dict(progress='Сводим непрерывные дорожки и нарезаем версии для монтажа', soundCues=cues))
    media, owner = engine.media, row['owner']
    master = folder / 'beds.wav'
    layers = {role: {} for role in TITLES}
    with wave.open(str(master), 'wb') as output:
        initialize_wav(output)
        for cut in request['cuts']:
            scene_id = cut['id']
            first, last = offsets[scene_id]
            active = by_scene.get(scene_id, [])
            roles = {e['layer'] for e in active}
            with ExitStack() as stack:
                sources = [(e, stack.enter_context(wave.open(str(e['path']), 'rb'))) for e in active]
                clips = {}
                for role in roles:
                    writer = stack.enter_context(wave.open(str(folder / (role + '.wav')), 'wb'))
                    initialize_wav(writer)
                    clips[role] = writer
                for at in range(first, last, RATE):
                    context.check()
                    end = min(at + RATE, last)
                    mix = np.zeros((end - at, 2), dtype=np.float32)
                    blocks = {role: np.zeros_like(mix) for role in roles}
                    for event, source in sources:
                        part = samples(event, source, at, end)
                        if part is not None:
                            pos, data = part
                            if automation is not None and not event['manual']:
                                times, levels = automation
                                frame = at + pos
                                gain = np.interp(np.arange(frame, frame + len(data)), times, levels[event['role']])
                                data = data * gain[:, None]
                            blocks[event['layer']][pos:pos + len(data)] += data
                    for role, block in blocks.items():
                        clips[role].writeframesraw(pcm(block))
                        mix += block * (.78 if role == 'music' else .55)
                    output.writeframesraw(pcm(mix))
            for role in roles:
                title = MUSIC_SLICE_TITLE if role == 'music' else TITLES[role] + ' сцены'
                layers[role][scene_id] = save_wav(media, owner, folder / (role + '.wav'), title, timeline_music=role == 'music')
    return dict(master=save_wav(media, owner, master, 'Музыка и атмосфера'), layers=layers)
