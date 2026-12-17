"""Typography for optional baked-in captions. Uses only the project timeline and local FFmpeg."""
import re
from pathlib import Path
from textwrap import wrap


def _stamp(seconds):
    h, rem = divmod(round(seconds * 100), 360000)
    m, rem = divmod(rem, 6000)
    s, cs = divmod(rem, 100)
    return f'{h}:{m:02}:{s:02}.{cs:02}'


def _cards(text, limit):
    # Never let text from a cue introduce ASS commands or a new event.
    text = ' '.join(text.split()).translate(str.maketrans({'{': '(', '}': ')', '\\': '／'}))
    if not text:
        return []
    lines = wrap(text, width=limit, break_on_hyphens=False)
    result = []
    while lines:
        count = 1 if len(lines) == 1 or (len(lines) > 2 and re.search(r'[.!?…]$', lines[0])) else 2
        chunk = ' '.join(lines[:count])
        if count == 2 and len(chunk.split()) > 1:
            breaks = [i for i, c in enumerate(chunk) if c == ' ' and max(i, len(chunk) - 1 - i) <= limit]
            if breaks:
                at = min(breaks, key=lambda i: abs(len(chunk) - 2 * i))
                result.append(chunk[:at] + r'\N' + chunk[at + 1:])
            else:
                result.append(r'\N'.join(lines[:count]))
        else:
            result.append(r'\N'.join(lines[:count]))
        lines = lines[count:]
    return result


def burn_script(project, durations, width, height):
    # Use actual frame dimensions. Leave space for feed controls below the text.
    portrait = height > width
    size = max(14, round(min(width * .061, height * .067)))
    border = max(1, round(size * .066, 1))
    margin = round(width * (.108 if portrait else .07))
    bottom = round(height * (.19 if portrait else .09))
    limit = max(12, int((width - 2 * margin) / (.60 * size)))
    events = []

    def add(start, end, text):
        if end <= start:
            return
        cards = _cards(text, limit)
        weight = sum(map(len, cards))
        pos = 0
        for card in cards:
            a = _stamp(start + (end - start) * pos / weight)
            pos += len(card)
            b = _stamp(start + (end - start) * pos / weight)
            if a != b:
                events.append(f'Dialogue: 0,{a},{b},Default,,0,0,0,,{card}\n')

    offset = 0
    for scene, length in zip(project['scenes'], durations):
        shift = scene.get('voiceShift', 0)
        cues = (scene.get('dialogue') or {}).get('cues') or (scene.get('voiceover') or {}).get('lines') or []
        cues = sorted((c for c in cues if c.get('text')), key=lambda c: c['start'])
        if title := scene.get('title', '').strip():
            room = min(length, 3, cues[0]['start'] + shift if cues else length)
            if room >= .5:
                add(offset, offset + room, title)
        for cue in cues:
            start, end = max(0, cue['start'] + shift), min(length, cue['end'] + shift)
            add(offset + start, offset + end, cue['text'])
        offset += length
    if not events:
        return ''
    return f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
ScaledBorderAndShadow: yes
WrapStyle: 0
[V4+ Styles]
Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding
Style: Default,Arial,{size},&H00FFFFFF,&H00FFFFFF,&H1812161C,&H70000000,-1,0,0,0,100,100,0,0,1,{border},{border/2},2,{margin},{margin},{bottom},1
[Events]
Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text
""" + ''.join(events)


def caption_filter(path):
    # Two levels of FFmpeg escaping: the filter option and the filtergraph.
    value = Path(path).resolve().as_posix().replace("'", "\\'").replace(':', r'\:')
    return 'ass=filename=' + re.sub(r"([\\'\[\];, ])", r"\\\1", value)
