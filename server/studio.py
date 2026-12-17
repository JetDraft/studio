"""Native workspace references, input snapshots, job requests and atomic application."""
import hashlib
import json
import math
import re
from pathlib import Path

from fastapi import HTTPException

from .dialogue import performance_prompt, script_fields, validation_error, visual_prompt
from .directing import direction_text, visual_intent
from .shot_prompt import compose_action, fit_description
from .store import now, uid
from .transitions import validate_effect
from .video_models import (BY_ID, RESOLUTIONS, RUNPOD_BF16, RUNPOD_H3_TEMPLATES, RUNPOD_LTX, RUNPOD_WAN,
                           WORK_MODES, accepts_text_without_frames)
from .voice_catalog import EMOTIONS, SPEECH_MODELS, VOICES, VOICE_SAMPLE_DESCRIPTION_LIMIT, VOICE_SAMPLE_TEXT_LIMIT

SERVER = re.compile(r'^srv:([\da-fA-F-]{36})$')
PUBLIC = re.compile(r'^/(media|styles)/[\w.-]+$')
STYLE_PROMPTS = json.loads(Path(__file__).with_name('style_prompts.json').read_text(encoding='utf-8'))
VISUAL_KINDS = {'Персонаж': 'Character', 'Фон': 'Background', 'Реквизит': 'Prop'}
AUDIO_LANES = ('voice', 'effects', 'model', 'music')


def audio_lane_muted(muted, lane):
    return muted.get(lane, muted.get('scene', False))


def ref(key):
    match = SERVER.fullmatch(key)
    if match:
        return {'assetId': match.group(1)}
    if PUBLIC.fullmatch(key):
        return {'publicPath': key[1:]}
    raise HTTPException(400, 'Материал не загружен на сервер.')


def key(value):
    return 'srv:' + value['assetId'] if 'assetId' in value else '/' + value['publicPath']


def key_for(scene, side):
    if side in ('first', 'last'):
        return scene['keys'][side]
    if not isinstance(side, str) or not side.startswith('middle:'):
        return None
    sought = side[len('middle:'):]
    for k in scene.get('middleKeys', []):
        ident = k.get('id') or ('source-' + str(k['sourceIndex']) if 'sourceIndex' in k else None)
        if ident == sought:
            return k
        if ident is None and sought.startswith('at-'):
            try:
                if float(sought[3:]) == k['at']:
                    return k
            except ValueError:
                return None
    return None


def selected_key(scene, side):
    keyframe = key_for(scene, side)
    if not keyframe:
        return ''
    image = keyframe['image']
    if not image:
        return ''
    if 'chosen' in keyframe:
        return image if keyframe['chosen'] is True else ''
    if image == (scene.get('source') or {}).get('poster') or any(image == f['image'] for f in scene['frames']):
        return ''
    return image


def picked_images(scene):
    return list(filter(None, [selected_key(scene, 'first'), *(k['image'] for k in scene.get('middleKeys', [])),
                              selected_key(scene, 'last')]))


def style_text(styles, style_id):
    style_id = style_id or 'photorealism'
    if style_id in STYLE_PROMPTS:
        return STYLE_PROMPTS[style_id]
    style = next((v for v in styles if v['id'] == style_id), {})
    return '. '.join(filter(None, (style.get('name', style_id), style.get('subtitle', ''))))


def style_image(project, style_id):
    if style_id in STYLE_PROMPTS:
        return ''
    return next((style['image'] for style in project.get('customStyles', []) if style['id'] == style_id), '')


def style_image_direction(marker):
    return f'Use {marker} for visual style only: match its palette, lighting, textures and rendering technique.'


def visual_label(kind, name, look):
    if look == 'Основной образ':
        look = 'Primary look'
    return f"{VISUAL_KINDS.get(kind, 'Asset')}: {name} ({look})"


def validate_workspace(value, owner, media):
    if value.get('version') != 1 or not isinstance(value.get('projects'), list) or not isinstance(value.get('prefs'), dict):
        raise HTTPException(400, 'Некорректный формат студии.')
    seen = set()
    def finite(n):
        return isinstance(n,(int,float)) and not isinstance(n,bool) and math.isfinite(n)
    def valid_fader(value):
        return (isinstance(value, dict) and finite(value.get('gain')) and 0 <= value['gain'] <= 1 and
                all(finite(value.get(field)) and 0 <= value[field] <= 86400 for field in ('fadeIn', 'fadeOut')))
    def valid_ref(k):
        if not isinstance(k,str) or (k and not SERVER.fullmatch(k) and not PUBLIC.fullmatch(k)):
            raise ValueError('Некорректная ссылка на медиафайл.')
    def validate_references(items, scoped=False):
        if not isinstance(items, list):
            raise ValueError('Проверьте кадры-референсы.')
        images = set()
        for item in items:
            if (not isinstance(item, dict) or not isinstance(item.get('label'), str) or not item['label'].strip()
                    or not item.get('image') or scoped and item.get('target') not in ('scene', 'first', 'last')):
                raise ValueError('Проверьте кадр-референс.')
            valid_ref(item['image'])
            if item['image'] in images:
                raise ValueError('Этот референс уже добавлен.')
            images.add(item['image'])
    def clip(c):
        valid_ref(c['url'])
        valid_ref(c['poster'])
        if not c['url'] or not finite(c['duration']) or c['duration'] <= 0 or not finite(c['start']) or c['start'] < 0:
            raise ValueError('Проверьте границы клипа.')
    def validate_actor_voice(voice, kind):
        if kind != 'Персонаж' or not isinstance(voice, dict) or voice.get('language') not in VOICES:
            raise ValueError('Проверьте настройки голоса персонажа.')
        preset, sample = voice.get('preset'), voice.get('sample')
        if not (preset or sample) or (preset is not None and preset not in VOICES[voice['language']][1]):
            raise ValueError('Выберите голос или загрузите аудиообразец.')
        if sample is not None:
            if (not isinstance(sample, dict) or not isinstance(sample.get('url'), str) or
                    not isinstance(sample.get('name'), str) or not SERVER.fullmatch(sample['url'])):
                raise ValueError('Загрузите аудиообразец на сервер.')
            if any(field in sample and (not isinstance(sample[field], str) or len(sample[field]) > limit)
                   for field, limit in (('description', VOICE_SAMPLE_DESCRIPTION_LIMIT), ('text', VOICE_SAMPLE_TEXT_LIMIT))):
                raise ValueError('Проверьте описание голоса и текст образца.')
            meta = media.record(owner, ref(sample['url'])['assetId'])['metadata']
            if not meta.get('hasAudio') or meta.get('hasVideo'):
                raise ValueError('Для голоса персонажа нужен аудиофайл.')
    def validate_visual_assets(visual):
        if 'voice' in visual:
            validate_actor_voice(visual['voice'], visual['kind'])
        for look in visual['looks']:
            valid_ref(look['image'])
            if 'guide' in look:
                valid_ref(look['guide'])
            if 'voice' in look:
                validate_actor_voice(look['voice'], visual['kind'])
        for item in (visual, *visual['looks']):
            for trial in item.get('voiceTrials', []):
                valid_ref(trial['url'])
    def validate_sound(sound):
        from .folder_content import SOUND_ROLES
        if (not isinstance(sound.get('id'), str) or not isinstance(sound.get('name'), str) or not sound['name'].strip()
                or sound.get('role') not in SOUND_ROLES or not isinstance(sound.get('context', ''), str)
                or not isinstance(sound.get('description', ''), str)):
            raise ValueError('Проверьте запись в библиотеке звуков.')
        valid_ref(sound.get('url', ''))
        if sound.get('url', '').startswith('srv:'):
            meta = media.record(owner, ref(sound['url'])['assetId'])['metadata']
            if not meta.get('hasAudio') or meta.get('hasVideo'):
                raise ValueError('В библиотеку звуков добавляется аудиофайл.')
    try:
        folders = value.get('projectFolders', [])
        if not isinstance(folders, list) or any(
                not isinstance(folder, dict) or not isinstance(folder.get('id'), str) or not folder['id'] or
                not isinstance(folder.get('name'), str) or not 0 < len(folder['name'].strip()) <= 100 for folder in folders):
            raise ValueError('Проверьте папки проектов.')
        folder_ids = {folder['id'] for folder in folders}
        if len(folder_ids) != len(folders):
            raise ValueError('В папках проектов есть одинаковые идентификаторы.')
        folder_material = {}
        for folder in folders:
            content = folder.get('content', {'visuals': [], 'sounds': []})
            if not all(isinstance(content.get(group), list) for group in ('visuals', 'sounds')):
                raise ValueError('Проверьте библиотеку папки.')
            for visual in content['visuals']:
                if (not isinstance(visual.get('id'), str) or not isinstance(visual.get('name'), str) or
                        visual.get('kind') not in VISUAL_KINDS):
                    raise ValueError('Проверьте объект в библиотеке папки.')
                validate_visual_assets(visual)
            for sound in content['sounds']:
                validate_sound(sound)
            for source in content.get('sources', []):
                if not isinstance(source.get('name'), str) or not source.get('mime', '').startswith('image/'):
                    raise ValueError('Проверьте исходное изображение в папке.')
                valid_ref(source['url'])
            folder_material[folder['id']] = {group: {asset['id'] for asset in content[group]} for group in ('visuals', 'sounds')}
            if any(len(folder_material[folder['id']][group]) != len(content[group]) for group in ('visuals', 'sounds')):
                raise ValueError('В библиотеке папки есть одинаковые идентификаторы.')
        preferred = value['prefs'].get('defaultStyle')
        if preferred is not None:
            if not all(isinstance(preferred[k], str) for k in ('id', 'name', 'subtitle', 'category', 'image')):
                raise ValueError('Проверьте стиль по умолчанию.')
            valid_ref(preferred['image'])
            if preferred['image'].startswith('srv:'):
                media.path(owner, ref(preferred['image']))
        for p in value['projects']:
            if not isinstance(p['name'],str) or not p['name'].strip() or not isinstance(p['id'],str) or p['id'] in seen or p['resolution'] not in RESOLUTIONS or p['mode'] not in ('adapt','create','edit'):
                raise ValueError('Проверьте параметры проекта.')
            seen.add(p['id'])
            if 'reshoot' in p and (p.get('workMode') != 'photo-prompt' or not isinstance(p['reshoot'], dict)
                    or p['reshoot'].keys() - {'approvedTakeId'}
                    or ('approvedTakeId' in p['reshoot'] and
                        (not isinstance(p['reshoot']['approvedTakeId'], str) or not p['reshoot']['approvedTakeId']))):
                raise ValueError('Проверьте параметры пересъёмки по кадрам.')
            if 'wizard' in p:
                draft = p['wizard']
                if (not isinstance(draft, dict) or not isinstance(draft.get('script'), str)
                        or not all(isinstance(draft.get(key), expected) for key, expected in (
                            ('attachments', list), ('guides', dict), ('voices', dict), ('notes', list)))
                        or any(not isinstance(note, str) for note in draft['notes'])
                        or ('batchId' in draft and (not isinstance(draft['batchId'], str) or not draft['batchId']))
                        or ('turnId' in draft and (not isinstance(draft['turnId'], str) or not draft['turnId']))
                        or ('approvedAt' in draft and (type(draft['approvedAt']) is not int or draft['approvedAt'] < 1))):
                    raise ValueError('Проверьте данные мастера проекта.')
                for material in draft['attachments']:
                    if not all(isinstance(material[field], str) for field in ('name', 'mime', 'url')) or not material['url']:
                        raise ValueError('Проверьте вложения сценария.')
                    valid_ref(material['url'])
                for guide in draft['guides'].values():
                    valid_ref(guide['url'])
                for voice in draft['voices'].values():
                    if (voice['language'] not in VOICES or not all(isinstance(voice[field], str) and voice[field].strip() and
                            len(voice[field]) <= limit for field, limit in (('text', VOICE_SAMPLE_TEXT_LIMIT),
                                                                            ('description', VOICE_SAMPLE_DESCRIPTION_LIMIT)))):
                        raise ValueError('Проверьте план голосов мастера.')
                errors = draft.get('errors', [])
                if not isinstance(errors, list) or any(not isinstance(entry, dict) or
                        not all(isinstance(entry.get(field), str) for field in ('label', 'message')) for entry in errors):
                    raise ValueError('Проверьте состояние подготовки мастера.')
            if 'workMode' in p and (not isinstance(p['workMode'], str) or p['workMode'] not in WORK_MODES):
                raise ValueError('Проверьте режим работы проекта.')
            if 'videoModel' in p and (not isinstance(p['videoModel'], str)
                                      or not p['videoModel'].strip() or len(p['videoModel']) > 160):
                raise ValueError('Проверьте видеомодель проекта.')
            if 'folderId' in p and p['folderId'] not in folder_ids:
                raise ValueError('Папка проекта уже удалена. Выберите другую.')
            materials = folder_material.get(p.get('folderId'), {})
            for field in ('introTransition', 'outroTransition'):
                if field in p:
                    validate_effect(p[field])
            if p.get('aspectRatio', '16:9') not in ('16:9', '9:16') or type(p.get('fadeCuts', False)) is not bool:
                raise ValueError('Проверьте формат и переходы фильма.')
            if p.get('voiceLanguage', 'original') not in ('original', *VOICES):
                raise ValueError('Проверьте язык озвучки проекта.')
            if not isinstance(p.get('audioMuted', {}), dict) or any(
                    k not in ('source', 'scene', *AUDIO_LANES) or not isinstance(v, bool) for k, v in p.get('audioMuted', {}).items()):
                raise ValueError('Проверьте выключенные звуковые дорожки.')
            if 'musicBed' in p:
                music = p['musicBed']
                if (not valid_fader(music) or not isinstance(music.get('name'), str) or not music.get('url') or
                        not finite(music.get('duration')) or music['duration'] <= 0):
                    raise ValueError('Проверьте сквозную музыку проекта.')
                valid_ref(music['url'])
                media.path(owner, ref(music['url']))
            from .directing import validate_directing
            validate_directing(p)
            scenes = set()
            for s in p['scenes']:
                if s['id'] in scenes or not isinstance(s['revision'], int) or not finite(s['seconds']) or not 0 < s['seconds'] <= 86400:
                    raise ValueError('Некорректные параметры сцены.')
                scenes.add(s['id'])
                if s.get('scriptFormat', 'screenplay') not in ('action', 'screenplay'):
                    raise ValueError('Проверьте формат сценария сцены.')
                for field in ('transitionIn', 'transitionStart', 'transitionEnd'):
                    if field in s:
                        validate_effect(s[field])
                validate_references(s.get('frameReferences', []), scoped=True)
                if 'previewTakeId' in s and not isinstance(s['previewTakeId'], str):
                    raise ValueError('Проверьте версию видео для предпросмотра.')
                valid_ref(s['sketch'])
                if s.get('source'): clip(s['source'])
                if 'videoReference' in s:
                    clip(s['videoReference'])
                    media.path(owner, ref(s['videoReference']['url']))
                if 'motionGuide' in s:
                    from .motion_guide import Stage, VIEWS
                    guide = s['motionGuide']
                    if guide.get('plan'):
                        Stage.model_validate(guide['plan'])
                    if not isinstance(guide.get('sourceKey'), str) or guide.get('aspect') not in ('9:16', '16:9') or not finite(guide.get('seconds')) or guide['seconds'] <= 0:
                        raise ValueError('Проверьте параметры схемы движения.')
                    for view in VIEWS:
                        part = guide[view]
                        clip({**part, 'poster': part.get('poster', '')})
                        reference = ref(part['url'])
                        if 'assetId' not in reference:
                            raise ValueError('Загрузите оба видео схемы в студию.')
                        media.path(owner, reference)
                        info = media.record(owner, reference['assetId'])['metadata']
                        if abs(part['duration'] - guide['seconds']) > 1/24 + .001 or part.get('hasAudio'):
                            raise ValueError('Длительность немой схемы должна совпадать с планом.')
                        width, height = info.get('width') or 0, info.get('height') or 0
                        ratio = 9/16 if guide['aspect'] == '9:16' else 16/9
                        if (not info.get('hasVideo') or info.get('hasAudio') or not height or abs(width/height/ratio - 1) > .03
                                or part['start'] + part['duration'] > (info.get('durationMs') or 0)/1000 + 1/24 + .001):
                            raise ValueError('Проверьте формат, границы и отсутствие звука в файле схемы.')
                if s.get('motionSource', 'original') not in ('original', 'clay', 'outline') or (s.get('motionSource') in ('clay', 'outline') and not s.get('motionGuide')):
                    raise ValueError('Выберите готовую схему движения.')
                if 'dialogue' in s and validation_error(s['dialogue'], s['seconds']):
                    raise ValueError('Проверьте текст и таймкоды реплик сцены.')
                if type(s.get('muteTake', False)) is not bool:
                    raise ValueError('Проверьте настройку звука дубля.')
                controls = s.get('audioLanes', {})
                if not isinstance(controls, dict) or any(
                        lane not in AUDIO_LANES or not valid_fader(value) or type(value.get('muted')) is not bool
                        for lane, value in controls.items()):
                    raise ValueError('Проверьте громкость и затухание дорожек сцены.')
                if type(s.get('audioReset', 0)) is not int or not 0 <= s.get('audioReset', 0) < 2**53:
                    raise ValueError('Проверьте версию настроек звука.')
                if 'voiceover' in s:
                    speech = s['voiceover']
                    if (not isinstance(speech, dict) or speech['target'] not in ('original', *VOICES) or
                            not finite(speech['seconds']) or not 0 < speech['seconds'] <= 86400 or not isinstance(speech['lines'], list)):
                        raise ValueError('Проверьте озвучку сцены.')
                    valid_ref(speech['track'])
                    if 'synthesis' in speech:
                        settings = speech['synthesis']
                        if (not isinstance(settings, dict) or settings.get('model') not in SPEECH_MODELS or
                                not finite(settings.get('speed')) or not .7 <= settings['speed'] <= 1.2 or
                                not finite(settings.get('pause')) or not 0 <= settings['pause'] <= 3 or
                                settings.get('emotion') not in ('', *EMOTIONS) or
                                not re.fullmatch(r'[a-f0-9]{64}', speech.get('sourceSignature') or '')):
                            raise ValueError('Проверьте настройки записи и утверждения озвучки.')
                    for line in speech['lines']:
                        if (not isinstance(line, dict) or any(not isinstance(line[k], str) for k in
                                ('text', 'original', 'character', 'voice', 'language', 'emotion')) or
                                line['language'] not in VOICES or line['voice'] not in VOICES[line['language']][1] or
                                not line['url'] or not all(finite(line[k]) for k in ('start', 'end', 'duration')) or
                                not 0 <= line['start'] < line['end'] <= speech['seconds'] + .001 or line['duration'] <= 0):
                            raise ValueError('Проверьте голос и длительность реплики.')
                        valid_ref(line['url'])
                        if any(field in line and (not finite(line[field]) or line[field] < 0)
                               for field in ('plannedStart', 'plannedEnd')):
                            raise ValueError('Проверьте исходные таймкоды реплики.')
                middle = s.get('middleKeys', [])
                if not isinstance(middle, list) or len(middle) > 6 or any(
                        not isinstance(k, dict) or not finite(k.get('at')) or
                        not (k.get('image') or (k.get('id') and (k.get('prompt') or k.get('originalImage'))
                                               and k.get('chosen') is False)) for k in middle):
                    raise ValueError('Проверьте отмеченные ключевые кадры.')
                for k in [s['keys']['first'], s['keys']['last'], *middle]:
                    valid_ref(k['image'])
                    valid_ref(k['sketch'])
                    if 'originalImage' in k:
                        valid_ref(k['originalImage'])
                    if any(type(k.get(field, False)) is not bool for field in ('geometryOnly', 'preserveSmallObjects')):
                        raise ValueError('Проверьте режим геометрии ключевого кадра.')
                    if 'continuity' in k:
                        from .continuity import validate_guide
                        validate_guide(k['continuity'], valid_ref)
                    if 'appearance' in k:
                        appearance = k['appearance']
                        if (not isinstance(appearance, dict) or not appearance.get('image') or
                                not isinstance(appearance.get('refs'), list) or not isinstance(appearance.get('style'), str)):
                            raise ValueError('Проверьте исходные материалы ключевого кадра.')
                        valid_ref(appearance['image'])
                        for image in appearance['refs']:
                            valid_ref(image)
                        if 'continuityTracks' in appearance or 'continuityStyle' in appearance:
                            from .route_frames import validate_appearance
                            validate_appearance(appearance)
                    if 'review' in k:
                        review = k['review']
                        if (not isinstance(review, dict) or review.get('by') not in ('author', 'assistant') or
                                type(review.get('at')) is not int or not review.get('image')):
                            raise ValueError('Проверьте отметку проверки кадра.')
                        valid_ref(review['image'])
                    validate_references(k.get('references', []))
                    if ('at' in k and (not finite(k['at']) or k['at'] < 0)
                            or 'sourceIndex' in k and (type(k['sourceIndex']) is not int or k['sourceIndex'] < 0)
                            or 'chosen' in k and type(k['chosen']) is not bool
                            or not isinstance(k.get('id', ''), str) or not isinstance(k.get('prompt', ''), str)):
                        raise ValueError('Проверьте параметры ключевого кадра.')
                for frame in s['frames']:
                    valid_ref(frame['image'])
                    if not finite(frame['at']) or frame['at'] < 0: raise ValueError('Неверная позиция кадра.')
                    if frame.get('origin') not in (None, 'image', 'sketch', 'video') or ('sourceIndex' in frame and
                            (type(frame['sourceIndex']) is not int or frame['sourceIndex'] < 0)):
                        raise ValueError('Неверный тип или номер исходного кадра.')
                if 'storyboard' in s and not isinstance(s['storyboard'], bool):
                    raise ValueError('Неверный режим раскадровки.')
                for track in ('origin','voice','music','ambience'):
                    layer = s['mix'][track]
                    valid_ref(layer['url'])
                    if not finite(layer['gain']) or not 0 <= layer['gain'] <= 1 or not finite(layer.get('offset',0)) or layer.get('offset',0)<0: raise ValueError('Проверьте параметры звука.')
                for sound in s.get('soundBindings', []):
                    if (not finite(sound.get('at', 0)) or not 0 <= sound.get('at', 0) < 86400 or
                            not finite(sound.get('gain', .35)) or not 0 <= sound.get('gain', .35) <= 1 or
                            not finite(sound.get('offset', 0)) or not 0 <= sound.get('offset', 0) <= 86400):
                        raise ValueError('Проверьте параметры звука сцены.')
                    if sound.get('soundId') not in materials.get('sounds', ()):
                        # A project may be moved with its previously resolved sound placements.
                        if not any(entry['id'] == sound.get('soundId') for entry in s.get('folderSounds', [])):
                            raise ValueError('Проверьте привязку звука к сцене.')
                for sound in s.get('folderSounds', []):
                    validate_sound(sound)
                    if (not finite(sound.get('at', 0)) or not 0 <= sound.get('at', 0) < 86400 or
                            not finite(sound.get('gain', .35)) or not 0 <= sound.get('gain', .35) <= 1 or
                            not finite(sound.get('offset', 0)) or not 0 <= sound.get('offset', 0) <= 86400):
                        raise ValueError('Проверьте позицию и уровень звука в сцене.')
                if type(s.get('lastTakeVersion', 0)) is not int or s.get('lastTakeVersion', 0) < 0:
                    raise ValueError('Некорректный номер версии видео.')
                for take in s['takes']:
                    clip(take)
                    if 'syncedVoice' in take:
                        valid_ref(take['syncedVoice'])
                    if 'hasAudio' in take and not isinstance(take['hasAudio'], bool):
                        raise ValueError('Проверьте звуковую дорожку дубля.')
                    if type(take.get('version', 1)) is not int or take.get('version', 1) < 1:
                        raise ValueError('Некорректный номер версии видео.')
            for v in p['visuals']:
                validate_visual_assets(v)
                if 'sharedFrom' in v:
                    source = v['sharedFrom']
                    if (not isinstance(source, dict) or source.get('projectId') == p['id'] or
                            any(not isinstance(source.get(k), str) or not source[k] for k in ('projectId', 'visualId'))):
                        raise ValueError('Проверьте источник общего референса.')
            for style in p['customStyles']: valid_ref(style['image'])
    except (TypeError,KeyError,ValueError) as exc:
        raise HTTPException(400, str(exc) if isinstance(exc,ValueError) else 'Проверьте структуру проекта.') from exc
    if seen and value.get('active') not in seen:
        raise HTTPException(400, 'Выберите существующий проект.')


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def bound_looks(p, s):
    return [(v, look) for v in p.get('visuals', []) for look in v['looks']
            if look['id'] == s.get('bindings', {}).get(v['id']) and look['image']]


def prompt_looks(project, scene):
    """A costume change is local to the shot. Never rename the shared library look."""
    costumes = (scene.get('direction') or {}).get('costumes', {})
    for actor, look in bound_looks(project, scene):
        costume = costumes.get(actor['id'], '').strip() if actor.get('kind') == 'Персонаж' else ''
        if costume:
            look = dict(look, name='use the face and hair only, wardrobe in this shot: ' + costume, costumeOverride=True)
        yield actor, look


def frame_references(scene, slot=None):
    images = [r['image'] for r in scene.get('frameReferences', []) if r['target'] in ('scene', slot)]
    if slot and (keyframe := key_for(scene, slot)):
        images.extend(r['image'] for r in keyframe.get('references', []))
    return list(dict.fromkeys(images))


def visual_inputs(p, s, slot=None):
    images = [look['image'] for _, look in bound_looks(p, s)]
    images.extend(frame_references(s, slot))
    if sample := style_image(p, s.get('style') or p.get('style')):
        images.append(sample)
    return list(dict.fromkeys(images))


def timed_frame_references(scene, seconds):
    positions = {'first': 0, 'last': seconds}
    inputs = [(positions[r['target']], r) for r in scene.get('frameReferences', []) if r['target'] in positions]
    frames = [(0, scene['keys']['first']), *((k['at'], k) for k in scene.get('middleKeys', [])),
              (seconds, scene['keys']['last'])]
    for at, frame in frames:
        inputs.extend((at, r) for r in frame.get('references', []))
    unique = dict.fromkeys((at, r['image'], r['label']) for at, r in inputs)
    return [dict(at=at, image=image, label=label) for at, image, label in unique]


def video_reference_inputs(project, scene, model, seconds):
    images = visual_inputs(project, scene)
    if not model.get('visualRefs') or not (model.get('referenceImageRoles') or
            model.get('templateId', model.get('id')) in RUNPOD_H3_TEMPLATES):
        return images, None
    timed = timed_frame_references(scene, seconds)
    return list(dict.fromkeys([*images, *(r['image'] for r in timed)])), timed


def timed_references_match(scene, spec):
    if 'sceneReferenceLabels' in spec and spec['sceneReferenceLabels'] != {
            r['image']: r['label'] for r in scene.get('frameReferences', []) if r['target'] == 'scene'}:
        return False
    return 'timedReferences' not in spec or spec['timedReferences'] == timed_frame_references(scene, spec['seconds'])


def frame_appearance(job):
    sent = {key(item['media']) for item in job.get('request', {}).get('images', []) if 'media' in item}
    return dict(refs=[image for image in job['spec'].get('refs', []) if image in sent],
                style=job['spec'].get('style') or '')


def preceding_shot(project, scene):
    opening = selected_key(scene, 'first')
    if not opening:
        return None
    previous = None
    for shot in project['scenes']:
        if shot['id'] == scene['id']:
            break
        previous = shot
    else:
        return None
    if not previous or selected_key(previous, 'last') != opening:
        return None
    return previous


def preceding_action(project, scene):
    previous = preceding_shot(project, scene)
    if not previous:
        return None
    narration = re.sub(r'«[^»]*»|"[^"]*"|“[^”]*”|„[^“]*“', '', previous['script'])
    narration = re.sub(r'(?im)^\s*(?:\d+\.\s*)?(?:audio/dialogue|dialogue|реплики)\s*:.*$', '', narration)
    return dict(id=previous['id'], name=previous['name'][:80], action=' '.join(narration.split())[:420])


def motion_tail(project, scene):
    previous = preceding_shot(project, scene)
    if previous:
        take = next((t for t in previous['takes'] if t['id'] == previous.get('takeId')), None)
        if take and take['duration'] >= 3:
            end = round((take['start'] + take['duration']) * 1000)
            return dict(video=ref(take['url']), startMs=end - 3000, endMs=end)


def shot_directions(scene):
    keys = scene.get('keys', {})
    return tuple((keys.get(side, {}).get('prompt') or '').strip() for side in ('first', 'last'))


def timed_directions(scene, seconds):
    opening, closing = shot_directions(scene)
    middle = sorted(scene.get('middleKeys', []), key=lambda k: k['at'])
    moments = [(0, opening), *((k['at'], k.get('prompt', '').strip()) for k in middle), (seconds, closing)]
    return [f'At {at:g}s: {text}' for at, text in moments if text]


def signature(p, s, kind, slot=None, *, frame_slots=None, resolution=None, visual_details=False, shot_direction_details=False):
    inputs = [s['script'], s.get('style') or p['style'], resolution or p['resolution'], s['frames'], s.get('source'),
              s.get('sketch'), s.get('bindings'), [look['image'] for _, look in bound_looks(p, s)], s['seconds']]
    if s.get('storyboard'):
        inputs.append('storyboard')
    if kind in ('video', 'image') and s.get('direction'):
        inputs.append(['direction', s['direction']])
    if kind in ('video', 'image') and (rules := visual_intent(p)):
        inputs.append(['visualIntent', rules])
    if kind == 'video' and s.get('scriptFormat') == 'action':
        inputs.append('action-only script')
    if kind in ('image', 'video') and p.get('aspectRatio') == '9:16':
        inputs.append('9:16')
    if kind in ('image', 'video') and (references := frame_references(s, slot)):
        inputs.append(['frameReferences', references])
    if visual_details:
        if kind == 'video' and (previous := preceding_action(p, s)):
            inputs.append(['precedingAction', previous])
        if looks := bound_looks(p, s):
            inputs.append([(v.get('kind'), v.get('name'), look.get('name')) for v, look in looks])
        style_id = s.get('style') or p['style']
        custom = next((style for style in p.get('customStyles', []) if style['id'] == style_id), None)
        if custom:
            inputs.append([custom['name'], custom['image']])
    if kind == 'image':
        keyframe = key_for(s, slot)
        if keyframe is None:
            return fingerprint(['removed', slot])
        inputs.extend([slot, keyframe.get('sketch'), keyframe['image']])
        if keyframe.get('geometryOnly'):
            inputs.append(['geometryOnly', keyframe.get('originalImage') or ''])
            if keyframe.get('preserveSmallObjects') is False:
                inputs.append(['preserveSmallObjects', False])
        if keyframe.get('continuity'):
            inputs.append(keyframe['continuity'])
        if keyframe.get('chosen'):
            inputs.append('chosen')
        if keyframe.get('prompt'):
            inputs.append(['prompt', keyframe['prompt']])
        if keyframe.get('id'):
            inputs.append([keyframe['id'], keyframe.get('at'), keyframe.get('sourceIndex')])
        if keyframe.get('chosen') is False and not keyframe['image']:
            inputs.append('cleared')
    else:
        # Per-key reference images guide still generation.
        def rendered_key(k):
            return {name: value for name, value in k.items()
                    if name not in ('references', 'appearance', 'geometryOnly', 'preserveSmallObjects', 'originalImage')}
        inputs.append({side: rendered_key(s['keys'][side]) for side in (s['keys'] if frame_slots is None else frame_slots)})
        if shot_direction_details:
            inputs.append(shot_directions(s))
        if kind == 'video' and 'middleKeys' in s:
            inputs.append([rendered_key(k) for k in s['middleKeys']])
        if kind == 'video' and (s.get('dialogue') or {}).get('cues'):
            inputs.append(performance_prompt(s, s['seconds'], p.get('visuals', [])))
    return fingerprint(inputs)


def pending_signature(project, scene, slots, *, frame_slots=None, resolution=None, visual_details=False, shot_direction_details=False):
    # The referenced image jobs may change only their assigned output slots.
    keys = {side: {**{k: v for k, v in value.items() if k != 'chosen'}, 'image': ''}
            if side in slots else value for side, value in scene['keys'].items()}
    return signature(project, dict(scene, keys=keys), 'video', frame_slots=frame_slots, resolution=resolution,
                     visual_details=visual_details, shot_direction_details=shot_direction_details)


def storyboard_description(script, slot):
    # Recognize labeled beats, prose cues and timecodes at sentence or clause boundaries.
    opening_label = r'(?:начало|начальный кадр|первый кадр|start|opening(?: frame)?|first frame)\s*[:—–-]'
    closing_label = r'(?:конец|финал|конечный кадр|последний кадр|end|closing(?: frame)?|(?:last|final) frame)\s*[:—–-]'
    middle_label = r'(?:середина|промежуточный кадр|middle(?: frame)?)\s*[:—–-]'
    opening_cue = (
        rf'{opening_label}|(?:с (?:самого )?первого(?: же)? кадра|(?:в|на) первом кадре|в (?:самом )?начале'
        r'|(?:from|in|on) the (?:very )?first frame|at the (?:start|beginning))\b'
    )
    closing_cue = (
        rf'{closing_label}|(?:в финале|(?:в|на) последнем кадре|в (?:самом )?конце (?:сцены|плана)'
        r'|к (?:финалу|последнему кадру|концу (?:сцены|плана))'
        r'|(?:by|at|in|on) the (?:end|(?:very )?(?:last|final) frame))\b'
    )
    later = r'(?:к (?:[а-яё]+|\d+(?:[.,]\d+)?(?:-й)?) секунде|by the \w+ second)\b'
    timestamp = r'(?:\d{1,2}:){1,2}\d{2}(?:[.,]\d+)?|\d+(?:[.,]\d+)?\s*(?:seconds?|sec|s|секунд[аеуы]?|сек|с)\b'
    cue = re.compile(
        r'(?:^|[,;]\s*(?:(?:а|и|потом|затем|and(?: then)?|then)\s+)?)\s*'
        rf'(?:(?P<first>{opening_cue})|(?P<last>{closing_cue})|(?P<later>{later})'
        rf'|(?P<middle>{middle_label})'
        rf'|(?:(?:at|by|на|к)\s+)?[\[(]?(?P<time>{timestamp})(?:\s*[—–-]\s*(?:{timestamp}))?[\])]?)'
        r'\s*[,—–:-]?\s*',
        re.I,
    )
    heading = re.compile(rf'^\s*(?:(?P<first>{opening_label})|(?P<last>{closing_label})|{middle_label})', re.I)
    lines = [line.strip() for line in script.splitlines() if line.strip()]
    heading_slots = {match.lastgroup for line in lines if (match := heading.match(line))}
    if {'first', 'last'} <= heading_slots:
        # Keep all sentences on a labeled line, including text under a standalone heading.
        sections = []
        for line in lines:
            if sections and heading.fullmatch(sections[-1]) and not heading.match(line):
                sections[-1] += ' ' + line
            else:
                sections.append(line)
    else:
        sections = re.split(r'(?<=[.!?])\s+|\n+', script)
    shared, moments, timed = [], {}, []
    for section in sections:
        matches = list(cue.finditer(section))
        common = section[:matches[0].start()] if matches else section
        if common.strip():
            shared.append(common.strip())
        for index, match in enumerate(matches):
            end = matches[index + 1].start() if index + 1 < len(matches) else len(section)
            if not (text := section[match.end():end].strip()):
                continue
            if time := match.group('time'):
                seconds = 0.0
                for number in re.findall(r'\d+(?:[.,]\d+)?', time):
                    seconds = seconds * 60 + float(number.replace(',', '.'))
                timed.append((seconds, text))
            else:
                moments[match.lastgroup] = text
    timed.sort(key=lambda beat: beat[0])
    opening = moments.get('first') or (timed[0][1] if timed and (timed[0][0] == 0 or timed[0][0] < timed[-1][0]) else None)
    closing = moments.get('last') or (timed[-1][1] if timed and timed[-1][0] > 0 else None) or moments.get('later')
    if not opening or not closing:
        return script
    middle = moments.get('middle') or (timed[len(timed) // 2][1] if len(timed) > 2 else None)
    selected = closing if slot == 'last' else opening if slot == 'first' else middle
    if not selected:
        return ' '.join(shared) or script
    return '\n'.join(filter(None, (
        selected.rstrip('.!?') + '.',
        'Continuity context: ' + ' '.join(shared) if shared else '',
    )))


def still_description(script, slot):
    # The shot analysis describes the entire sequence. Keep one beat and the visual setting.
    sections = re.split(r'(?m)^\s*\d+\.\s+([^:\n]{1,70}):[ \t]*', script)
    timed = re.compile(r'\b\d+(?:\.\d+)?\s*(?:s|sec|seconds)\b', re.I)
    descriptions, beats = [], []
    for title, body in zip(sections[1::2], sections[2::2]):
        title = title.lower()
        sentences = re.split(r'(?<=[.!?])\s+|\n+', body.strip())
        if 'timeline' in title or 'overview' in title:
            moments = [sentence for sentence in sentences if timed.search(sentence)]
            if moments and ('timeline' in title or not beats):
                beats = moments
        if any(word in title for word in ('overview', 'composition', 'character', 'environment', 'object', 'light', 'setting')):
            descriptions.extend(sentence for sentence in sentences if not timed.search(sentence))
    if not descriptions and not beats:
        return storyboard_description(script, slot)
    if beats:
        beat = beats[-1] if slot == 'last' else beats[0] if slot == 'first' else beats[len(beats)//2]
        beat = re.sub(r'(?i)\b(?:at|by|from)\s+\d+(?:\.\d+)?\s*(?:seconds|sec|s)\b(?:\s+onward)?[, ]*', '', beat)
        descriptions.insert(0, timed.sub('', beat))
    return ' '.join(descriptions)


def visual_action_text(text, cues, names):
    # With silent or fixed-audio video, keep spoken words separate from the action.
    # They can become a title card in Wan. Keep adjacent action, camera directions
    # and text explicitly visible on props or signs.
    spoken = {cue['text'].strip().rstrip('.!?…') for cue in cues if cue['kind'] == 'speech'}
    cast = dict.fromkeys([*names, 'Реплика', 'Диалог', 'Dialogue', 'Voice-over', 'За кадром'])
    labels = '|'.join(re.escape(name) for name in cast if name)
    quoted = r'(?:«[^»\n]+»|“[^”\n]+”|"[^"\n]+")'
    utterances = [quoted + r'[.!?…]*']
    for words in sorted(filter(None, spoken), key=lambda words: (-len(words), words)):
        utterances.append(re.escape(words) + r'(?:[.!?…]+|(?=[ \t]*$))')
    speech = '|'.join(utterances)
    text = re.sub(rf'(?im)^[ \t]*(?P<speaker>{labels})[ \t]*(?:[—–:]| - )[ \t]*(?:{speech})[ \t]*',
                  lambda m: '' if cues else m['speaker'] + ' speaks. ', text)
    text = re.sub(rf'(?im)^[ \t]*[—–][ \t]+(?:{speech})[ \t]*',
                  '' if cues else 'A person speaks. ', text)
    # Preserve the delivery verb in passages such as "она шепчет «Пора»".
    return re.sub(rf'(?i)(\b(?:говорит|сказал[аи]?|шепчет|кричит|спрашивает|произносит|says?|whispers?|shouts?|asks?))'
                  rf'[ \t]*[:,]?[ \t]*{quoted}', r'\1', text).strip()


def bf16_prompt(project, scene, template, style, seconds, frame_count, end_only, previous, recording):
    # Both text encoders receive a description of the shot. Keep the author's camera
    # and action ahead of conditioning notes, even when a timed recording exists.
    from .voice_picture import visible_line
    audio_only = project.get('workMode') == 'photo-audio'
    visual = '' if audio_only else visual_prompt(scene, seconds, None)
    opening, closing = ('', '') if audio_only else shot_directions(scene)
    if recording or template != RUNPOD_LTX:
        # Sound-design notes address the mixer. These graphs either hold the
        # recording fixed or have no sound branch at all.
        visual = '\n'.join((label + body).strip() for role, label, body in script_fields(visual)
                           if role not in ('music', 'sound'))
    scripted_cues = (scene.get('dialogue') or {}).get('cues', [])
    if recording:
        cues = [dict(text=line['text'], start=line['start'], end=line['end'], kind='speech',
                     character=line['character'], speaker='on' if visible_line(line) else 'off')
                for line in recording['lines']]
        scale = 1
    else:
        cues = scripted_cues
        scale = seconds / scene['seconds']
    visuals = project.get('visuals', [])
    names = {item['id']: item['name'] for item in visuals}
    for item in visuals:
        shared_id = (item.get('sharedFrom') or {}).get('visualId')
        if shared_id:
            names.setdefault(shared_id, item['name'])
    wan = template == RUNPOD_WAN
    if wan or recording:
        action_cues = cues or scripted_cues
        cast = [names.get(cue.get('character'), cue.get('character', '')) for cue in action_cues]
        cast.extend(item['name'] for item in visuals if item.get('kind') == 'Персонаж')
        visual, opening, closing = (visual_action_text(text, action_cues, cast) for text in (visual, opening, closing))
    parts = [visual]
    if not audio_only:
        parts.append(direction_text(scene, 'video', project, include_sound=not recording and not wan))
    if opening:
        parts.append('At the start of the shot: ' + opening)
    if closing:
        parts.append('By the end of the shot: ' + closing)
    if visual or opening or closing:
        parts.append('Show the described on-screen actions as they happen, including the visible change caused by each action. '
                     'Follow the specified framing and timing.')
    if recording and not wan:
        parts.append('The supplied voice recording sets the timing of speech and pauses.')
    for cue in sorted(cues, key=lambda item: item['start']):
        character = cue.get('character', '')
        who = names.get(character, character)
        role = {'on': 'on screen', 'off': 'off screen', 'unknown': ''}[cue['speaker']]
        if wan:
            if cue['speaker'] == 'on':
                action = 'speaks' if cue['kind'] == 'speech' else 'vocalizes'
                parts.append(f"{who or 'The on-screen speaker'} {action} from {cue['start'] * scale:.2f} to {cue['end'] * scale:.2f} seconds.")
            continue
        line = ' '.join(filter(None, (who, role))) or 'Voice'
        words = json.dumps(cue['text'], ensure_ascii=False) if cue['kind'] == 'speech' else 'a vocal sound'
        parts.append(f"{cue['start'] * scale:.2f}–{cue['end'] * scale:.2f}s, {line}: {words}.")
    if not (visual or opening or closing) and recording and template == RUNPOD_LTX:
        if cues and all(cue['speaker'] == 'off' for cue in cues):
            parts.append('The voice is heard off screen.')
        else:
            parts.append('The speaker moves their lips and pauses in time with the recording.' if frame_count
                         else 'A medium shot of a person speaking, with lip movements and pauses matching the recording.')
    if end_only:
        parts.append('The shot ends in the pose and framing of the closing image.')
    elif frame_count == 2:
        parts.append('The movement begins in the first image and arrives at the pose and framing of the last image.')
    elif frame_count == 1:
        parts.append('Use the supplied image as the opening frame.')
    if wan and not re.search(r'(?i)\b(?:cut(?:away|s? to)|jump cut|hard cut|dissolve|склейк\w*|перебивк\w*|склейте|смена плана|монтажный переход)\b',
                             ' '.join((visual, opening, closing))):
        parts.append('One continuous shot follows the action from the supplied framing.')
    if previous:
        continuity = 'The movement continues from the preceding shot.'
        if not wan and not audio_only:
            continuity += ' Prior action: ' + previous['action']
        parts.append(continuity)
    if style:
        parts.append(style.rstrip('. ') + '.')
    if not wan:
        for asset, look in prompt_looks(project, scene):
            label = visual_label(asset.get('kind'), asset['name'], look['name'])
            parts.append(label + '.')
    return '\n'.join(filter(None, parts))


def prompt_text(p, s, kind, style_name=None, seconds=None, model=None, slot=None, style_hint='',
                frame_count=2, end_only=False, previous=None, recording=None, *, model_contract=None,
                h3_reference_prefix=None, source_audio=False, geometry_only=False, warnings=None):
    style = style_text(p.get('customStyles', []), s.get('style') or p.get('style')) if style_name is None else style_name
    scope = 'Apply this style to the entire visible scene.' if geometry_only else 'Apply the treatment to the specified subjects only.'
    art = ('Visual style: ' + style + '. ' + scope) if style else ''
    if style_hint:
        art += ' ' + style_hint
    if kind == 'image':
        instant = 'closing' if slot == 'last' else 'opening' if slot == 'first' else 'intermediate'
        framing = {
            'opening': 'Use the camera position and shot size at the start of the action, before the camera move.',
            'closing': 'Use the camera position and shot size reached at the end of the action and camera move.',
            'intermediate': 'Use the camera position and shot size at the specified intermediate moment.',
        }[instant]
        script = s['script'].strip()
        if s.get('scriptFormat') == 'action':
            script = '\n'.join((label + body).strip() for role, label, body in script_fields(script)
                               if role not in ('sound', 'music'))
        scene = fit_description(still_description(script, slot), 2000, warnings)
        direction = (key_for(s, slot).get('prompt') or '').strip()
        from .frame_review import character_shot
        portrait = ('Use the character pictures for likeness. Render each person once in the actual location, '
                    'with natural skin texture, fine hair, subtle expressions and soft, plausible reflected light. '
                    'Keep faces free of beauty filters, exaggerated outlines and waxy highlights.'
                    if slot == 'first' and character_shot(p, s) else '')
        return '\n'.join(filter(None, (
            f'Render one full-bleed film still at the {instant} instant of the shot. Use a single camera view. '
            'Show only what is visible at this instant. Treat other moments and audio as context. '
            'No split screens, contact sheets, panels, timecodes or captions.',
            'The direction for this frame takes priority over the scene context and reference framing.' if direction else framing,
            'Direction for this frame: ' + direction if direction else '',
            portrait,
            'Scene: ' + scene if scene and scene != direction else '',
            direction_text(s, kind, p, slot=slot),
            art.strip(),
        )))
    if kind == 'video':
        seconds = s['seconds'] if seconds is None else seconds
        contract = model_contract or BY_ID.get(model, {})
        template = contract.get('templateId', model)
        if template in RUNPOD_BF16:
            return bf16_prompt(p, s, template, style, seconds, frame_count, end_only, previous, recording)
        h3 = template in RUNPOD_H3_TEMPLATES
        h3_dialogue = h3 or (template or '').startswith(('minimax:h3@', 'minimax/h3'))
        timed = []
        if recording and recording['lines']:
            from .voice_picture import visible_line
            timed = [dict(kind='speech', text=line['text'], language=line['language'], character=line['character'],
                          start=line['start'], end=line['end'], speaker='on' if visible_line(line) else 'off')
                     for line in recording['lines']]
            speech = performance_prompt(dict(seconds=seconds, dialogue=dict(cues=timed)), seconds, p.get('visuals', []), h3=h3)
            speech = speech.replace('Original dialogue (original language)', 'Recorded dialogue', 1)
            speech += '\nPerform only the timed lines. Keep mouths at rest in the gaps.'
            if any(cue['speaker'] == 'on' for cue in timed):
                speech += ' Keep each on-camera speaking face fully inside the frame through its last syllable.'
            speech += ' Treat other quoted dialogue as silent context.'
        elif recording and h3_dialogue:
            speech = 'Follow the words and pauses in the supplied recording.'
        elif p.get('workMode') in ('photo-prompt', 'photo-video-prompt') and not h3_dialogue:
            speech = ''
        else:
            speech = performance_prompt(s, seconds, p.get('visuals', []), h3=h3)
        header = art.strip() if h3 else f'{art} One continuous full-screen shot. Keep identities consistent as people move and react naturally.'
        if recording and not recording['lines'] and h3_dialogue and not h3:
            header += ' ' + speech
            speech = ''
        if not h3 and not speech and s.get('scriptFormat') != 'action' and re.search(r'["«“「『].+?["»”」』]', s['script']):
            header += ' Keep the mouth of the character delivering each scripted line clearly visible for the entire line.'
        if previous:
            header += (f" Continue directly from the last pose in the preceding shot ({previous['name']}). "
                       "Carry momentum and gaze forward. Background performers respond naturally to the new action. "
                       "Show exits before the closing pose. Follow any scripted stillness. Do not replay earlier action or dialogue.")
            room = max(0, contract.get('promptLimit', 2000) - len(header) - len(speech) - min(600, len(s['script'])) - 80)
            if prior := previous['action'][:room]:
                header += ' Prior visual action for context only: ' + prior + '.'
        if end_only:
            header += ' Finish the shot in the composition and pose of the supplied closing image.'
        if contract.get('referenceFrames') and frame_count:
            header += ' Use @1 for the closing composition' if end_only else ' Use @1 for the opening composition'
            if frame_count > 1:
                header += f' and @{frame_count} for the closing composition'
            if frame_count > 2:
                header += '. Follow the intermediate shot references in chronological order'
            header += '. Maintain continuity of the specified subjects throughout the movement.'
        looks = list(prompt_looks(p, s))
        reference_numbers = {image: i for i, image in enumerate(visual_inputs(p, s), frame_count + 1)} if contract.get('referenceFrames') else {}
        for visual, look in (() if h3_reference_prefix is not None else looks):
            tag = f'@{reference_numbers[look["image"]]} ' if reference_numbers else ''
            label = visual_label(visual.get('kind'), visual.get('name', ''), look.get('name', ''))
            header += f'\n{tag}{label}.'
        if h3_reference_prefix is None and contract.get('visualRefs') and any(visual.get('kind') == 'Персонаж' for visual, _ in looks):
            if any(look.get('costumeOverride') for _, look in looks):
                header += '\nUse each reference for one identity. Follow the assigned clothing changes for this shot.'
            else:
                header += '\nUse different views of each character reference for the identity and wardrobe of one character.'
            header += ' Follow the shot directions for pose, action and setting.'
        if p.get('mode') == 'adapt' and style:
            header += ' Restage the source action and expressions in the target visual style.'
        notes = direction_text(s, kind, p, include_sound=not h3) if p.get('workMode') != 'photo-audio' else ''
        if h3:
            from .voiceover import scene_has_dialogue
            field = 'detailed_description' if h3_reference_prefix is not None else 'integrated_multimodal_description'
            visual = visual_prompt(s, seconds, None)
            if speech or recording:
                cues = timed or (s.get('dialogue') or {}).get('cues', [])
                names = [cue.get('character', '') for cue in cues]
                names.extend(v['name'] for v in p.get('visuals', []) if v.get('kind') == 'Персонаж')
                visual = visual_action_text(visual, cues, names)
            # Keep the author's audible directions in the model's sound fields, including silence.
            sound_lines, music_lines, action_lines = [], [], []
            for role, label, body in script_fields(visual):
                if role == 'sound':
                    if body:
                        sound_lines.append(body)
                elif role == 'music':
                    if body:
                        music_lines.append(body)
                else:
                    action_lines.append((label + body).strip())
            plan = s.get('direction') or {}
            if cue := plan.get('sound', '').strip():
                if cue not in sound_lines:
                    sound_lines.append((f"At {plan['at']:g}s: " if plan.get('at') is not None else '') + cue)
            visual = '\n'.join(action_lines)
            sound = ('Reuse the original synchronized soundtrack from <Audio 1>.' if source_audio else
                     ' '.join(sound_lines) or 'Ambient sounds of the location and sounds made by the visible movements.')
            legacy_dialogue = s.get('scriptFormat') != 'action' and not (s.get('dialogue') or {}).get('cues') and scene_has_dialogue(s)
            if not (speech or recording or legacy_dialogue or source_audio):
                sound += ' The scene plays without spoken words or narration.'
                if not sound_lines and re.search(r'\b(?:scream(?:s|ing|ed)?|shriek(?:s|ing|ed)?|yelp(?:s|ing|ed)?|вскрик\w*|визг\w*|крич\w*|крик\w*)\b', visual, re.I):
                    sound += ' The scripted screams are wordless vocal reactions synchronized to the visible action.'
            prefix = h3_reference_prefix or ''
            if h3_reference_prefix is None and frame_count:
                if end_only or frame_count == 2:
                    alignment = ('<Picture 1> (from [Shot 1])' if end_only else
                                 'Picture 1 (from Shot 1) aligns with the 0.00-second mark of the target video; Picture 2 (from Shot 1)')
                    prefix = (f'How the reference pictures align with the target video — {alignment} aligns with the '
                              f'{seconds:.2f}-second mark of the target video.\n\n')
                else:
                    prefix = 'For the target video, at 0.00 seconds into the target video, <Picture 1> (from [Shot 1]) is fully referenced.\n\n'
            opening = prefix + f'{field}: [Shot 1]' + (' On-screen action: ' if visual else '')
            directions = [] if h3_reference_prefix is not None else timed_directions(s, seconds)
            parts = [notes, header.strip(), *directions, speech, 'overall_soundscape: ' + sound,
                     'non_diegetic_music: ' + (' '.join(music_lines) or 'N/A')]
            suffix = ''.join('\n' + part for part in parts if part)
            return compose_action(opening, visual, suffix, {'promptLimit': 6000, **contract}, warnings)
        action_label = 'On-screen action: ' if s.get('scriptFormat') == 'action' else 'Shot description: '
        if not s['script'].strip():
            action_label = ''
        visual = visual_prompt(s, seconds, None)
        if not contract.get('referenceImageRoles') and p.get('workMode') != 'photo-audio':
            for instruction in timed_directions(s, seconds):
                header += '\n' + instruction
        prefix = '\n'.join(filter(None, (header, notes)))
        if visual:
            prefix += '\n' + action_label
        return compose_action(prefix, visual, '\n' + speech if speech else '', contract, warnings)
    return s['script'].strip()[:2000] or 'Quiet room tone and subtle location ambience.'


def plan_spec(p, s, kind, model, slot=None, seconds=None, mode='frames', *, model_contract=None):
    frames = s['frames']
    if s.get('storyboard') and s.get('source'):
        frames = [f for f in frames if f.get('origin')]
    def edge(which):
        value = key_for(s, which)
        if which not in ('first','last') or value.get('chosen') is True or (value.get('chosen') is False and not value['image']):
            return value.get('sketch') or value['image']
        sample = ''
        if frames:
            endpoint = frames[0 if which == 'first' else -1]
            for frame in reversed(frames):
                if frame['at'] == endpoint['at'] and frame.get('origin') == 'sketch':
                    return frame['image']
            sample = endpoint['image']
        return value.get('sketch') or sample or s.get('sketch') or value['image']
    start = edge(slot) if kind == 'image' else (s['keys']['first']['image'] or edge('first'))
    end = '' if kind == 'image' else (s['keys']['last']['image'] or edge('last'))
    if kind == 'video':
        start, end = selected_key(s, 'first'), selected_key(s, 'last')
    selection = {}
    if kind == 'image':
        frame = key_for(s, slot)
        if frame.get('originalImage'):
            selection['originalImage'] = frame['originalImage']
        if frame.get('geometryOnly'):
            start = frame.get('originalImage') or start
            selection['geometryOnly'] = True
            selection['preserveSmallObjects'] = frame.get('preserveSmallObjects', True)
    contract = model_contract or BY_ID.get(model, {})
    capacity = contract.get('maxImages', 2)
    if kind == 'video' and 'middleKeys' in s and capacity and not (mode == 'voice' and capacity == 1):
        images = picked_images(s)
        selection['frameImages'] = images
        if not (len(images) == 1 and end and not start):
            start, end = (images[0] if images else ''), (images[-1] if len(images) > 1 else '')
    script = s['script']
    if slot:
        script = '\n'.join(filter(None, (script.strip(), (key_for(s, slot).get('prompt') or '').strip())))
    seconds = seconds if seconds is not None else s['seconds']
    if kind == 'video':
        references, timed = video_reference_inputs(p, s, contract, seconds)
        if timed is not None:
            selection['timedReferences'] = timed
            selection['sceneReferenceLabels'] = {r['image']: r['label'] for r in s.get('frameReferences', []) if r['target'] == 'scene'}
    else:
        references = visual_inputs(p, s, slot) if kind == 'image' else [look['image'] for _, look in bound_looks(p, s)]
        if selection.get('geometryOnly'):
            references = [image for image in references if image != start]
    return dict(kind=kind, model=model, resolution=p['resolution'], seconds=seconds,
                slot=slot, start=start, end=end, script=script,
                style=s['style'] or p['style'] or 'photorealism', refs=references, **selection,
                selection=s['takeId'], inputMode=mode)


def reference_marker(marker, role, index):
    if marker == 'at':
        return f'@{role}{index}'
    if marker == 'kling':
        return f'<<<{role.lower()}_{index}>>>'
    if marker == 'path':
        return f'reference{role}s.{index - 1}'
    if marker == 'angle':
        return f'<{"Picture" if role == "Image" else role} {index}>'
    if marker == 'vidu':
        return f'@{index}'
    return f'{role} {index}'


def reference_image_directions(project, scene, references, frames, has_opening, anchors):
    directions = []
    if 'first' in anchors:
        directions.append('Open on the supplied first frame and keep continuity with its framing and setting.')
    for number, at in enumerate(frames, 1):
        if number == 1 and has_opening and 'first' not in anchors:
            directions.append("Use Image 1 for the opening composition and the subjects' starting poses.")
        else:
            directions.append(f'Use Image {number} for the shot composition at {at:g}s.')
    if 'middle' in anchors:
        directions.append(f"Match the supplied middle frame at {anchors['middle']:g}s.")
    if 'last' in anchors:
        directions.append('End on the supplied closing frame.')
    has_location = False
    for visual, look in prompt_looks(project, scene):
        if look['image'] not in references:
            continue
        index = len(frames) + references.index(look['image']) + 1
        name = visual['name']
        if visual['kind'] == 'Фон':
            has_location = True
            directions.append(f'Use Image {index} for the location and background of {name}.')
        elif visual['kind'] == 'Персонаж':
            trait = 'identity and hair' if look.get('costumeOverride') else 'identity and wardrobe'
            directions.append(f'Use Image {index} for the {trait} of {name}.')
        else:
            directions.append(f'Use Image {index} for the appearance of {name}.')
    if has_location and 'first' not in anchors:
        directions.append('Keep the specified location throughout the shot unless the scene explicitly changes it. '
                          'Use any opening composition reference for framing and poses, and the location reference for the background.')
    directions.append('When the scene allows it, give silent listeners natural shifts in gaze and posture while their mouths remain at rest.')
    return ' '.join(directions)


def h3_keyframes(scene, seconds, awaiting, *, snap=False):
    keys = scene['keys']
    middle = sorted(scene.get('middleKeys', []), key=lambda frame: frame['at'])
    frames = [(0, keys['first'], selected_key(scene, 'first'), awaiting.get('first')),
              *((frame['at'], frame, frame['image'], None) for frame in middle),
              (seconds, keys['last'], selected_key(scene, 'last'), awaiting.get('last'))]
    images, directions = [], []
    positions = set()
    last_frame = (round(seconds * 24) if snap else math.ceil(seconds * 24)) - 1
    for at, frame, image, job in frames:
        if not (image or job):
            if direction := frame.get('prompt', '').strip():
                directions.append(f'At {at:g}s: {direction}')
            continue
        if not 0 <= at <= seconds:
            raise HTTPException(400, f'Опорный кадр на {at:g} с выходит за длительность дубля.')
        position = min(last_frame, round(at * 24))
        if position in positions:
            raise HTTPException(400, f'Два опорных кадра попали на одну позицию около {at:g} с. Разнесите их по времени.')
        positions.add(position)
        images.append(dict(at=at, **({'fromJob': job} if job else {'media': ref(image)})))
        direction = frame.get('prompt', '').strip()
        appearance = frame.get('appearance', {})
        if appearance.get('continuityStyle') and appearance.get('image') == image and 'continuityTracks' in appearance:
            from .route_frames import track_direction
            direction = ' '.join(filter(None, (direction, track_direction(appearance['continuityTracks']))))
        event = frame.get('continuity', {}).get('event')
        if event == 'pan_start':
            images[-1]['event'] = event
            direction += (' The picture at this instant is the start of the turn. Keep this view and its foreground '
                          'objects visible until this instant. Continue the turn along the source at its original pace.')
        elif event == 'detail':
            direction += (' Keep the small visible moving figure at the same screen position, scale and orientation '
                          'until it leaves the view in the original clip.')
        elif event == 'camera_view':
            direction += (' Match the camera heading, field of view and distance shown in this picture at this instant. '
                          'Keep the visible landmarks in the same screen positions and continue the source camera movement.')
        if direction:
            directions.append(f'At {at:g}s: {direction.strip()}')
    return images, directions


def h3_keyframe_pictures(guides, references):
    # Add Guide fixes pixels in time. H3's text encoder only sees ref_images.
    # Give the encoder the same composition without displacing an author's reference.
    slots = {image: index for index, image in enumerate(references, 1)}
    pictures = []
    for index, guide in enumerate(guides):
        source = key(guide['media']) if 'media' in guide else ('fromJob', guide['fromJob'])
        if source not in slots and len(slots) >= 9:
            continue
        picture = slots.setdefault(source, len(slots) + 1)
        pictures.append(dict(guide=index, picture=picture))
    return pictures


def h3_reference_setup(looks, references, guides, pictures, *, labels, style_sample, audio, video=False, video_audio=False,
                       source_motion=False, scheme_motion=False):
    definitions, retention = [], []
    traits = {'Персонаж': 'identity, anatomy, face and wardrobe throughout the scripted action',
              'Фон': 'physical layout and landmarks of the scripted location across viewpoints',
              'Реквизит': 'shape, materials and appearance of the prop as it moves'}
    if video:
        traits['Персонаж'] = 'facial identity and hair; follow the edit directions for wardrobe and movement'
    roles = {image: [] for image in references}
    exact_appearance = set()
    for asset, look in looks:
        if look['image'] in roles:
            label = visual_label(asset['kind'], asset['name'], look['name'])
            features = ('facial identity and hair only, use the specified new clothing' if look.get('costumeOverride')
                        else traits.get(asset['kind'], 'appearance within the scripted action'))
            roles[look['image']].append((label, features))
            if asset['kind'] in ('Персонаж', 'Реквизит') and not look.get('costumeOverride'):
                exact_appearance.add(look['image'])
    if style_sample in roles:
        roles[style_sample].append(('visual style', 'palette, lighting and rendering'))
        exact_appearance.add(style_sample)
    subjects = []
    for number, (image, uses) in enumerate(roles.items(), 1):
        if not uses:
            uses = [(labels.get(image) or 'scene detail', 'appearance of the indicated detail within the shot')]
        subject = f'<Subject {number}>'
        subjects.append(subject)
        label = ' and '.join(name for name, _ in uses)
        features = ' and '.join(feature for _, feature in uses)
        definitions.append(f'{subject} is {label} from <Picture {number}>.')
        relationship = 'fully_preserved' if image in exact_appearance else 'partially_preserved'
        retention.append(f'{subject} (appears in [Shot 1]): {relationship} - {features}.')
    for item in pictures:
        at = guides[item['guide']]['at']
        picture = f"<Picture {item['picture']}>"
        definitions.append(f'{picture} gives the shot composition at {at:g}s.')
        retention.append(f'{picture} ([Shot 1] at {at:g}s): fully_preserved - framing and spatial arrangement at this instant.')
    if video:
        definitions.append('<Video 1> is a silent 3D staging guide for the whole shot.' if scheme_motion else '<Video 1> is the original clip to edit.')
        retained = ('preserve camera trajectory, action timing, layout, and visible cast. Match each moving subject’s '
                    'apparent size at every stage of the approach or retreat'
                    if source_motion or scheme_motion else 'keep the original framing, timing, lighting and people outside the requested edit')
        retention.append(f'<Video 1>: partially_preserved - {retained}.')
    if audio or video_audio:
        definitions.append('<Audio 1> is the synchronized soundtrack of <Video 1>.' if video_audio else
                           '<Audio 1> is the recorded performance on the scene timeline.')
        retention.append('<Audio 1>: fully_copy - preserve the original timing and pauses.')
    if not definitions:
        return ''
    tasks = [name for name, present in (('video editing', video), ('keyframe completion', guides),
                                        ('reference generation', subjects), ('audio reuse', audio or video_audio)) if present]
    summary = 'Edit <Video 1> as directed' if video else 'Stage the scripted action'
    if scheme_motion:
        summary = 'Render the staged action of <Video 1> in the target visual style'
    if subjects:
        summary += ' using the assigned features of ' + ', '.join(subjects)
    return '\n'.join(('subject_definitions:', *definitions, 'summary: [' + ' + '.join(tasks) + '] ' + summary + '.',
                      'retention_analysis:', *retention, ''))


def native_request(p, s, spec, style_name=None, awaiting=(), *, speech=None, video_reference=None, video_audio=False,
                   model_contract=None, warnings=None):
    from .video_preflight import clip_input

    kind = spec['kind']
    looks = list(prompt_looks(p, s)) if kind in ('image', 'video') else []
    geometry_source = spec['start'] if kind == 'image' and spec.get('geometryOnly') else ''
    if geometry_source:
        looks = [(visual, look) for visual, look in looks if look['image'] != geometry_source]
    model = model_contract or BY_ID.get(spec['model'], {})
    reference_mode = spec.get('inputMode') == 'reference'
    template = model.get('templateId', spec['model'])
    guided_h3 = (kind == 'video' and template in RUNPOD_H3_TEMPLATES and
                 (reference_mode or spec.get('inputMode') == 'frames' and
                  ('routeSeconds' in spec or model.get('visualRefs') and spec['refs']
                   or any(k['image'] for k in s.get('middleKeys', [])))))
    source_motion = bool(guided_h3 and spec.get('continuityMotion'))
    scheme_motion = bool(guided_h3 and spec.get('motionGuideView'))
    h3_edit = bool(guided_h3 and video_reference and (reference_mode or source_motion))
    keys = [spec['start'], *spec['refs']]
    key_count = 0
    if kind == 'video':
        keys = [image for side, image in [('first', spec['start']), ('last', spec['end'])]
                if image or side in awaiting][:model.get('maxImages', 2)]
        key_count = len(keys)
    supports_visuals = model.get('visualRefs')
    if kind == 'video' and model.get('provider') == 'fal':
        # Frame and avatar payloads expose individual keyframes. Only edits and
        # reference endpoints with an image array can carry additional files.
        supports_visuals = supports_visuals and (spec.get('inputMode') == 'video' or reference_mode and
                                                 (model.get('referenceFields') or ('',))[0].endswith('_urls'))
    references = list(spec['refs']) if supports_visuals else []
    # H3 can dissolve between the location in a cast photo and the actual shot.
    # Keep the photo for the still renderer. Reuse the likeness in the reviewed
    # composition instead of conditioning the video a second time on the old set.
    if guided_h3 and not h3_edit and references and (opening_image := selected_key(s, 'first')):
        from .frame_review import character_shot, current_review
        appearance = s['keys']['first'].get('appearance', {})
        if (appearance.get('image') == opening_image and character_shot(p, s)
                and current_review(p, s, 'first', opening_image)):
            cast = {look['image'] for actor, look in looks if actor['kind'] == 'Персонаж'}
            explicit = {look['image'] for actor, look in looks if actor['kind'] != 'Персонаж'}
            explicit.update(frame_references(s))
            explicit.update(item['image'] for item in spec.get('timedReferences', []))
            embedded = cast.intersection(appearance.get('refs', [])) - explicit
            references = [image for image in references if image not in embedded]
    if 'frameImages' in spec:
        keys = spec['frameImages']
        key_count = len(keys)
        if model['provider'] == 'runware' and len(keys) > model['maxImages']:
            if model['maxImages'] == 1:
                intermediate, keys = keys[1:], keys[:1]
            else:
                intermediate, keys = keys[1:-1], [keys[0], keys[-1]]
            references = [*intermediate, *references]
    if kind == 'image':
        keys = list(dict.fromkeys(keys))
    images = [dict(media=ref(k)) for k in keys if k]
    visuals = [dict(media=ref(k)) for k in references]
    has_opening = bool(spec['start'] or 'first' in awaiting)
    describe_roles = reference_mode and supports_visuals and model.get('referenceImageRoles')
    anchors = {}
    reference_frames = key_count
    if describe_roles:
        guides, directions = h3_keyframes(s, spec['seconds'], dict(awaiting))
        images = [{k: v for k, v in guide.items() if k != 'at'} for guide in guides]
        key_count = len(guides)
        has_opening = bool(guides and guides[0]['at'] == 0)
        # Keep a visual reference for the hosted reference endpoint. Its pinned
        # frames have their own fields and are outside the Image N numbering.
        if model.get('referenceOpeningField') and guides:
            other_visual = bool(references or video_reference)
            if has_opening and (other_visual or key_count > 1):
                anchors['first'] = 0
            if guides[-1]['at'] == spec['seconds'] and (other_visual or key_count - len(anchors) > 1):
                anchors['last'] = spec['seconds']
            if (other_visual and len(anchors) == 2 and key_count == 3
                    and spec['resolution'] in ('480p', '768p')):
                anchors['middle'] = guides[1]['at']
        frame_times = [guide['at'] for guide in guides if guide['at'] not in anchors.values()]
        reference_frames = len(frame_times)
    hint = ''
    motion = None
    if spec.get('motionReference'):
        motion = motion_tail(p, s) if kind == 'video' and model.get('motionReference') and spec.get('inputMode') == 'frames' else None
        if not motion:
            raise HTTPException(409, 'Для движения нужен выбранный предыдущий дубль от трёх секунд с общим ключевым кадром.')
        hint = ('The reference video shows the immediately preceding three seconds. Continue its body motion, '
                'eyelines and camera velocity from its final instant into the new shot. Do not repeat the clip.')
    if kind == 'image':
        roles = []
        if spec.get('geometryOnly'):
            if not spec['start']:
                raise HTTPException(400, 'Для карты глубины нужен исходный кадр.')
            roles.append('Image 1 is a relative depth map: light surfaces are near the camera and dark surfaces are far. '
                         'Preserve its viewpoint, perspective, silhouettes and spatial layout. Render new materials, '
                         'textures, colors and lighting throughout the scene, including walls, floor and ceiling.')
            if spec.get('preserveSmallObjects'):
                roles.append('The map includes local silhouette and relief cues for small scene subjects. '
                             'Keep their number, positions, scale, pose and occlusion, even in the distance. '
                             'Render each as a physical subject in the selected style with its own materials and '
                             'contact with the surroundings. Omit interface graphics and on-screen overlays.')
            else:
                roles.append('The grayscale values indicate distance only.')
        elif spec['start']:
            roles.append('Use Image 1 to maintain visual continuity. Use its composition and poses only where they '
                         'fit the requested framing and action at this instant.')
        for visual, look in looks:
            index = images.index(dict(media=ref(look['image']))) + 1
            label = visual_label(visual.get('kind'), visual.get('name', ''), look.get('name', ''))
            roles.append(f'Image {index}: {label}.')
        hint = ' '.join(filter(None, [*roles, hint]))
    chosen = [image for image in frame_references(s, spec.get('slot')) if image != geometry_source]
    h3_prefix = None
    if guided_h3:
        visible_seconds = spec.get('routeSeconds', spec['seconds'])
        images, directions = h3_keyframes(s, visible_seconds, dict(awaiting), snap='routeSeconds' in spec)
        key_count = len(images)
        pictures = h3_keyframe_pictures(images, references)
        if images or references or speech or video_reference:
            labels = {r['image']: r['label'] for r in [*s.get('frameReferences', []), *spec.get('timedReferences', [])]}
            h3_prefix = h3_reference_setup(looks, references, images, pictures, labels=labels,
                                           style_sample=style_image(p, spec.get('style')), audio=reference_mode and speech,
                                           video=h3_edit, video_audio=video_audio, source_motion=source_motion, scheme_motion=scheme_motion)
        if len(images) == 1:
            hint += f" Match the supplied composition at {images[0]['at']:g}s. Follow the scripted action and reactions around that instant."
        elif images:
            times = ', '.join(f"{item['at']:g}s" for item in images)
            hint += (f' Use the supplied shot compositions at {times}. These are successive instants in the same scene. '
                     'Interpolate the camera and action in a single full-screen view with solid, distinct characters. '
                     'Keep the background clear of faces from earlier framings.')
        if images and images[0]['at'] == 0:
            opening = next((item for item in pictures if item['guide'] == 0), None)
            anchor = f"<Picture {opening['picture']}>" if opening else 'the opening keyframe'
            hint += (f' Establish the camera and spatial layout from {anchor}. Keep landmarks in their established '
                     'positions. For a scripted entrance or exit, show the subject crossing the named opening in one motion.')
            from .frame_review import character_shot
            if character_shot(p, s):
                hint += (f' Keep the light, natural skin texture and fine facial details of {anchor} throughout the shot. '
                         'Use the character references for identity. Keep expressions subtle and avoid skin smoothing or sharpened contours.')
        if scheme_motion:
            hint += (' Use <Video 1> for camera trajectory, staging, contact, occlusion and the timing of physical actions. '
                     'Replace every proxy surface, line and mannequin. Use the timed artwork and assigned images for '
                     'faces, costumes, materials, light and palette throughout the shot.')
        elif source_motion:
            hint += (' Follow the continuous camera path from <Video 1> at every instant, including quick turns and '
                     'reveals and when each subject enters, leaves or is occluded. Keep every doorway, stair and '
                     'landmark in its original position and return to the same surfaces on the way back. '
                     'Re-render the whole clip with the materials, lighting and appearances from the timed pictures. '
                     'Replace the original textures and remove all overlays. Maintain movement between guide times.')
        elif h3_edit:
            hint += ' Follow the original action, camera motion and cuts in <Video 1>. Apply only the specified edit.'
        else:
            hint += ' Follow the action continuously until a scripted cut. Frame the subjects within the ongoing scene.'
        if references:
            subjects = ', '.join(f'<Subject {i}>' for i in range(1, len(references) + 1))
            hint += f' Use {subjects} for their defined features as poses and viewpoints change.'
        for item in spec.get('timedReferences', []):
            at = item['at']
            if not 0 <= at <= spec['seconds']:
                raise HTTPException(400, f'Референс на {at:g} с выходит за длительность дубля.')
            index = references.index(item['image']) + 1
            hint += f' At {at:g}s use <Subject {index}> as an appearance reference for this moment ({item["label"]}).'
        if reference_mode and speech:
            hint += (' Use <Audio 1> in fully_copy mode, on the original timeline from 0s with its pauses. '
                     'Give the recorded articulation only to the named on-camera speaker of each line. '
                     'During each on-camera line, frame its speaker front-facing or in three-quarter view with an unobstructed mouth large enough to read. '
                     'Keep other characters silent. For off-screen lines no visible mouth articulates the recording.')
        if directions and h3_prefix is not None:
            hint += '\n' + '\n'.join(directions)
    elif describe_roles:
        for item in s.get('frameReferences', []):
            if item['target'] == 'scene':
                number = reference_frames + references.index(item['image']) + 1
                hint += f' Use Image {number} for {item["label"]} throughout this shot.'
        for item in spec.get('timedReferences', []):
            at = item['at']
            if not 0 <= at <= spec['seconds']:
                raise HTTPException(400, f'Референс на {at:g} с выходит за длительность дубля.')
            number = reference_frames + references.index(item['image']) + 1
            hint += f' At {at:g}s use Image {number} for {item["label"]}.'
        if directions:
            hint += '\n' + '\n'.join(directions)
    elif chosen and (kind == 'image' or kind == 'video' and supports_visuals):
        if kind == 'image':
            tags = [str(images.index(dict(media=ref(image))) + 1) for image in chosen]
        else:
            tags = ['@' + str(key_count + references.index(image) + 1) if model.get('referenceFrames')
                    else str(references.index(image) + 1) for image in chosen]
        role = 'image' if kind == 'image' else 'appearance reference'
        hint += (f" Use {role}{'s' if len(tags) > 1 else ''} {', '.join(tags)} from this project for the appearance of "
                 'recurring people, the location and props. Follow the staging and action specified for this shot.')
    end_only = (kind == 'video' and (spec.get('inputMode') == 'frames' or reference_mode and model.get('fixedReferenceAudio')) and key_count == 1 and
                not (spec['start'] or 'first' in awaiting) and bool(spec['end'] or 'last' in awaiting))
    previous = (preceding_action(p, s) if kind == 'video' and spec.get('inputMode') == 'frames' and
                spec['start'] and spec['start'] == selected_key(s, 'first') else None)
    work_mode = p.get('workMode') if kind == 'video' else None
    if reference_mode and not guided_h3 and (marker := model.get('referenceMarker')):
        if describe_roles:
            hint += ' ' + reference_image_directions(p, s, references, frame_times, has_opening, anchors)
        elif key_count or references:
            hint += f' Use {reference_marker(marker, "Image", 1)} as the first appearance reference.'
        if video_reference:
            hint += f' Use {reference_marker(marker, "Video", 1)} as a reference for motion and framing.'
        if speech and marker != 'vidu':
            hint += f' Use {reference_marker(marker, "Audio", 1)} as the audio reference.'
    def appearance_marker(image):
        index = references.index(image) + 1
        if guided_h3:
            return f'<Subject {index}>'
        if model.get('referenceFrames'):
            return f'@{key_count + index}'
        if reference_mode:
            return reference_marker(model.get('referenceMarker'), 'Image', reference_frames + index)
        if model.get('provider') == 'fal' and spec.get('inputMode') == 'video':
            return f'@Image{key_count + index}'
        if model.get('sourceImages') == 'referenceImages':
            return f'Image {key_count + index}'
        return f'appearance reference {index}'

    if kind == 'video' and references and not (guided_h3 or describe_roles or model.get('referenceFrames')):
        for visual, look in looks:
            if look['image'] in references:
                label = visual_label(visual.get('kind'), visual['name'], look['name'])
                hint += f' Use {appearance_marker(look["image"])} for {label}.'
    if (kind == 'image' or references) and any(visual['kind'] == 'Фон' for visual, _ in looks):
        hint += (' Use the location references for the spatial layout. Keep the relative positions of visible landmarks '
                 'consistent as the subjects or camera move. Follow the shot directions for framing.')
    if (sample := style_image(p, spec.get('style'))) and sample != geometry_source:
        if kind == 'image':
            hint += ' ' + style_image_direction(f'Image {images.index(dict(media=ref(sample))) + 1}')
        elif kind == 'video' and sample in references:
            hint += ' ' + style_image_direction(appearance_marker(sample))
    if model.get('noPrompt'):
        prompt = ''
    elif work_mode == 'photo-audio' and not model.get('fixedReferenceAudio'):
        chosen_style = s.get('style') or p.get('style')
        style = style_text(p.get('customStyles', []), chosen_style) if chosen_style else ''
        prompt = f'Visual style: {style}.' if style else ''
    else:
        prompt = prompt_text(p, s, kind, style_name, spec['seconds'], spec['model'], spec.get('slot'), hint,
                             key_count, end_only, previous, speech, model_contract=model,
                             h3_reference_prefix=h3_prefix, source_audio=video_audio, geometry_only=spec.get('geometryOnly', False),
                             warnings=warnings)
    request = dict(model=spec['model'], prompt=prompt, images=images,
                   resolution=spec['resolution'], durationMs=max(1, round(spec['seconds'] * 1000)), mode='frames-to-video')
    if 'routeSeconds' in spec and guided_h3:
        request['visibleDurationMs'] = round(max(1, round(visible_seconds * 24)) * 1000 / 24)
    if source_motion:
        request['continuityMotion'] = True
    if kind == 'image' and spec.get('geometryOnly'):
        request['geometrySource'] = ref(spec['start'])
        request['preserveSmallObjects'] = spec.get('preserveSmallObjects', False)
        if request['preserveSmallObjects']:
            request['smallObjectImageLimit'] = model.get('maxImages') or 16
            request['objectOverview'] = True
    if kind in ('image', 'video'):
        request['aspectRatio'] = p.get('aspectRatio', '16:9')
    if work_mode:
        request['workMode'] = work_mode
        if 'audio' in work_mode:
            request['timelineSound'] = True
    if kind == 'video':
        if end_only:
            request['endOnly'] = True
        if motion:
            request['motionSource'] = motion
        if spec.get('inputMode') == 'frames' and not key_count and not (model.get('referenceFrames') and visuals):
            request['mode'] = 'text-to-video'
        if model.get('visualRefs'):
            # Appearance references keep their own role when frame jobs are resolved later.
            request['visualReferences'] = visuals
        if speech:
            request['minSpeechMs'] = round(speech['seconds'] * 1000)
            if spec.get('inputMode') == 'voice':
                request.update(mode='audio-to-video', speechAudio=speech['audio'])
        if reference_mode or guided_h3:
            text_only = (not (key_count or visuals or speech or video_reference)
                         and accepts_text_without_frames(model, 'reference'))
            request['mode'] = 'text-to-video' if text_only else 'reference-to-video'
            if guided_h3:
                request['timedKeyframes'] = True
                if pictures:
                    request['keyframePictures'] = pictures
            if 'first' in anchors:
                request['anchorOpening'] = True
            if 'last' in anchors:
                request['anchorClosing'] = True
            if 'middle' in anchors:
                request['middleFrameTime'] = anchors['middle']
            if reference_mode and speech:
                request.update(referenceAudio=speech['audio'])
                if not model.get('referenceAudioSetsMinimum'):
                    request.pop('minSpeechMs', None)
            if video_reference:
                request['referenceVideo'] = video_reference
                if video_audio:
                    request['referenceVideoAudio'] = True
    if kind == 'video' and spec.get('inputMode') in ('video','audio'):
        if not (video_reference or s.get('source')):
            raise HTTPException(400, 'У сцены нет исходного отрывка.')
        audio = spec['inputMode'] == 'audio'
        if audio and (s.get('dialogue') or {}).get('status') == 'no_audio':
            raise HTTPException(400, 'У исходного отрывка нет звуковой дорожки.')
        request.update(mode='audio-to-video' if audio else 'video-to-video',
                       source=video_reference or clip_input(s['source']))
    if kind == 'video' and 'audio' in spec:
        request['audio'] = spec['audio']
    original_sound = h3_edit and s.get('source') and video_reference == clip_input(s['source'])
    if guided_h3 and reference_mode and (speech or original_sound):
        request['audio'] = False
    if kind == 'audio':
        request.update(audioRole='effects', images=[])
    return request


def with_opening_frame(request, image):
    reference = dict(media=ref(image))
    if reference['media'] == request.get('geometrySource'):
        return request
    images = list(request.get('images', []))
    if reference not in images:
        images.append(reference)
    number = images.index(reference) + 1
    guidance = (f'Image {number} is the opening frame of this shot. Use it as the appearance reference for recurring '
                'people and animals. Keep facial features, animal breed, coat, markings, props and lighting consistent '
                'unless the scene or frame direction calls for a change. Use the closing frame directions for camera angle, '
                'framing, poses and action.')
    return dict(request, images=images, prompt=request['prompt'] + '\n' + guidance)


def image_reference_matches(scene, job, history):
    selected = selected_key(scene, 'first')
    if job.get('referenceJob'):
        first = next((j for j in history if j['id'] == job['referenceJob']), {})
        return first.get('status') == 'done' and selected == first.get('output')
    if not job.get('firstReference') or selected == job['firstReference']:
        return True
    # In an independent pair the old first image is a fixed visual reference. Its
    # concurrent regeneration can finish first, while a manual replacement still wins.
    baseline = job.get('firstReferenceSignature')
    return bool(baseline and any(
        other.get('projectId') == job['projectId'] and other.get('sceneId') == job['sceneId']
        and other['kind'] == 'image' and other['spec'].get('slot') == 'first'
        and other.get('status') == 'done' and other.get('output') == selected
        and other.get('inputSignature') == baseline and other.get('appliedAt', 0) >= job['createdAt']
        for other in history))


def apply_result(w, job, result):
    p = next((v for v in w['projects'] if v['id'] == job['projectId']), None)
    kind = job['kind']
    if kind == 'motion':
        from .motion_guide import apply
        return apply(p, job, result['motionRecords'])
    if kind == 'continuity':
        plan = result['continuityPlan']
        job.update(continuityPlan=plan, analysis=dict(planCount=len(plan['scenes']), frameCount=plan['sampleCount'],
                                                     method='OpenCV'))
        return
    if job.get('spec', {}).get('audioRole') == 'film-music':
        from .film_music import apply
        return apply(p, job, result)
    if target := job.get('folderSoundTarget'):
        from .folder_content import folder_for
        job.update(output=key(result['sound']['media']), duration=result['sound']['durationMs'] / 1000)
        folder = folder_for(w, target['folderId'])
        sound = next((item for item in (folder or {}).get('content', {}).get('sounds', [])
                      if item['id'] == target['soundId']), None)
        if sound is None or any(sound.get(field) != target.get(field) for field in ('url', 'description', 'role', 'seconds')):
            job['status'] = 'stale'
            return
        sound['url'] = job['output']
        job['appliedAt'] = now()
        return
    if target := job.get('lookTarget'):
        image = key(result['image'])
        job.update(output=image, poster=image)
        visual = next((v for v in p['visuals'] if v['id'] == target['visualId']), None) if p else None
        scene = next((s for s in p['scenes'] if s['id'] == target['sceneId']), None) if p else None
        baseline = target.get('expected', target)
        if (not p or (target['visualId'] and (not visual or visual['name'] != baseline['name'] or visual['kind'] != baseline['kind']))
                or (target['sceneId'] and not scene)
                or ((scene or {}).get('style') or p['style'] or 'photorealism') != job['spec']['style']):
            job['status'] = 'stale'
            return
        description = job['spec'].get('script', '')
        if replace_id := target.get('replaceLookId'):
            look = next((v for v in visual['looks'] if v['id'] == replace_id), None)
            if (not look or any(look.get(key) != baseline['look'].get(key) for key in ('id', 'name', 'image', 'description'))
                    or (scene and scene['bindings'].get(visual['id']) != replace_id)):
                job['status'] = 'stale'
                return
            renamed = visual['name'] != target['name'] or visual['kind'] != target['kind']
            visual.update(name=target['name'], kind=target['kind'])
            look.update(name=target['look'], image=image, description=description)
            if 'context' in target:
                look['context'] = target['context']
            for bound in p['scenes']:
                binding = bound['bindings'].get(visual['id'])
                if binding and (binding == replace_id or renamed):
                    bound['revision'] += 1
            job['appliedAt'] = now()
            return
        if not visual:
            visual = dict(id=job['id'], kind=target['kind'], name=target['name'], looks=[])
            p['visuals'].append(visual)
        visual['looks'].append(dict(id=job['id'], name=target['look'], image=image, description=description,
                                   **({'context': target['context']} if 'context' in target else {})))
        if scene and scene['bindings'].get(visual['id']) == target['binding']:
            scene['bindings'][visual['id']] = job['id']
            scene['revision'] += 1
        job['appliedAt'] = now()
        return
    if kind == 'export':
        exported = result['export']
        if 'file' in exported:
            job['output'] = key(exported['file'])
        else:
            job.update(output=key(exported['video']), poster=key(exported['poster']), duration=exported['durationMs'] / 1000)
            if exported.get('review'):
                job['review'] = exported['review']
        return
    if kind == 'voice-sample':
        from .folder_content import save_voice_trial
        job.update(output=result['voiceSample'], duration=result['duration'])
        if 'actualCost' in result:
            job['actualCost'] = result['actualCost']
        save_voice_trial(w, p, job)
        return
    if kind == 'analyze':
        job.update(analysis=result['analysis'])
        if p:
            p['scenes'].extend(result['scenes'])
            job['appliedAt'] = now()
        else:
            job['status'] = 'stale'
        return
    if kind == 'transcribe':
        targets = {t['id']:t for t in job['request']['targets']}
        applied = 0
        for s in p['scenes'] if p else []:
            target, clip = targets.get(s['id']), s.get('source') or {}
            if (target and clip.get('url') == job['speechSource'] and clip.get('start') == target['start']
                    and clip.get('duration') == target['duration'] and fingerprint(s.get('dialogue')) == target['previous']):
                dialogue = result['updates'][s['id']]
                if dialogue != s.get('dialogue'):
                    s['dialogue'] = dialogue
                    s['revision'] += 1
                applied += 1
        job['analysis'] = dict(result['analysis'], planCount=applied)
        if applied:
            job['appliedAt'] = now()
        else:
            job['status'] = 'stale'
        return
    s = next((v for v in p['scenes'] if v['id'] == job['sceneId']), None) if p else None
    if kind == 'voiceover':
        from .voiceover import apply_voice
        previous = job['request'].get('previousTrack')
        old_recording = (s or {}).get('voiceover') or {}
        old_offset = (s or {}).get('mix', {}).get('voice', {}).get('offset', 0)
        apply_voice(p, s, job, result)
        if job['status'] == 'done' and not job.get('pendingVoice'):
            job['appliedAt'] = now()
            if (previous and job.get('output') and job['output'] != previous
                    and not any(j.get('output') == previous and j['projectId'] == p['id'] and j.get('sceneId') == s['id']
                                and j['kind'] == 'voiceover' and not j.get('audioVersionDeletedAt') for j in w['jobs'])):
                saved = old_recording if old_recording.get('track') == previous else {}
                at = job.get('time', now()) - 1
                return dict(id=uid(), kind='voiceover', projectId=p['id'], sceneId=s['id'], revision=s['revision'],
                            status='done', phase='done', time=at, createdAt=at, finishedAt=at, updatedAt=at,
                            name=s['name'] + ' · исходная речь', spec=dict(job['spec'], model='Исходная запись'),
                            request={}, output=previous, duration=saved.get('seconds', job['spec']['seconds']),
                            audioOffset=old_offset, recording=saved)
        return
    spec = job['spec']
    slot = spec.get('slot')
    voice_sync = kind == 'video' and spec.get('voiceSync')
    pending_voice = audio_version = None
    if voice_sync:
        from .voice_sync import sync_inputs
        if reason := result.get('syncSkipped'):
            job['progress'] = reason
            if reason == 'Нет реплик в кадре для синхронизации.':
                job['phase'] = 'skipped'
            else:
                job.update(status='stale', phase='skipped')
            return
        request = job['request']
        fresh = (s and s['takeId'] == spec.get('selection', s['takeId']) and
                 s.get('audioReset', 0) == request.get('audioReset', 0) and
                 fingerprint(sync_inputs(s, soundtrack=request.get('soundtrack', False))) == job['inputSignature'])
        if fresh and request.get('usePendingVoice'):
            from .voiceover import voice_inputs_match
            pending_voice = next((v for v in w['jobs'] if v['id'] == request.get('voiceJob')), None)
            fresh = pending_voice and pending_voice.get('pendingVoice') and voice_inputs_match(p, s, pending_voice)
    elif kind == 'audio' and job['request'].get('soundtrack'):
        from .soundtrack import ambience_inputs_match
        fresh = s and ambience_inputs_match(p, s, job['inputSignature'])
    else:
        fresh = s and signature(p, s, kind, slot, frame_slots=job.get('frameSlots'),
                                resolution=spec['resolution'] if 'frameSlots' in job else None,
                                visual_details=job.get('includesVisualDetails', False),
                                shot_direction_details=job.get('includesShotDirections', False)) == job['inputSignature']
    if fresh and not timed_references_match(s, spec):
        fresh = False
    if fresh and job.get('request', {}).get('motionSource'):
        fresh = motion_tail(p, s) == job['request']['motionSource']
    if fresh and job.get('voiceSignature'):
        from .video_preflight import voice_snapshot
        fresh = voice_snapshot(p, s) == job['voiceSignature']
    if fresh and (expected := job.get('generationInputSignature') or job.get('originInputSignature')):
        from .video_preflight import generation_input_snapshot
        request = job['request']
        fresh = generation_input_snapshot(p, s, request.get('workMode', 'photo-audio'),
                                          with_origin=not request.get('timelineSound'),
                                          use_audio=request.get('useAudioReference')) == expected
    if kind == 'image':
        job.update(output=key(result['image']), poster=key(result['image']))
        if fresh and slot == 'last':
            fresh = image_reference_matches(s, job, w['jobs'])
        if fresh:
            keyframe = key_for(s, slot)
            if slot.startswith('middle:') and not keyframe.get('id'):
                keyframe['id'] = slot[len('middle:'):]
            keyframe.pop('sourceIndex', None)
            if spec.get('start') and not keyframe.get('originalImage'):
                keyframe['originalImage'] = spec.get('originalImage') or spec['start']
            keyframe.update(image=job['output'], chosen=True)
            keyframe.pop('review', None)
            keyframe.pop('appearance', None)
            appearance = frame_appearance(job)
            if continuity_style := spec.get('continuityStyle'):
                appearance['continuityStyle'] = continuity_style
                if 'continuityTracks' in job:
                    appearance['continuityTracks'] = job['continuityTracks']
            if appearance['refs'] or appearance['style'] not in ('', 'model-default') or continuity_style:
                keyframe['appearance'] = dict(image=job['output'], **appearance)
            s['revision'] += 1
    elif kind == 'video':
        data = result['take']
        take = dict(id=job['id'], url=key(data['video']), poster=key(data['poster']), duration=data['durationMs']/1000,
                    start=0, model=spec['model'])
        if data.get('review'):
            take['review'] = data['review']
            job['review'] = data['review']
        if spec.get('reshoot'):
            take.update(reshootResolution=spec['resolution'], reshootRevision=job['revision'])
        if voice_sync:
            request = job['request']
            aligned_audio = result.get('syncVoice')
            take['syncedVoice'] = aligned_audio['track'] if aligned_audio else request['track']
            if data.get('syncChecked'):
                take['syncChecked'] = True
                job['progress'] = 'Проверенный дубль готов'
            if data.get('pictureRetimed'):
                take['pictureRetimed'] = True
            if 'parentVersion' in request:
                take.update(parentTakeId=request['take']['id'], parentVersion=request['parentVersion'])
        if 'hasAudio' in data:
            take['hasAudio'] = data['hasAudio']
        model_params = job.get('modelProfile', {}).get('params', {})
        speech_audio = job['request'].get('speechAudio')
        if model_params.get('fixedReferenceAudio'):
            speech_audio = job['request'].get('referenceAudio') or speech_audio
        if speech_audio:
            take.update(syncedVoice=key(speech_audio.get('audio') or speech_audio['video']), audioDriven=True)
        job.update(output=take['url'], poster=take['poster'], duration=take['duration'])
        if s:
            takes = s['takes']
            for i, existing in enumerate(takes):
                if existing['id'] == take['id']:
                    takes[i] = dict(take, version=existing.get('version', i + 1))
                    break
            else:
                if s.get('takeLocked') and s.get('takeId'):
                    job['progress'] = 'Новый дубль сохранён. Утверждённый остался в монтаже.'
                elif voice_sync:
                    if fresh:
                        if pending_voice:
                            from .voiceover import install_voice
                            install_voice(s, pending_voice['request'], pending_voice['pendingVoice'])
                        if aligned_audio:
                            from .voice_sync import install_synced_audio
                            audio_version = install_synced_audio(s, job, aligned_audio)
                        s['takeId'] = take['id']
                        s.pop('previewTakeId', None)
                        job['progress'] = 'Синхронизированный дубль в монтаже'
                elif s['takeId'] == (spec.get('selection') or ''):
                    if fresh:
                        s['takeId'] = take['id']
                        s.pop('previewTakeId', None)
                        if take.get('hasAudio') and not take.get('syncedVoice'):
                            s.pop('muteTake', None)
                    else:
                        s['previewTakeId'] = take['id']
                versions = (v.get('version', i + 1) for i, v in enumerate(takes))
                take['version'] = max(s.get('lastTakeVersion', 0), max(versions, default=0)) + 1
                takes.append(take)
    elif kind == 'audio':
        data = result['sound']
        job.update(output=key(data['media']), duration=data['durationMs']/1000)
        fresh = fresh and s.get('audioReset', 0) == job.get('audioReset', 0)
        role = 'music' if spec.get('audioRole') == 'music' else 'ambience'
        fresh = fresh and s['mix'][role].get('url') == job.get('previousAudio', '')
        if fresh:
            layer = s['mix'][role]
            if job['request'].get('soundtrack'):
                if not layer['url'] and role == 'music' and layer['gain'] == .35:
                    layer['gain'] = .78
                elif not layer['url'] and layer['gain'] == .55 and not spec.get('audioRole'):
                    layer['gain'] = .3
                take = job['request'].get('replaceTakeAudio')
                if take and s['takeId'] == take['id'] and s.get('muteTake', False) == take['muted']:
                    s['muteTake'] = True
            layer.update(url=job['output'], offset=0, name='Музыка сцены' if role == 'music' else 'Атмосфера сцены')
    if not fresh:
        job['status'] = 'stale'
    else:
        job['appliedAt'] = now()
    return audio_version
