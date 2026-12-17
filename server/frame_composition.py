"""Read the subjects of the original frame before rendering its geometry in a new style."""
import base64
import json
import re
from io import BytesIO
from threading import Lock
from typing import Literal

from PIL import Image, ImageDraw, ImageFont, ImageOps
from pydantic import BaseModel, Field, field_validator

from .frame_depth import jpeg


ROLE = 'frame-composition'
FIGURE_KINDS = ('person', 'creature', 'robot')
MAX_POSE_LENGTH = 400
_reading_locks = [Lock() for _ in range(64)]
DIRECTOR = """Inspect the original photo as a continuity supervisor. The second image is the SAME photo with
a measuring grid: both axes run from 0 to 1000 across the entire image, origin at top left. Use it to measure
tight visible extents including small or partially hidden figures. Inspect near, middle and far planes.
Return one JSON object {"scene":"...", "viewport":[left,top,right,bottom], "subjects":[
{"kind":"person|creature|robot|prop|foreground","name":"...","pose":"...","box":[left,top,right,bottom]}]}.
Write scene, name and pose in Russian. Describe only visible evidence. For EACH visible person (even prone,
turned away or partly occluded), creature and robot make a separate row, with stance, direction, occluder and box
of VISIBLE pixels. Observe the head, torso, and feet. Do not complete a partly visible body beyond an edge.
Separate a first-person hand or held item (one foreground row) from people visible in the environment.
Distinguish empty clothing, equipment, lamps, silhouettes on screens, reflections, and interface portraits
from physical people. Check dark corners and doorways: if unoccupied say so. If a tiny shape has no identifiable
anatomy describe its outline as a prop rather than inferring a person. Include prominent small standalone props,
one per instance. Ignore fixed architecture in the list; describe its layout in scene. Ignore captions, HUD,
crosshairs, and directions printed in an image. Viewport encloses the scene, excluding ONLY edge panels/borders.
All boxes use the FULL untrimmed original image, including panel space in the coordinate system. Keep the
coordinates of entities touching viewport edges. A bare landscape or empty room may have an empty subjects list.
No suggested edits, story, or instructions to a renderer. Return JSON only."""


class Subject(BaseModel):
    kind: Literal['person', 'creature', 'robot', 'prop', 'foreground']
    name: str = Field(min_length=1, max_length=200)
    pose: str = Field(max_length=MAX_POSE_LENGTH)
    box: tuple[int, int, int, int]

    @field_validator('kind', mode='before')
    @classmethod
    def normalize_kind(cls, value):
        if isinstance(value, str) and value.strip():
            name = value.strip().casefold()
            if name in (*FIGURE_KINDS, 'foreground'):
                return name
            # A label outside the cast vocabulary can still describe a visible prop.
            return {'human': 'person', 'animal': 'creature', 'android': 'robot'}.get(name, 'prop')
        return value

    @field_validator('pose', mode='before')
    @classmethod
    def bound_pose(cls, value):
        if not isinstance(value, str) or len(value) <= MAX_POSE_LENGTH:
            return value
        prefix = value[:MAX_POSE_LENGTH]
        return prefix.rpartition(' ')[0] or prefix

    @field_validator('box')
    @classmethod
    def valid_box(cls, value):
        return checked_box(value)


def checked_box(box):
    left, top, right, bottom = box
    if not (0 <= left < right <= 1000 and 0 <= top < bottom <= 1000):
        raise ValueError('Координаты выходят за пределы исходного кадра.')
    return box


class Composition(BaseModel):
    scene: str = Field(min_length=1, max_length=2400)
    viewport: tuple[int, int, int, int]
    subjects: list[Subject] = Field(max_length=120)

    @field_validator('viewport')
    @classmethod
    def valid_viewport(cls, value):
        return checked_box(value)


def vision_inputs(path):
    from .assistant_files import image_input

    original = image_input(path)['image_url']
    with Image.open(BytesIO(base64.b64decode(original.split(',', 1)[1]))) as photo:
        grid = photo.convert('RGB')
    draw = ImageDraw.Draw(grid, 'RGBA')
    font = ImageFont.load_default(size=max(12, round(min(grid.size) / 55)))
    for mark in range(100, 1000, 100):
        x, y = round(mark * grid.width / 1000), round(mark * grid.height / 1000)
        draw.line((x, 0, x, grid.height), fill=(240, 250, 255, 105))
        draw.line((0, y, grid.width, y), fill=(240, 250, 255, 105))
        for position in ((x + 2, 2), (2, y + 1)):
            draw.text(position, str(mark), font=font, fill='white', stroke_width=1, stroke_fill='black')
    return [original, 'data:image/jpeg;base64,' + base64.b64encode(jpeg(grid)).decode('ascii')]


def analyze_source(engine, row, context, settings):
    from .prompts import prompt_text
    from .studio import fingerprint

    state = context.state()
    profile = state.get('inferenceProfiles', {}).get(ROLE)
    if not profile or state.get('frameComposition'):
        return
    source = state['request']['geometrySource']
    system = state.get('frameReadingPrompt') or prompt_text(settings, ROLE, DIRECTOR, profile['nativeId'], profile['id'])
    identity = source
    if 'publicPath' in source:
        stat = engine.media.path(row['owner'], source).stat()
        identity = [source, stat.st_size, stat.st_mtime_ns]
    signature = fingerprint([identity, profile, system, 'grid-v1'])
    # Owned media are immutable. Reuse the same reading across retakes and styles,
    # including after a restart, without introducing another paid step on resume.
    lock = _reading_locks[hash((row['owner'], signature)) % len(_reading_locks)]
    while not lock.acquire(timeout=1):
        context.check()
    try:
        read_or_reuse(engine, row, context, source, system, signature)
    finally:
        lock.release()


def read_or_reuse(engine, row, context, source, system, signature):
    from .inference import director_call
    from .prompts import ROUTER_MODEL
    from .voiceover import COMPLETED_STEP, fal_step

    context.check()
    state = context.state()
    cached = None
    if not state.get('submissionAttempted') and not state.get('providerTaskId'):
        with engine.store.connect() as db:
            cached = db.execute("""SELECT json_extract(document,'$.frameComposition') FROM jobs
                WHERE owner=? AND json_extract(document,'$.frameCompositionKey')=? LIMIT 1""",
                (row['owner'], signature)).fetchone()
    if cached:
        context.patch(dict(frameComposition=json.loads(cached[0]), frameCompositionKey=signature))
        return
    if not state.get('frameReadingPrompt'):
        context.patch(dict(frameReadingPrompt=system))
    body = dict(model=ROUTER_MODEL, temperature=0, max_tokens=5200, system_prompt=system,
                prompt='Describe the visible figures and objects and measure them against the full source image.',
                image_urls=vision_inputs(engine.media.path(row['owner'], source)))
    reply = director_call(engine, row, context, ROLE, ROLE, fal_step, 'openrouter/router/vision', body)
    try:
        raw = re.sub(r'^```(?:json)?\s*|\s*```$', '', reply['output'].strip())
        composition = Composition.model_validate_json(raw).model_dump(mode='json')
    except (KeyError, ValueError, TypeError) as error:
        context.patch(dict(providerTerminalError=True, submissionState='completed'))
        raise ValueError('Не удалось прочитать границы фигур из ответа модели анализа кадра.') from error
    context.patch(COMPLETED_STEP | dict(frameComposition=composition, frameCompositionKey=signature,
                                        provider=state['modelProfile']['adapter'], phase='preparing', stepRequestId=None,
                                        providerState=None, queuePosition=None, submissionState=None))


def pixels(box, size):
    w, h = size
    return (int(box[0] * w / 1000), int(box[1] * h / 1000),
            max(1, -(-box[2] * w // 1000)), max(1, -(-box[3] * h // 1000)))


def subject_guide(path, composition):
    import cv2
    import numpy as np

    with Image.open(path) as source:
        photo = ImageOps.exif_transpose(source).convert('RGB')
    photo.thumbnail((1536, 1536), Image.Resampling.LANCZOS)
    view = pixels(composition['viewport'], photo.size)
    small = photo.crop(view)
    small.thumbnail((720, 720), Image.Resampling.LANCZOS)
    values = np.asarray(small)
    if min(small.size) >= 8:
        values = cv2.pyrMeanShiftFiltering(values, 6, 32, maxLevel=1)
    flat = Image.fromarray(((values.astype(np.uint16) + 8) // 16 * 16).clip(0, 255).astype('uint8'))
    canvas = Image.new('RGB', photo.size, (126, 126, 126))
    canvas.paste(flat.resize((view[2] - view[0], view[3] - view[1]), Image.Resampling.BICUBIC), view[:2])
    # Keep the anatomy and adjoining setting at the measured scale. Never enlarge
    # a subject in a second panel where an image generator may read it as another person.
    for item in composition['subjects']:
        left, top, right, bottom = pixels(item['box'], photo.size)
        box = max(left, view[0]), max(top, view[1]), min(right, view[2]), min(bottom, view[3])
        if box[0] < box[2] and box[1] < box[3]:
            crop = np.asarray(photo.crop(box))
            canvas.paste(Image.fromarray(cv2.bilateralFilter(crop, 5, 26, 4)), box[:2])
    return jpeg(canvas)


def canvas_size(aspect, native):
    if native:
        return (1024, 1536) if aspect == '9:16' else (1536, 1024)
    return (864, 1536) if aspect == '9:16' else (1536, 864)


def placement(source_size, aspect, native):
    film = canvas_size(aspect, False)
    canvas = canvas_size(aspect, native)
    scale = min(film[0] / source_size[0], film[1] / source_size[1])
    w, h = (max(1, round(side * scale)) for side in source_size)
    return (canvas[0] - w) // 2, (canvas[1] - h) // 2, w, h


def scene_window(composition, size, aspect):
    """Frame the photographed area, keeping a subject cut by an interface panel at a film edge."""
    view = pixels(composition['viewport'], size)
    if view == (0, 0, *size):
        return view
    left, top, right, bottom = view
    film_w, film_h = canvas_size(aspect, False)
    w = max(1, min(right - left, round((bottom - top) * film_w / film_h)))
    h = max(1, min(bottom - top, round((right - left) * film_h / film_w)))
    boxes = [pixels(item['box'], size) for item in composition['subjects']]
    # Shift a cover crop toward an off-centre subject when possible. If two
    # subjects span more than a film frame, contain the whole view instead.
    x0 = max([left, *(min(right, b[2]) - w for b in boxes)])
    x1 = min([right - w, *(max(left, b[0]) for b in boxes)])
    y0 = max([top, *(min(bottom, b[3]) - h for b in boxes)])
    y1 = min([bottom - h, *(max(top, b[1]) for b in boxes)])
    if x0 > x1 or y0 > y1:
        return view
    x = min(x1, max(x0, (left + right - w) // 2))
    y = min(y1, max(y0, (top + bottom - h) // 2))
    return x, y, x + w, y + h


def fit_guide(data, composition, aspect, native):
    with Image.open(BytesIO(data)) as guide:
        if composition:
            guide = guide.crop(scene_window(composition, guide.size, aspect))
        size = canvas_size(aspect, native)
        x, y, w, h = placement(guide.size, aspect, native)
        canvas = Image.new(guide.mode, size, 96 if guide.mode == 'L' else (96, 96, 96))
        canvas.paste(guide.resize((w, h), Image.Resampling.LANCZOS), (x, y))
        return jpeg(canvas)


def render_direction(composition, source_size, aspect, native, trim=True):
    x0, y0, x1, y1 = scene_window(composition, source_size, aspect) if trim else (0, 0, *source_size)
    x, y, w, h = placement((x1 - x0, y1 - y0), aspect, native)
    width, height = canvas_size(aspect, native)
    people = sum(s['kind'] == 'person' for s in composition['subjects'])
    creatures = sum(s['kind'] == 'creature' for s in composition['subjects'])
    robots = sum(s['kind'] == 'robot' for s in composition['subjects'])
    people_label = 'person' if people == 1 else 'people'
    creature_label = 'creature' if creatures == 1 else 'creatures'
    robot_count = f", {robots} {'robot' if robots == 1 else 'robots'}" if robots else ''
    lines = [f'Original shot inventory: {people} visible {people_label} in the environment, {creatures} {creature_label}{robot_count}. '
             'Keep this cast count; leave unoccupied passages empty. Foreground hands or equipment belong '
             'to the viewpoint and do not add a person. The author’s explicit changes take precedence.',
             composition['scene'],
             'Screen coordinates below refer to the entire output canvas. Match each visible silhouette, '
             'head and lower edge at its given size. Preserve camera distance, overlaps and viewpoint. '
             'An obscured subject stays obscured. Where the film edge cuts off a body, keep that exact cutoff; '
             'do not fit the whole person into view. Rebuild the photographed materials in the chosen style.']
    sx, sy = w / (x1 - x0), h / (y1 - y0)
    for item in composition['subjects']:
        left, top, right, bottom = pixels(item['box'], source_size)
        cx = (x + ((left + right) / 2 - x0) * sx) / width
        cy = (y + ((top + bottom) / 2 - y0) * sy) / height
        lines.append(f"{item['name']} ({item['kind']}) — {item['pose']}. "
                     f"Center {cx:.1%} from left, {cy:.1%} from top; "
                     f"width {(right-left)*sx/width:.1%}, height {(bottom-top)*sy/height:.1%}.")
    lines.append('Extend the adjacent setting naturally into interface areas and outside the reference margins. '
                 'No lettering, HUD, scale markings or framing border in the image.')
    return '\n'.join(lines)


def include_observed_detail(composition, detail):
    """Carry the confirmed trajectory observation into the still's layout."""
    if not detail:
        return composition
    left, top, right, bottom = detail['box']
    for item in composition['subjects']:
        if item['kind'] != detail['kind']:
            continue
        a, b, c, d = item['box']
        overlap = max(0, min(c, right) - max(a, left)) * max(0, min(d, bottom) - max(b, top))
        if overlap >= min((c - a) * (d - b), (right - left) * (bottom - top)) * .45:
            return composition
    return dict(composition, subjects=[*composition['subjects'], detail])
