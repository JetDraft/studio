"""Shared assembly rules for a shot. Diagnostics stay out of the provider payload."""
import re

from fastapi import HTTPException

from .directing import visual_intent


def fit_description(text, budget, warnings, non_ascii=None):
    """Reserve both ends of an overlong action, preferably at a sentence boundary."""
    if not text:
        return ''
    # Integer units keep the mixed Latin / non-ASCII limit exact for Kling.
    latin, other = non_ascii or (1, 1)
    length = len(text)
    if length * max(latin, other) <= budget:
        return text
    size = sum(latin if c.isascii() else other for c in text)
    if size <= budget:
        return text

    def take(seq, space):
        count = 0
        for c in seq:
            space -= latin if c.isascii() else other
            if space < 0:
                break
            count += 1
        return count

    space = budget - 2 * latin
    left = take(text, space * 2 // 3)
    right = length - take(reversed(text), space - space * 2 // 3)
    if not left or right == length:
        raise HTTPException(400, 'Для действия не осталось места в запросе. Сократите постановку или разделите план.')
    # Use sentence breaks near the cut, then word boundaries. Keep both ends.
    breaks = (re.compile(r'(?<=[.!?。！？])\s+'), re.compile(r'\s+'))
    for boundary in breaks:
        head = list(boundary.finditer(text, max(1, left - 100), left + 1))
        if head:
            left = head[-1].start()
            break
    for boundary in breaks:
        tail = boundary.search(text, right - 1, min(length - 1, right + 100))
        if tail:
            right = tail.end()
            break
    if warnings is not None:
        warnings.append('Описание не поместилось целиком. Проверьте начало и конец в запросе. '
                        'Важное событие из середины вынесите в «Ключевой момент».')
    return text[:left].rstrip() + '\n\n' + text[right:].lstrip()


def compose_action(before, action, after, model, warnings):
    """Only the narrative may be shortened. Preserve timed lines, identities and author constraints."""
    limit = model.get('promptLimit')
    if not limit:
        return before + fit_description(action, 2000, warnings) + after
    reserve = model.get('promptReserve', 0)
    ratio = None
    available = limit - reserve - len(before) - len(after)
    if non_ascii := model.get('nonAsciiLimit'):
        ratio = non_ascii, limit
        available = available * non_ascii - (limit - non_ascii) * sum(not c.isascii() for c in before + after)
    if available < 0:
        raise HTTPException(400, f'Реплики, постановка и референсы превышают лимит модели в {limit} знаков. Разделите сцену на планы.')
    return before + fit_description(action, available, warnings, ratio) + after


def check_delivery(project, scene, model, request, speech):
    """Warn about missing inputs. Never infer a cast from a passing mention in prose."""
    from .voice_picture import visible_line
    warnings = []
    plan = scene.get('direction') or {}
    no_text = project.get('workMode') == 'photo-audio' or model.get('noPrompt') or model.get('provider') == 'local'
    if no_text and (scene.get('script', '').strip() or plan or visual_intent(project)):
        warnings.append('В этом режиме модель не получает описание действия. Задайте постановку в ключевом кадре '
                        'или выберите режим с промптом.')
    seconds = request.get('visibleDurationMs', request['durationMs']) / 1000
    if plan.get('at') is not None and plan['at'] >= seconds and (plan.get('sound') or plan.get('beat')):
        warnings.append(f'Акцент на {plan["at"]:g} с выходит за пределы дубля ({seconds:g} с). Уточните время постановки.')
    lines = (speech or {}).get('lines') or (scene.get('dialogue') or {}).get('cues', [])
    speakers = {c['character'] for c in lines if c.get('character') and c.get('speaker', 'on') == 'on' and visible_line(c)}
    missing = []
    for actor in project.get('visuals', []):
        if actor.get('kind') != 'Персонаж':
            continue
        identifiers = {actor['id'], actor['name'], (actor.get('sharedFrom') or {}).get('visualId')}
        look = scene.get('bindings', {}).get(actor['id'])
        if any(v['id'] == look and v.get('image') for v in actor['looks']):
            continue
        if plan.get('costumes', {}).get(actor['id']) or identifiers & speakers:
            missing.append(actor['name'])
    if missing:
        warnings.append('Без отдельного образа — ' + ', '.join(missing) +
                        '. Если героя нет на ключевом кадре, назначьте его в «Референсах».')
    if plan.get('sound') and request.get('audio') is False:
        warnings.append('Звук модели выключен. Для звукового акцента подготовьте дорожку «Эффекты».')
    return warnings
