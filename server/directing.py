"""Author's notes and optional finishing settings. All defaults preserve legacy projects."""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError


class Intent(BaseModel):
    """The full story is for the assistant. Only persistent visual rules reach individual shots."""
    model_config = ConfigDict(extra='forbid', strict=True)
    story: str = Field('', max_length=1800, description='Dramatic premise and payoff. For the assistant only, never copied to a generation prompt.')
    preserve: str = Field('', max_length=480, description='Visible constants that apply throughout the film.')
    avoid: str = Field('', max_length=480, description='Visual exclusions that apply throughout the film.')


class Direction(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    purpose: str = Field('', max_length=480)
    visible: str = Field('', max_length=480, description='Who or what is visible and who stays outside the frame.')
    avoid: str = Field('', max_length=480)
    costumes: dict[str, Annotated[str, Field(max_length=240)]] = Field(default_factory=dict, max_length=48,
        description='Override clothing for this shot by bound character ID (assetKey in wizard). Preserve facial identity.')
    gaze: str = Field('', max_length=480)
    action: str = Field('', max_length=480)
    camera: str = Field('', max_length=480)
    beat: str = Field('', max_length=480)
    at: float | None = Field(None, ge=0, le=86400)
    cut: str = Field('', max_length=480)
    continuity: str = Field('', max_length=480)
    sound: str = Field('', max_length=480)


class Finish(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False, strict=True)
    duck: bool = False
    normalize: bool = False
    subtitles: bool = False
    burnSubtitles: bool = False
    grade: Literal['neutral', 'warm', 'cool', 'contrast'] = 'neutral'
    ambience: str = Field('', max_length=256)
    roomGain: float = Field(.18, ge=0, le=1)


def validate_directing(project):
    try:
        Intent.model_validate(project.get('intent', {}))
        Finish.model_validate(project.get('finish', {}))
        for scene in project['scenes']:
            if 'direction' in scene:
                Direction.model_validate(scene['direction'], strict=True)
            if not isinstance(scene.get('takeLocked', False), bool) or (scene.get('takeLocked') and not any(
                    take.get('id') == scene.get('takeId') for take in scene.get('takes', []))):
                raise ValueError('Выберите дубль для утверждения.')
            if scene.get('acoustics', 'dry') not in ('dry', 'room', 'street', 'phone', 'auto'):
                raise ValueError('Проверьте акустику сцены.')
            for key in ('voiceShift', 'effectsShift'):
                if type(scene.get(key, 0)) not in (int, float) or not -10 <= scene.get(key, 0) <= 10:
                    raise ValueError('Сдвиг звука должен быть в пределах 10 секунд.')
            if not isinstance(scene.get('title', ''), str) or len(scene.get('title', '')) > 180:
                raise ValueError('Сократите титр до 180 символов.')
    except ValidationError as error:
        raise ValueError('Проверьте параметры постановки и выпуска фильма.') from error


def visual_intent(project):
    intent = project.get('intent') or {}
    return {k: intent[k].strip() for k in ('preserve', 'avoid') if intent.get(k, '').strip()}


def direction_text(scene, kind, project=None, *, include_sound=True, slot=None):
    plan = scene.get('direction') or {}
    rules = visual_intent(project or {})
    parts = []
    if 'preserve' in rules:
        parts.append('Maintain throughout the film: ' + rules['preserve'])
    if 'avoid' in rules:
        parts.append('Exclude throughout the film: ' + rules['avoid'])
    labels = dict(visible='In frame and off screen', purpose='Emotional intent', gaze='Eyeline and focus',
                  action='Action', camera='Framing and camera', continuity='Maintain continuity', avoid='Exclude from this shot')
    if kind == 'video':
        labels.update(beat=f"Beat at {plan['at']:g}s" if plan.get('at') is not None else 'Beat', cut='End pose for cut')
        if include_sound:
            labels['sound'] = 'Sound cue'
    elif slot == 'last':
        labels['cut'] = 'Closing pose'
    parts.extend(f'{label}: {plan[key].strip()}' for key, label in labels.items() if plan.get(key, '').strip())
    return '\n'.join(['Director notes (never display as text):', *parts]) if parts else ''


def voice_filters(scene):
    mode = scene.get('acoustics')
    if mode == 'auto':
        text = (' '.join([scene.get('script', ''), (scene.get('direction') or {}).get('sound', '')])).lower()
        mode = next((key for key, hints in (
            ('phone', ('домофон', 'по телефону', 'из трубки', 'intercom', 'on the phone')),
            ('street', ('улиц', 'экст.', 'нат.', 'набережн', 'ext.', 'outdoor')),
            ('room', ('инт.', 'комнат', 'квартир', 'подъезд', 'int.', 'indoors')),
        ) if any(word in text for word in hints)), 'dry')
    return {'phone': ['highpass=f=340', 'lowpass=f=3300', 'acompressor=threshold=0.12:ratio=3:makeup=1.45'],
            'street': ['highpass=f=105', 'equalizer=f=2700:t=q:w=1.2:g=1.5'],
            'room': ['highpass=f=75', 'aecho=0.95:0.95:23|42:0.09|0.05']}.get(mode, [])


def finish_cuts(project, cuts):
    """Follow the frame clock of the entire film, including in single-scene previews."""
    finish = project.get('finish', {})
    bed = next((s['mix'].get('ambience') for s in project['scenes'] if s['id'] == finish.get('ambience')), None)
    offset = 0
    result = []
    for scene, take, frames in cuts:
        if finish:
            scene = dict(scene, _duck=finish.get('duck', False))
            if bed and bed.get('url'):
                layer = dict(bed, offset=bed.get('offset', 0) + offset / 24, gain=finish.get('roomGain', .18), muted=False)
                scene['_room'] = layer
        result.append((scene, take, frames))
        offset += frames
    return result


def grade_filters(project):
    return {'warm': ['colorbalance=rm=0.035:bm=-0.035:pl=1'],
            'cool': ['colorbalance=rm=-0.03:bm=0.035:pl=1'],
            'contrast': ['eq=contrast=1.06:saturation=1.08:brightness=-0.01']}.get(project.get('finish', {}).get('grade'), [])


def mastering(project):
    return ['-af', 'loudnorm=I=-16:LRA=9:TP=-1.5,aresample=48000'] if project.get('finish', {}).get('normalize') else []
