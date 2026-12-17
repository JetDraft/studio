import { audioLanes, resolutions, workModeLabels, type AudioLayer, type Clip, type Keyframe, type Project, type Scene } from './model.ts'
import { validTransition } from './transitions.ts'

const object = (v: unknown): v is Record<string, unknown> =>
  v !== null && typeof v === 'object' && !Array.isArray(v)
const string = (v: unknown): v is string => typeof v === 'string'
const finite = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v)
const fade = (v: unknown) => finite(v) && v >= 0 && v <= 86400
const fader = (v: unknown): v is Record<string, unknown> => object(v) && finite(v.gain) && v.gain >= 0 && v.gain <= 1 &&
  fade(v.fadeIn) && fade(v.fadeOut)
const media = (v: unknown): v is string =>
  string(v) &&
  (v === '' || /^(?:asset|srv):[a-zA-Z0-9-]+$/.test(v) || /^\/(media|styles)\/[\w.-]+$/.test(v))
const references = (v: unknown, scoped = false) => Array.isArray(v) &&
  v.every((r) => object(r) && media(r.image) && !!r.image && string(r.label) && !!r.label.trim() &&
    (!scoped || r.target === 'scene' || r.target === 'first' || r.target === 'last')) &&
  new Set(v.map((r) => r.image)).size === v.length
const keyframe = (v: unknown) => object(v) && media(v.image) && media(v.sketch) &&
  (v.originalImage === undefined || media(v.originalImage)) &&
  (v.geometryOnly === undefined || typeof v.geometryOnly === 'boolean') &&
  (v.preserveSmallObjects === undefined || typeof v.preserveSmallObjects === 'boolean') &&
  (v.references === undefined || references(v.references)) &&
  (v.appearance === undefined || object(v.appearance) && media(v.appearance.image) && !!v.appearance.image &&
    string(v.appearance.style) && array(v.appearance.refs, media)) &&
  (v.id === undefined || string(v.id)) &&
  (v.prompt === undefined || string(v.prompt)) &&
  (v.chosen === undefined || typeof v.chosen === 'boolean') &&
  (v.at === undefined || (finite(v.at) && v.at >= 0)) &&
  (v.sourceIndex === undefined || (finite(v.sourceIndex) && Number.isInteger(v.sourceIndex) && v.sourceIndex >= 0))
const clip = (v: unknown) =>
  object(v) &&
  media(v.url) &&
  !!v.url &&
  media(v.poster) &&
  finite(v.duration) &&
  v.duration > 0 &&
  finite(v.start) &&
  v.start >= 0
const layer = (v: unknown) =>
  object(v) &&
  media(v.url) &&
  string(v.name) &&
  finite(v.gain) &&
  v.gain >= 0 &&
  v.gain <= 1 &&
  typeof v.muted === 'boolean' &&
  (v.offset === undefined || (finite(v.offset) && v.offset >= 0))
const array = (v: unknown, check: (x: unknown) => boolean) => Array.isArray(v) && v.every(check)
const motionClip = (v: unknown) => object(v) && media(v.url) && !!v.url && finite(v.start) && v.start >= 0 &&
  finite(v.duration) && v.duration > 0 && (v.hasAudio === undefined || v.hasAudio === false)
function dialogue(v: unknown, length: number) {
  const range = (cue: Record<string, unknown>, low: number, high: number) =>
    finite(cue.start) &&
    finite(cue.end) &&
    cue.start >= low &&
    cue.end <= high + 0.00011 &&
    cue.end >= cue.start
  return (
    object(v) &&
    ['ready', 'no_speech', 'no_audio', 'unavailable', 'error'].includes(String(v.status)) &&
    string(v.language) &&
    (v.edited === undefined || typeof v.edited === 'boolean') &&
    array(
      v.cues,
      (cue) =>
        object(cue) &&
        range(cue, 0, length) &&
        cue.start !== cue.end &&
        string(cue.text) &&
        (cue.language === undefined || string(cue.language)) &&
        (cue.character === undefined || string(cue.character)) &&
        (cue.voiceGender === undefined || cue.voiceGender === 'female' || cue.voiceGender === 'male') &&
        (cue.alternative === undefined || string(cue.alternative)) &&
        ['speech', 'vocal', 'uncertain'].includes(String(cue.kind)) &&
        (cue.kind !== 'speech' || !!cue.text.trim()) &&
        ['unknown', 'on', 'off'].includes(String(cue.speaker)) &&
        (cue.words === undefined ||
          array(
            cue.words,
            (word) =>
              object(word) && string(word.text) && range(word, Number(cue.start), Number(cue.end)),
          )),
    )
  )
}
function scene(v: unknown) {
  if (
    !object(v) ||
    !validTransition(v.transitionIn) ||
    !validTransition(v.transitionStart) ||
    !validTransition(v.transitionEnd) ||
    !string(v.id) ||
    !v.id ||
    !string(v.name) ||
    !finite(v.revision) ||
    !finite(v.seconds) ||
    v.seconds <= 0 ||
    !string(v.script) ||
    !string(v.style) ||
    !media(v.sketch) ||
    !string(v.takeId) ||
    (v.previewTakeId !== undefined && !string(v.previewTakeId))
  )
    return false
  if (
    !object(v.keys) ||
    !keyframe(v.keys.first) ||
    !keyframe(v.keys.last) ||
    !object(v.bindings) ||
    !Object.values(v.bindings).every(string)
  )
    return false
  const mix = v.mix
  return (
    object(mix) &&
    ['origin', 'voice', 'ambience', 'music'].every((k) => layer(mix[k])) &&
    (v.audioLanes === undefined || (object(v.audioLanes) && Object.entries(v.audioLanes).every(
      ([name, control]) => audioLanes.some((lane) => lane === name) && fader(control) && typeof control.muted === 'boolean',
    ))) &&
    (v.source === undefined || clip(v.source)) &&
    (v.videoReference === undefined || clip(v.videoReference)) &&
    (v.motionGuide === undefined || object(v.motionGuide) && string(v.motionGuide.sourceKey) &&
      (v.motionGuide.aspect === '9:16' || v.motionGuide.aspect === '16:9') &&
      finite(v.motionGuide.seconds) && v.motionGuide.seconds > 0 && motionClip(v.motionGuide.clay) &&
      motionClip(v.motionGuide.outline) && (v.motionGuide.poster === undefined || media(v.motionGuide.poster))) &&
    (v.dialogue === undefined || dialogue(v.dialogue, v.seconds)) &&
    (v.muteTake === undefined || typeof v.muteTake === 'boolean') &&
    (v.audioReset === undefined || (finite(v.audioReset) && Number.isSafeInteger(v.audioReset) && v.audioReset >= 0)) &&
    (v.frameReferences === undefined || references(v.frameReferences, true)) &&
    (v.voiceover === undefined || (
      object(v.voiceover) && string(v.voiceover.target) && media(v.voiceover.track) &&
      finite(v.voiceover.seconds) && v.voiceover.seconds > 0 &&
      array(v.voiceover.lines, (l) => object(l) && media(l.url) && !!l.url &&
        ['original', 'text', 'character', 'language', 'voice', 'emotion'].every((k) => string(l[k])) &&
        finite(l.start) && finite(l.end) && l.start >= 0 && l.end > l.start && finite(l.duration) && l.duration > 0)
    )) &&
    (v.storyboard === undefined || typeof v.storyboard === 'boolean') &&
    (v.middleKeys === undefined || (Array.isArray(v.middleKeys) && v.middleKeys.length <= 6 &&
      v.middleKeys.every(k => keyframe(k) && object(k) && (k.image || (k.id && k.prompt && k.chosen === false)) && finite(k.at)))) &&
    (v.lastTakeVersion === undefined ||
      (finite(v.lastTakeVersion) &&
        Number.isInteger(v.lastTakeVersion) &&
        v.lastTakeVersion >= 0)) &&
    array(
      v.frames,
      (f) =>
        object(f) &&
        finite(f.at) &&
        f.at >= 0 &&
        media(f.image) &&
        (f.id === undefined || string(f.id)) &&
        (f.origin === undefined || ['image', 'sketch', 'video'].includes(String(f.origin))) &&
        (f.sourceIndex === undefined ||
          (finite(f.sourceIndex) && Number.isInteger(f.sourceIndex) && f.sourceIndex >= 0)),
    ) &&
    array(
      v.takes,
      (t) =>
        object(t) &&
        clip(t) &&
        string(t.id) &&
        string(t.model) &&
        (t.hasAudio === undefined || typeof t.hasAudio === 'boolean') &&
        (t.syncedVoice === undefined || media(t.syncedVoice)) &&
        (t.version === undefined ||
          (finite(t.version) && Number.isInteger(t.version) && t.version > 0)),
    )
  )
}
export function isProject(value: unknown): value is Project {
  if (
    !object(value) ||
    !string(value.name) ||
    !value.name.trim() ||
    !string(value.style) ||
    (value.workMode !== undefined && (!string(value.workMode) || !Object.hasOwn(workModeLabels, value.workMode))) ||
    (value.reshoot !== undefined && (value.workMode !== 'photo-prompt' || !object(value.reshoot) ||
      (value.reshoot.approvedTakeId !== undefined && (!string(value.reshoot.approvedTakeId) || !value.reshoot.approvedTakeId)))) ||
    (value.videoModel !== undefined &&
      (!string(value.videoModel) || !value.videoModel.trim() || value.videoModel.length > 160)) ||
    (value.aspectRatio !== undefined && !['16:9', '9:16'].includes(String(value.aspectRatio))) ||
    (value.fadeCuts !== undefined && typeof value.fadeCuts !== 'boolean') ||
    !validTransition(value.introTransition) || !validTransition(value.outroTransition) ||
    (value.voiceLanguage !== undefined && !string(value.voiceLanguage)) ||
    !['adapt', 'create', 'edit'].includes(String(value.mode)) ||
    !resolutions.some((r) => r === value.resolution)
  )
    return false
  return (
    array(value.scenes, scene) &&
    (value.wizard === undefined || (object(value.wizard) && string(value.wizard.script) &&
      array(value.wizard.attachments, (item) => object(item) && string(item.name) && string(item.mime) && media(item.url)) &&
      object(value.wizard.guides) && Object.values(value.wizard.guides).every((item) => object(item) && media(item.url)) &&
      object(value.wizard.voices) && Object.values(value.wizard.voices).every((item) => object(item) &&
        string(item.description) && string(item.text) && string(item.language)) && array(value.wizard.notes, string) &&
      (value.wizard.approvedAt === undefined || finite(value.wizard.approvedAt)))) &&
    (value.audioMuted === undefined ||
      (object(value.audioMuted) && Object.entries(value.audioMuted).every(
        ([key, muted]) => ['source', 'scene', ...audioLanes].includes(key) && typeof muted === 'boolean',
      ))) &&
    (value.musicBed === undefined || (fader(value.musicBed) && media(value.musicBed.url) && !!value.musicBed.url &&
      string(value.musicBed.name) && finite(value.musicBed.duration) && value.musicBed.duration > 0)) &&
    new Set((value.scenes as Scene[]).map((s) => s.id)).size === (value.scenes as Scene[]).length &&
    array(
      value.visuals,
      (v) =>
        object(v) &&
        string(v.id) &&
        string(v.name) &&
        ['Персонаж', 'Фон', 'Реквизит'].includes(String(v.kind)) &&
        (v.voice === undefined || (v.kind === 'Персонаж' && object(v.voice) && string(v.voice.language) &&
          (v.voice.preset === undefined || string(v.voice.preset)) &&
          (v.voice.sample === undefined || (object(v.voice.sample) && media(v.voice.sample.url) &&
            !!v.voice.sample.url && string(v.voice.sample.name) &&
            (v.voice.sample.description === undefined || (string(v.voice.sample.description) && v.voice.sample.description.length <= 1200)) &&
            (v.voice.sample.text === undefined || (string(v.voice.sample.text) && v.voice.sample.text.length <= 300)))) &&
          (!!v.voice.preset || !!v.voice.sample))) &&
        Array.isArray(v.looks) &&
        v.looks.every((l) => object(l) && string(l.id) && string(l.name) && media(l.image) &&
          (l.description === undefined || string(l.description))),
    ) &&
    array(
      value.customStyles,
      (v) =>
        object(v) &&
        string(v.id) &&
        string(v.name) &&
        string(v.category) &&
        string(v.subtitle) &&
        media(v.image),
    )
  )
}
export function portableProject(project: Project): Project {
  const { folderId: _folder, ...portable } = project
  const wizard = portable.wizard ? { ...portable.wizard } : undefined
  if (wizard) delete wizard.turnId
  return { ...portable, ...(wizard && { wizard }),
    visuals: portable.visuals.map(({ sharedFrom: _source, folderVisualId: _shared, ...visual }) => visual),
    scenes: portable.scenes.map(({ soundBindings: _bindings, ...scene }) => scene) }
}

// Only material fields participate in packing. An author's prompt is arbitrary text.
export function mapProjectMedia(p: Project, map: (key: string) => string): Project {
  const key = <T extends Keyframe>(k: T): T => ({ ...k, image: map(k.image), sketch: map(k.sketch),
    ...(k.originalImage && { originalImage: map(k.originalImage) }),
    ...(k.appearance && { appearance: k.appearance.image === k.image
      ? { ...k.appearance, image: map(k.image), refs: k.appearance.refs.map(map) } : undefined }),
    ...(k.references && { references: k.references.map((r) => ({ ...r, image: map(r.image) })) }),
    ...(k.review && { review: k.review.image === k.image ? { ...k.review, image: map(k.review.image) } : undefined }) })
  const clip = <T extends Clip>(c: T): T => ({ ...c, url: map(c.url), poster: map(c.poster) })
  const layer = (l: AudioLayer) => ({ ...l, url: map(l.url) })
  const voice = (v: Project['visuals'][number]['voice']) => v?.sample
    ? { ...v, sample: { ...v.sample, url: map(v.sample.url) } } : v
  return {
    ...p,
    ...(p.wizard && { wizard: { ...p.wizard, attachments: p.wizard.attachments.map((item) => ({ ...item, url: map(item.url) })),
      guides: Object.fromEntries(Object.entries(p.wizard.guides).map(([id, guide]) => [id, { url: map(guide.url) }])) } }),
    ...(p.musicBed && { musicBed: { ...p.musicBed, url: map(p.musicBed.url) } }),
    customStyles: p.customStyles.map((s) => ({ ...s, image: map(s.image) })),
    visuals: p.visuals.map((v) => ({
      ...v,
      looks: v.looks.map((l) => ({ ...l, image: map(l.image),
        ...(l.guide && { guide: map(l.guide) }),
        ...(l.voice && { voice: voice(l.voice) }),
        ...(l.voiceTrials && { voiceTrials: l.voiceTrials.map((t) => ({ ...t, url: map(t.url) })) }) })),
      ...(v.voice && { voice: voice(v.voice) }),
      ...(v.voiceTrials && { voiceTrials: v.voiceTrials.map((t) => ({ ...t, url: map(t.url) })) }),
    })),
    scenes: p.scenes.map((s) => ({
      ...s,
      source: s.source ? clip(s.source) : undefined,
      ...(s.videoReference && { videoReference: clip(s.videoReference) }),
      ...(s.motionGuide && { motionGuide: { ...s.motionGuide,
        ...(s.motionGuide.poster && { poster: map(s.motionGuide.poster) }),
        clay: { ...s.motionGuide.clay, url: map(s.motionGuide.clay.url),
          ...(s.motionGuide.clay.poster && { poster: map(s.motionGuide.clay.poster) }) },
        outline: { ...s.motionGuide.outline, url: map(s.motionGuide.outline.url),
          ...(s.motionGuide.outline.poster && { poster: map(s.motionGuide.outline.poster) }) },
      } }),
      sketch: map(s.sketch),
      frames: s.frames.map((f) => ({ ...f, image: map(f.image) })),
      keys: { first: key(s.keys.first), last: key(s.keys.last) },
      ...(s.frameReferences && { frameReferences: s.frameReferences.map((r) => ({ ...r, image: map(r.image) })) }),
      ...(s.folderSounds && { folderSounds: s.folderSounds.map((sound) => ({ ...sound, url: map(sound.url || '') })) }),
      ...(s.middleKeys && { middleKeys: s.middleKeys.map(key) }),
      takes: s.takes.map((t) => ({ ...clip(t), ...(t.syncedVoice && { syncedVoice: map(t.syncedVoice) }) })),
      ...(s.voiceover && { voiceover: { ...s.voiceover, track: map(s.voiceover.track),
        lines: s.voiceover.lines.map((line) => ({ ...line, url: map(line.url) })) } }),
      mix: {
        origin: layer(s.mix.origin),
        voice: layer(s.mix.voice),
        ambience: layer(s.mix.ambience),
        music: layer(s.mix.music),
      },
    })),
  }
}
