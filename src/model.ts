import { locale, localized, tr } from './i18n.ts'
import { sliceDialogue, type SceneDialogue } from './dialogue.ts'
import { noTransition, type Transition } from './transitions.ts'
import type { MotionGuide, MotionView } from './motionTypes.ts'

export type Mode = 'adapt' | 'create' | 'edit'
export type Basis = 'source' | 'result'
export type Track = 'origin' | 'voice' | 'ambience' | 'music'
export const audioLanes = ['voice', 'effects', 'model', 'music'] as const
export type AudioLane = (typeof audioLanes)[number]
export type AudioGroup = AudioLane | 'source' | 'scene'
export const audioLaneNames = localized({ voice: 'Речь', effects: 'Эффекты', model: 'Звук модели', music: 'Музыка' }) satisfies Record<AudioLane, string>
export type AudioFader = { gain: number; fadeIn: number; fadeOut: number }
export type SceneAudioFader = AudioFader & { muted: boolean }
export type FilmMusic = AudioFader & { url: string; name: string; duration: number }
export const defaultSceneFader: SceneAudioFader = { gain: 1, fadeIn: 0, fadeOut: 0, muted: false }
export type KeySlot = 'first' | 'last'
export type FrameTarget = KeySlot | `middle:${string}`
export type ReferenceImage = { image: string; label: string }
export type FrameReference = ReferenceImage & { target: 'scene' | KeySlot }
export const resolutions = [
  '360p',
  '480p',
  '540p',
  '720p',
  '768p',
  '1080p',
  '1440p',
  '2160p',
] as const
export type Resolution = (typeof resolutions)[number]
export type VideoInput = 'frames' | 'video' | 'audio' | 'voice' | 'reference'
export const workModeLabels = localized({
  'photo-prompt': 'Фото + промпт',
  'photo-audio': 'Фото + аудио',
  'photo-audio-prompt': 'Фото + аудио + промпт',
  'photo-video-prompt': 'Фото + видео + промпт',
  'photo-audio-video-prompt': 'Фото + аудио + видео + промпт',
})
export type WorkMode = keyof typeof workModeLabels
export const defaultWorkMode: WorkMode = 'photo-audio-prompt'
export type Clip = { url: string; poster: string; duration: number; start: number; hasAudio?: boolean }
export type Frame = {
  at: number
  image: string
  id?: string
  origin?: 'image' | 'sketch' | 'video'
  sourceIndex?: number
}
export type Keyframe = {
  continuity?: { image: string }
  id?: string
  image: string
  originalImage?: string
  geometryOnly?: boolean
  preserveSmallObjects?: boolean
  sketch: string
  references?: ReferenceImage[]
  chosen?: boolean
  prompt?: string
  at?: number
  sourceIndex?: number
  review?: { image: string; by: 'author' | 'assistant'; at: number; context?: string }
  appearance?: { image: string; refs: string[]; style: string }
}
export type TimedKey = Keyframe & { at: number }
export type CheckPoint = { at: number; end?: number; label: string; tip: string; kind: 'sound' | 'picture' | 'timing' }
export type TakeReview = { points: CheckPoint[]; levels?: number[]; peak?: number; monoLoss?: number; lufs?: number; seconds: number; partial?: boolean; totalPoints?: number; aligned?: number; speechUnavailable?: boolean }
export type Direction = Partial<Record<'purpose' | 'visible' | 'gaze' | 'action' | 'camera' | 'beat' | 'cut' | 'continuity' | 'sound' | 'avoid', string>> & {
  at?: number
  costumes?: Record<string, string>
}
export type Finish = { duck?: boolean; normalize?: boolean; subtitles?: boolean; burnSubtitles?: boolean; grade?: 'neutral' | 'warm' | 'cool' | 'contrast'; ambience?: string; roomGain?: number }
export type Take = Clip & {
  review?: TakeReview
  edit?: { kind: 'insert' | 'retime' | 'trim'; start: number; end: number; sourceName?: string; sourceStart?: number; target?: number }
  hasAudio?: boolean
  id: string
  model: string
  reshootResolution?: Resolution
  reshootRevision?: number
  version?: number
  parentTakeId?: string
  parentVersion?: number
  syncedVoice?: string
  audioDriven?: boolean
}
export type AudioLayer = {
  url: string
  name: string
  gain: number
  muted: boolean
  offset?: number
  approvedInput?: string
}
export type VoiceLine = {
  start: number
  end: number
  text: string
  original: string
  character: string
  language: string
  voice: string
  emotion: string
  url: string
  duration: number
  warning?: string
  voiceModel?: string
  offscreen?: boolean
}
export type MaterialOrigin = { projectId: string; episode: string }
export type VoiceTrial = { id: string; url: string; language: string; preset?: string; source?: 'reference'; description: string; text: string; origin?: MaterialOrigin; time?: number }
export type VoicePlan = { description: string; text: string; language: string }
export type Look = {
  id: string; name: string; image: string; description?: string; context?: string; guide?: string; origin?: MaterialOrigin
  voice?: CharacterVoice; voicePlan?: VoicePlan; voiceTrials?: VoiceTrial[]
}
export type VisualSource = { projectId: string; visualId: string }
export type CharacterVoiceSample = { url: string; name: string; description?: string; text?: string }
export type CharacterVoice = {
  language: string
  preset?: string
  sample?: CharacterVoiceSample
}
export type Visual = {
  id: string
  name: string
  kind: 'Персонаж' | 'Фон' | 'Реквизит'
  looks: Look[]
  sharedFrom?: VisualSource
  folderVisualId?: string
  voice?: CharacterVoice
  voicePlan?: VoicePlan
  voiceTrials?: VoiceTrial[]
}
export type FolderSound = {
  id: string; name: string; role: 'ambience' | 'effect' | 'music'; url?: string
  description?: string; context?: string; origin?: MaterialOrigin; seconds?: number
}
export type SoundBinding = { soundId: string; at: number; gain: number; offset?: number }
export type SceneFolderSound = FolderSound & Pick<SoundBinding, 'at' | 'gain' | 'offset'>
export type ProjectWizard = {
  batchId?: string
  turnId?: string
  script: string
  attachments: { name: string; url: string; mime: string }[]
  guides: Record<string, { url: string }>
  voices: Record<string, VoicePlan>
  plannedLooks?: string[]
  soundIds?: string[]
  notes: string[]
  errors?: { label: string; message: string }[]
  approvedAt?: number
}
export type SceneVoice = {
  target: string
  seconds: number
  track: string
  lines: VoiceLine[]
  synthesis?: { model: string; profileId?: string; speed: number; pause: number; emotion: string }
}
export type Scene = {
  direction?: Direction
  takeLocked?: boolean
  acoustics?: 'dry' | 'auto' | 'room' | 'street' | 'phone'
  voiceShift?: number
  effectsShift?: number
  title?: string
  transitionIn?: Transition
  transitionStart?: Transition
  transitionEnd?: Transition
  id: string
  name: string
  revision: number
  seconds: number
  script: string
  scriptFormat?: 'action' | 'screenplay'
  dialogue?: SceneDialogue
  source?: Clip
  videoReference?: Clip
  motionGuide?: MotionGuide
  motionSource?: MotionView | 'original'
  frames: Frame[]
  storyboard?: boolean
  sketch: string
  style: string
  bindings: Record<string, string>
  soundBindings?: SoundBinding[]
  folderSounds?: SceneFolderSound[]
  keys: Record<KeySlot, Keyframe>
  middleKeys?: TimedKey[]
  takes: Take[]
  lastTakeVersion?: number
  takeId: string
  previewTakeId?: string
  mix: Record<Track, AudioLayer>
  audioLanes?: Partial<Record<AudioLane, SceneAudioFader>>
  muteTake?: boolean
  audioReset?: number
  frameReferences?: FrameReference[]
  voiceover?: SceneVoice
}
export type Style = {
  id: string
  name: string
  aliases?: string[]
  subtitle: string
  category: string
  image: string
  featured?: boolean | null
  rank?: number
}
export type Project = {
  intent?: Partial<Record<'story' | 'preserve' | 'avoid', string>>
  finish?: Finish
  wizard?: ProjectWizard
  dubOf?: string
  folderId?: string
  videoModel?: string
  workMode?: WorkMode
  reshoot?: { approvedTakeId?: string }
  aspectRatio?: '16:9' | '9:16'
  fadeCuts?: boolean
  introTransition?: Transition
  outroTransition?: Transition
  voiceLanguage?: string
  audioMuted?: Partial<Record<AudioGroup, boolean>>
  musicBed?: FilmMusic
  id: string
  name: string
  mode: Mode
  style: string
  resolution: Resolution
  scenes: Scene[]
  visuals: Visual[]
  customStyles: Style[]
  created: number
  updatedAt?: number
}
export type JobSpec = {
  originalImage?: string
  geometryOnly?: boolean
  preserveSmallObjects?: boolean
  useAudioReference?: boolean
  audioRole?: 'music' | 'ambience' | 'design' | 'film-music'
  exportFormat?: 'mp4' | 'package'
  motionReference?: boolean
  continuityMotion?: boolean
  motionGuideView?: MotionView
  audio?: boolean
  voiceSync?: boolean
  kind: 'video' | 'image' | 'audio'
  model: string
  resolution: Resolution
  seconds: number
  slot?: FrameTarget
  start: string
  end: string
  script: string
  style: string
  refs: string[]
  frameImages?: string[]
  lookName?: string
  selection?: string
  inputMode?: VideoInput
  source?: Clip
}
export type Job = {
  review?: TakeReview
  batchId?: string
  wizardTurnId?: string
  timelineScenes?: Record<string, number>
  timelineSpeechProgress?: { ready: number; total: number }
  speechText?: string
  frameCompositionModel?: string
  frameComposition?: {
    scene: string
    viewport: [number, number, number, number]
    subjects: { kind: 'person' | 'creature' | 'prop' | 'foreground'; name: string; pose: string; box: [number, number, number, number] }[]
  }
  timelineParent?: string
  lookTarget?: { visualId: string; sceneId: string; name: string; replaceLookId?: string; folderId?: string; folderVisualId?: string }
  voiceSampleTarget?: { visualId: string; language: string; preset?: string; source?: 'reference'; lookId?: string; folderId?: string; folderVisualId?: string }
  folderSoundTarget?: { folderId: string; soundId: string }
  kind?: string
  stepRequestId?: string
  startedAt?: number
  submittedAt?: number
  finishedAt?: number
  updatedAt?: number
  recovery?: 'review' | 'resume' | 'lookup'
  providerCheckedAt?: number
  providerState?: string
  resultRejected?: boolean
  providerPercent?: number | null
  provider?: string
  providerTerminalError?: boolean
  canRecheckSync?: boolean
  providerCancel?: 'pending' | 'confirmed' | 'requested' | 'unconfirmed'
  providerBlockedInputs?: ('text' | 'image' | 'audio' | 'video')[]
  queuePosition?: number | null
  id: string
  projectId: string
  sceneId: string
  name: string
  revision: number
  spec: JobSpec
  status: 'queued' | 'running' | 'done' | 'stale' | 'error' | 'cancelled'
  time: number
  phase?: string
  progress?: string
  blocksGeneration?: boolean
  manualImport?: boolean
  rawMedia?: string
  providerDurationMs?: number
  credits?: number
  providerTaskId?: string
  providerGpu?: string
  submissionAttempted?: boolean
  submissionState?: string
  analysis?: {
    planCount: number
    frameCount?: number
    descriptionsReused?: boolean
    speech?: { status: SceneDialogue['status']; language: string; cues: number; message?: string }
  }
  speechSource?: string
  error?: string
  output?: string
  audioVersionDeletedAt?: number
  poster?: string
  duration?: number
  leaseOwner?: string
  leaseUntil?: number
}
export type LogLine = {
  id: string
  time: number
  text: string
  project: string
  projectId?: string
  jobId?: string
  detail: string
}
export type Workspace = {
  version: 1
  projects: Project[]
  projectFolders?: ProjectFolder[]
  active: string
  jobs: Job[]
  log: LogLine[]
  favorites: string[]
  prefs: {
    compact: boolean
    showHints: boolean
    model: string
    videoInput?: VideoInput
    imageModel?: string
    defaultStyle?: Style
    profile: string
  }
}
export type ProjectFolder = { id: string; name: string; content?: { visuals: Visual[]; sounds: FolderSound[]
  sources?: { name: string; url: string; mime: string; origin?: MaterialOrigin }[] } }
export const modes: Record<Mode, string> = localized({
  adapt: 'Раскадровка видео',
  create: 'Новый фильм',
  edit: 'Монтаж видео',
})
export const trackNames: Record<Track, string> = localized({
  origin: 'Исходный звук',
  voice: 'Речь',
  ambience: 'Атмосфера',
  music: 'Музыка',
})
export const FPS = 24
export function uid() {
  if (typeof crypto.randomUUID === 'function') return crypto.randomUUID()
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  bytes[6] = (bytes[6] & 15) | 64
  bytes[8] = (bytes[8] & 63) | 128
  const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('')
  return [
    hex.slice(0, 8),
    hex.slice(8, 12),
    hex.slice(12, 16),
    hex.slice(16, 20),
    hex.slice(20),
  ].join('-')
}
export const emptyKey = (): Keyframe => ({ image: '', sketch: '' })
const layer = (gain: number): AudioLayer => ({ url: '', name: '', gain, muted: false })
const defaultSceneMix = (): Scene['mix'] => ({ origin: layer(0.8), voice: layer(1), ambience: layer(0.55), music: layer(0.35) })

export function resetSceneSound(scene: Scene): Pick<Scene, 'mix' | 'muteTake' | 'audioReset' | 'audioLanes'> {
  const mix = defaultSceneMix()
  for (const track of ['voice', 'ambience', 'music'] as const) {
    const saved = scene.mix[track]
    if (saved.url) mix[track] = { ...saved, muted: true, gain: mix[track].gain }
  }
  return { mix, muteTake: false, audioReset: (scene.audioReset ?? 0) + 1, ...(scene.audioLanes && { audioLanes: {} }) }
}

export function blankScene(name: string, seconds = 6): Scene {
  return {
    id: uid(),
    name,
    seconds,
    revision: 1,
    script: '',
    sketch: '',
    style: '',
    frames: [],
    bindings: {},
    keys: { first: emptyKey(), last: emptyKey() },
    takes: [],
    takeId: '',
    mix: defaultSceneMix(),
  }
}
export const modelStyleId = 'model-default'
export function styleId(p: Pick<Project, 'style'>, s?: Pick<Scene, 'style'>) {
  return s?.style || p.style || 'photorealism'
}
export function projectStyleDefaults(preferred?: Style) {
  return {
    style: preferred?.id || modelStyleId,
    customStyles: preferred?.category === 'custom' ? [preferred] : [],
  }
}
export function blankProject(name: string, mode: Mode, preferred?: Style): Project {
  return {
    id: uid(),
    name,
    mode,
    aspectRatio: '16:9',
    ...projectStyleDefaults(preferred),
    resolution: '540p',
    scenes: [],
    visuals: [],
    created: Date.now(),
  }
}
export function activeTake(s: Scene) {
  return s.takes.find((t) => t.id === s.takeId)
}
export function previewTake(s: Scene) {
  const preview = s.previewTakeId ? s.takes.find((t) => t.id === s.previewTakeId) : undefined
  return preview ?? activeTake(s) ?? s.takes.at(-1)
}
export function isOnCameraLine(line: VoiceLine) {
  return !line.offscreen && !['narrator', 'рассказчик', 'за кадром', 'voice-over'].includes(line.character.trim().toLowerCase())
}
export function hasOnCameraSpeech(scene: Scene) {
  const layer = scene.mix.voice
  return !!(layer.url && !layer.muted && layer.gain && scene.voiceover?.track === layer.url &&
    scene.voiceover.lines.some(isOnCameraLine))
}
export function usesSeparateVoice(scene: Scene, take: Take | undefined) {
  return !!scene.mix.voice.url && scene.mix.voice.url !== take?.syncedVoice
}
export function voiceSoundTake(scene: Scene, take: Take | undefined) {
  if (take?.syncedVoice && take.syncedVoice === scene.mix.voice.url && !take.audioDriven) return take
}
export function nativeSoundTake(scene: Scene, take: Take | undefined) {
  if (!take?.syncedVoice) return take
  const voice = scene.mix.voice
  if (!scene.audioReset || (voice.url && !voice.muted && voice.gain)) return undefined
  const visited = new Set<string>()
  while (take?.syncedVoice && !visited.has(take.id)) {
    visited.add(take.id)
    const parentId: string | undefined = take.parentTakeId
    take = scene.takes.find((entry) => entry.id === parentId)
  }
  return take?.syncedVoice ? undefined : take
}
export type WaveLayer = { asset: string; offset: number; length: number; gain: number; repeat?: boolean; delay?: number }

export function workHasAudio(mode: WorkMode | undefined) {
  return !mode || mode.includes('audio')
}

export function videoReferenceClip(scene: Scene) {
  if (scene.motionSource && scene.motionSource !== 'original') {
    const clip = scene.motionGuide?.[scene.motionSource]
    return clip && { ...clip, poster: scene.motionGuide?.poster || '' }
  }
  return scene.videoReference || scene.source || activeTake(scene)
}

export function originSound(scene: Scene) {
  const layer = scene.mix.origin
  return layer.url || (scene.source?.hasAudio !== false && scene.dialogue?.status !== 'no_audio' ? scene.source?.url : undefined)
}

export function audioLaneMuted(mutes: Project['audioMuted'], lane: AudioLane) {
  return mutes?.[lane] ?? mutes?.scene ?? false
}

export function sceneAudioFader(scene: Scene, lane: AudioLane): SceneAudioFader {
  return scene.audioLanes?.[lane] ?? (lane === 'model' && scene.muteTake ? { ...defaultSceneFader, muted: true } : defaultSceneFader)
}

export function patchSceneAudio(project: Project, id: string, lane: AudioLane, patch: Partial<SceneAudioFader>) {
  const scene = project.scenes.find((shot) => shot.id === id)
  if (!scene) return project
  return updateScene(project, id, {
    audioLanes: { ...scene.audioLanes, [lane]: { ...sceneAudioFader(scene, lane), ...patch } },
  }, false)
}

export function usesSceneMix(scene: Scene, take?: Take) {
  return !!(scene.audioLanes || scene.muteTake || take?.syncedVoice || scene.folderSounds?.some((sound) => sound.url) || Object.values(scene.mix).some((track) => track.url) ||
    (scene.source && (take || scene.audioReset || scene.mix.origin.muted)))
}

export function sceneSoundLayers(
  scene: Scene, length: number, sourceMuted = false, lane?: AudioLane, music?: FilmMusic, start = 0,
): WaveLayer[] {
  const gain = (name: AudioLane) => {
    const fader = sceneAudioFader(scene, name)
    return fader.muted ? 0 : fader.gain
  }
  const bed = music && start < music.duration
    ? [{ asset: music.url, offset: start, length, gain: music.gain * gain('music') }]
    : []
  if (lane === 'music') return bed
  const preview = previewTake(scene)
  const take = nativeSoundTake(scene, preview)
  const layers: WaveLayer[] = []
  const origin = scene.mix.origin
  const source = scene.source
  const asset = originSound(scene)
  const sameCut = take && source && take.url === source.url && take.start === source.start &&
    take.duration === source.duration && !origin.url
  if ((!lane || lane === 'effects') && asset && !sourceMuted) {
    layers.push({ asset, gain: origin.muted ? 0 : origin.gain * gain('effects'),
      offset: (origin.url ? origin.offset : source?.start) ?? 0,
      length: origin.url ? length : source?.duration ?? length })
  }
  if ((!lane || lane === 'model') && take && take.hasAudio !== false &&
      !(sameCut && asset && !sourceMuted && !origin.muted && origin.gain))
    layers.push({ asset: take.url, offset: take.start, length: take.duration, gain: gain('model') })
  if (lane === 'model') return layers
  if (!lane || lane === 'effects') {
    for (const sound of scene.folderSounds ?? []) {
      if (!sound.url || sound.at >= length) continue
      layers.push({
        asset: sound.url, offset: sound.offset ?? 0, length,
        gain: (sound.gain ?? .35) * gain('effects'), repeat: sound.role !== 'effect',
        delay: (sound.at ?? 0) + (sound.role === 'effect' ? scene.effectsShift ?? 0 : 0),
      })
    }
  }
  for (const track of ['voice', 'ambience', 'music'] as const) {
    if (lane && (track === 'voice') !== (lane === 'voice')) continue
    if (track === 'music' && music) continue
    const layer = scene.mix[track]
    if (!layer.url) continue
    const clip = track === 'voice' ? voiceSoundTake(scene, preview) : undefined
    layers.push({
      asset: clip?.url ?? layer.url,
      ...(track === 'voice' && scene.voiceShift ? { delay: scene.voiceShift } : {}),
      ...(track === 'ambience' && scene.effectsShift ? { delay: scene.effectsShift } : {}),
      offset: clip?.start ?? layer.offset ?? 0,
      length: clip?.duration ?? length,
      gain: layer.muted ? 0 : layer.gain * gain(track === 'voice' ? 'voice' : 'effects'),
      repeat: track !== 'voice',
    })
  }
  return lane ? layers : [...layers, ...bed]
}
export function takeVersion(s: Scene, t: Take) {
  return t.version ?? s.takes.indexOf(t) + 1
}
function lastTakeVersion(s: Scene) {
  return s.takes.reduce(
    (highest, t, i) => Math.max(highest, t.version ?? i + 1),
    s.lastTakeVersion ?? 0,
  )
}
export function removeTake(project: Project, sceneId: string, takeId: string) {
  const scene = project.scenes.find((s) => s.id === sceneId)
  if (scene?.takeLocked && scene.takeId === takeId) return project
  if (!scene?.takes.some((t) => t.id === takeId)) return project
  return updateScene(
    project,
    sceneId,
    {
      takes: scene.takes
        .map((t, i) => ({ ...t, version: t.version ?? i + 1 }))
        .filter((t) => t.id !== takeId),
      takeId: scene.takeId === takeId ? '' : scene.takeId,
      previewTakeId: scene.previewTakeId === takeId ? undefined : scene.previewTakeId,
      lastTakeVersion: lastTakeVersion(scene),
    },
    false,
  )
}
export function timecode(seconds: number) {
  const frames = Math.max(0, Math.floor(seconds * FPS + 0.0001))
  return [
    Math.floor(frames / (3600 * FPS)),
    Math.floor(frames / (60 * FPS)) % 60,
    Math.floor(frames / FPS) % 60,
    frames % FPS,
  ]
    .map((n) => String(n).padStart(2, '0'))
    .join(':')
}
export const shortTime = (t: number) => timecode(t).slice(3, 8)
export const number = (i: number) => String(i + 1).padStart(2, '0')
export const secondsText = (n: number) =>
  new Intl.NumberFormat(locale, { maximumFractionDigits: 2 }).format(n) + tr(' с')
export type Span = { scene: Scene; index: number; start: number; length: number; pendingVideoId?: string }
export function spans(
  scenes: Scene[],
  basis: Basis,
  jobs?: ReadonlyMap<string, { video?: Job }>,
): Span[] {
  let start = 0
  return scenes.map((scene, index) => {
    const job = basis === 'result' ? jobs?.get(scene.id)?.video : undefined
    const pending = job && (job.status === 'queued' || job.status === 'running') &&
      (job.spec.selection ?? '') === scene.takeId
    const clipSeconds = basis === 'result' ? previewTake(scene)?.duration : undefined
    const seconds = pending ? job.spec.seconds : clipSeconds
    const voice = scene.voiceover
    const draftSeconds = basis === 'result' && voice?.synthesis && voice.track === scene.mix.voice.url
      ? Math.max(scene.seconds, voice.seconds) : scene.seconds
    const length = Math.max(1 / FPS, seconds ?? draftSeconds)
    const span = { scene, index, start, length, ...(pending && { pendingVideoId: job.id }) }
    start += length
    return span
  })
}
export function locate(list: Span[], time: number) {
  return list.find((s) => time < s.start + s.length) ?? list.at(-1)
}
export function clipTime(clip: Pick<Clip, 'start' | 'duration'>, fraction: number) {
  // Seek just inside the frame. Media decoders round exact cut timestamps differently.
  const inset = Math.min(0.0005, clip.duration / 4)
  return (
    clip.start + Math.max(inset, Math.min(clip.duration - inset, fraction * clip.duration + inset))
  )
}
export function remap(old: Span | undefined, list: Span[], time: number) {
  if (!old) return 0
  const next = list.find((s) => s.scene.id === old.scene.id)
  if (!next) return 0
  return next.start + Math.max(0, Math.min(1, (time - old.start) / old.length)) * next.length
}
export function currentFrame(s: Scene, fraction: number) {
  const frames = s.storyboard && s.source ? s.frames.filter((f) => f.origin) : s.frames
  return (
    frames.filter((f) => f.at <= fraction * s.seconds + 0.0001).at(-1)?.image ||
    (s.storyboard ? frames[0]?.image : '') ||
    s.source?.poster ||
    s.sketch ||
    s.keys.first.image ||
    ''
  )
}
export function middleTarget(k: TimedKey): FrameTarget {
  return `middle:${k.id || (k.sourceIndex === undefined ? 'at-' + k.at : 'source-' + k.sourceIndex)}`
}
export function keyFor(scene: Scene, slot: FrameTarget) {
  return slot === 'first' || slot === 'last'
    ? scene.keys[slot]
    : scene.middleKeys?.find((k) => middleTarget(k) === slot)
}
export function frameLabel(slot: FrameTarget) {
  return slot === 'first'
    ? tr('Начальный кадр')
    : slot === 'last'
      ? tr('Конечный кадр')
      : tr('Промежуточный кадр')
}
export function timelineKeys(scene: Scene) {
  const slots: FrameTarget[] = ['first', ...(scene.middleKeys ?? []).map(middleTarget), 'last']
  return slots.map((slot, index) => {
    const key = keyFor(scene, slot)!
    const at = key.at ?? (slot === 'last' ? Math.max(0, scene.seconds - 1 / FPS) : 0)
    const clock = at < 3600 ? timecode(at).slice(3) : timecode(at)
    return { slot, key, at, clock, number: index + 1, label: tr('Кадр {0} · {1}', index + 1, clock) }
  })
}
export function replaceKey(scene: Scene, slot: FrameTarget, next: Keyframe): Partial<Scene> {
  if (slot === 'first' || slot === 'last')
    return {
      keys: { ...scene.keys, [slot]: next },
      ...(scene.source && !scene.middleKeys && next.chosen !== undefined && { middleKeys: [] }),
    }
  const middleKeys = scene.middleKeys || []
  return {
    middleKeys: middleKeys.flatMap((k) =>
      middleTarget(k) !== slot ? [k] : next.image || (next.prompt && next.chosen === false)
        ? [{ ...next, id: k.id || slot.slice('middle:'.length), at: k.at }] : [],
    ),
  }
}
export function selectedKeyImage(scene: Scene, slot: FrameTarget) {
  const key = keyFor(scene, slot)
  if (!key) return ''
  const { image, chosen } = key
  // Older imports copied samples into the key slots before explicit selection existed.
  return image &&
    (chosen ?? (image !== scene.source?.poster && !scene.frames.some((f) => f.image === image)))
    ? image
    : ''
}
export function frameReferencesFor(scene: Scene, slot?: FrameTarget) {
  const scoped = (scene.frameReferences ?? []).filter((r) => r.target === 'scene' || r.target === slot)
  const exact = slot && keyFor(scene, slot)?.references
  return exact?.length ? [...scoped, ...exact.filter((r) => !scoped.some((s) => s.image === r.image))] : scoped
}
export function boundLookImages(p: Project, scene: Scene) {
  return p.visuals.flatMap((visual) =>
    visual.looks.filter((look) => look.id === scene.bindings[visual.id] && look.image).map((look) => look.image),
  )
}
function visualInputs(p: Project, scene: Scene, slot?: FrameTarget) {
  const looks = boundLookImages(p, scene)
  const references = frameReferencesFor(scene, slot).map((r) => r.image)
  const sample = p.customStyles?.find((style) => style.id === styleId(p, scene))?.image
  return [...new Set([...looks, ...references, ...(sample ? [sample] : [])])]
}
export function pickedKeys(scene: Scene): TimedKey[] {
  const edge = (slot: KeySlot, at: number) =>
    selectedKeyImage(scene, slot) ? [{ at, ...scene.keys[slot] }] : []
  return [
    ...edge('first', 0),
    ...(scene.middleKeys || []).filter((key) => !!key.image),
    ...edge('last', Math.max(0, scene.seconds - 1 / FPS)),
  ]
}
export function setPickedKeys(frames: TimedKey[], pending: TimedKey[] = []): Pick<Scene, 'keys' | 'middleKeys'> {
  const ordered = frames
    .map((k) => ({ ...k, id: k.id || uid(), chosen: true }))
    .sort((a, b) => a.at - b.at)
  const empty = () => ({ ...emptyKey(), chosen: false })
  return {
    keys: { first: ordered[0] || empty(), last: ordered.length > 1 ? ordered.at(-1)! : empty() },
    middleKeys: [...ordered.slice(1, -1), ...pending].sort((a, b) => a.at - b.at),
  }
}
export function resultFrames(scene: Scene): string[] {
  const keys = pickedKeys(scene).map((k) => k.image)
  if (
    keys.length ||
    scene.middleKeys ||
    Object.values(scene.keys).some((k) => k.chosen === false && !k.image)
  )
    return keys
  const board =
    scene.storyboard && scene.source ? scene.frames.filter((f) => f.origin) : scene.frames
  const images = board.map((f) => f.image).filter(Boolean)
  return images.length
    ? images
    : [scene.sketch || (!scene.storyboard && scene.source?.poster) || ''].filter(Boolean)
}
export function resultFrameAt(images: string[], fraction: number) {
  const index = Math.min(images.length - 1, Math.max(0, Math.floor(fraction * images.length)))
  return images[index] || ''
}
export function appendLog(w: Workspace, projectId: string, text: string, detail = ''): Workspace {
  const project = w.projects.find((p) => p.id === projectId)?.name || ''
  return {
    ...w,
    log: [{ id: uid(), time: Date.now(), projectId, project, text, detail }, ...w.log].slice(
      0,
      400,
    ),
  }
}
export function updateProject(w: Workspace, id: string, update: (p: Project) => Project) {
  return { ...w, projects: w.projects.map((p) => (p.id === id ? update(p) : p)) }
}
export type ScenePlacement = 'before' | 'after'

export function moveScene(project: Project, sceneId: string, anchorId: string, side: ScenePlacement): Project {
  const from = project.scenes.findIndex((scene) => scene.id === sceneId)
  const anchor = project.scenes.findIndex((scene) => scene.id === anchorId)
  if (from < 0 || anchor < 0) throw Error(tr('Одна из сцен уже удалена. Проверьте таймлайн.'))
  const to = anchor + Number(side === 'after') - Number(from < anchor)
  if (from === anchor || from === to) return project
  const scenes = [...project.scenes]
  const [scene] = scenes.splice(from, 1)
  scenes.splice(to, 0, scene)
  return { ...project, scenes }
}

export function updateScene(
  p: Project,
  id: string,
  patch: Partial<Scene>,
  inputsChanged = true,
): Project {
  const scene = p.scenes.find((s) => s.id === id)
  if (scene?.takeLocked && patch.takeLocked !== false && patch.takeId !== undefined && patch.takeId !== scene.takeId) return p
  return {
    ...p,
    scenes: p.scenes.map((s) =>
      s.id === id ? { ...s, ...patch, revision: s.revision + Number(inputsChanged) } : s,
    ),
  }
}
export function frameInput(s: Scene, slot: FrameTarget) {
  const key = keyFor(s, slot)
  if (!key) return ''
  if (key.geometryOnly && key.originalImage) return key.originalImage
  if (slot !== 'first' && slot !== 'last') return key.sketch || key.image
  if (key.chosen === true || (key.chosen === false && !key.image)) return key.sketch || key.image
  const frames = s.storyboard && s.source ? s.frames.filter((f) => f.origin) : s.frames
  const edge = frames.at(slot === 'first' ? 0 : -1)
  const drawing = edge && frames.findLast((f) => f.at === edge.at && f.origin === 'sketch')
  return drawing?.image || s.keys[slot].sketch || edge?.image || s.sketch || s.keys[slot].image
}
export function missingFrameInput(scene: Scene, slot: FrameTarget, project?: Project): string {
  const references = project ? visualInputs(project, scene, slot) : frameReferencesFor(scene, slot)
  return !keyFor(scene, slot)?.prompt?.trim() && !scene.script.trim() && !scene.direction?.action?.trim() && !frameInput(scene, slot) && !references.length
    ? tr('Добавьте описание, изображение или эскиз.')
    : ''
}
export function specFor(
  p: Project,
  s: Scene,
  model: string,
  seconds: number,
  inputMode: VideoInput = p.mode === 'edit' && s.source ? 'video' : 'frames',
): JobSpec {
  return {
    kind: 'video',
    model,
    resolution: p.resolution,
    seconds,
    inputMode,
    source: inputMode === 'frames' ? undefined : s.source,
    selection: s.takeId,
    start: selectedKeyImage(s, 'first'),
    end: selectedKeyImage(s, 'last'),
    script: s.script,
    style: styleId(p, s),
    refs: visualInputs(p, s),
  }
}
export function frameSpec(p: Project, s: Scene, slot: FrameTarget): JobSpec {
  const key = keyFor(s, slot)
  return {
    ...specFor(p, s, '', 1),
    kind: 'image',
    slot,
    script: [s.script.trim(), keyFor(s, slot)?.prompt?.trim()].filter(Boolean).join('\n'),
    start: frameInput(s, slot),
    ...(key?.originalImage && { originalImage: key.originalImage }),
    ...(key?.geometryOnly && { geometryOnly: true, preserveSmallObjects: key.preserveSmallObjects ?? true }),
    refs: visualInputs(p, s, slot),
    end: '',
  }
}
export function completeJob(
  w: Workspace,
  id: string,
  output: string,
  poster: string,
  duration: number,
): Workspace {
  const j = w.jobs.find((j) => j.id === id)
  if (!j || j.status !== 'running') return w
  const p = w.projects.find((p) => p.id === j.projectId)
  const s = p?.scenes.find((s) => s.id === j.sceneId)
  const fresh =
    s && p && s.revision === j.revision && styleId(p, s) === (j.spec.style || 'photorealism')
  const status = fresh ? 'done' : 'stale'
  let next: Workspace = {
    ...w,
    jobs: w.jobs.map((job) => (job.id === id ? { ...job, status, output, poster, duration } : job)),
  }
  if (p && s && (fresh || j.spec.kind === 'video')) {
    let patch: Partial<Scene>
    if (j.spec.kind === 'video') {
      const take = {
        id,
        url: output,
        poster,
        duration,
        start: 0,
        model: j.spec.model,
        version: lastTakeVersion(s) + 1,
      }
      const sameSelection = s.takeId === (j.spec.selection ?? '')
      patch = {
        takes: [...s.takes, take],
        ...(sameSelection && !s.takeLocked && (fresh ? { takeId: id, previewTakeId: undefined } : { previewTakeId: id })),
      }
    } else if (j.spec.kind === 'image') {
      const slot = j.spec.slot || 'first'
      patch = replaceKey(s, slot, {
        ...emptyKey(),
        ...keyFor(s, slot),
        sourceIndex: undefined,
        originalImage: keyFor(s, slot)?.originalImage || j.spec.originalImage || j.spec.start || undefined,
        image: output,
        chosen: true,
      })
    } else {
      patch = {
        mix: { ...s.mix, ambience: { ...s.mix.ambience, url: output, name: 'Атмосфера · демо' } },
      }
    }
    next = updateProject(next, p.id, (pr) => updateScene(pr, s.id, patch, j.spec.kind === 'image'))
  }
  return appendLog(
    next,
    j.projectId,
    fresh ? 'Готов результат' : 'Результат сохранён отдельно',
    j.name,
  )
}

export function sliceScene(s: Scene, start: number, end: number, newShot = false): Scene {
  if (start < 0 || end > s.seconds || end <= start) throw Error(tr('Проверьте границы фрагмента.'))
  const first = currentFrame(s, start / s.seconds),
    last = currentFrame(s, Math.max(start, end - 1 / FPS) / s.seconds)
  const mix = { ...s.mix }
  for (const key of Object.keys(mix) as Track[]) {
    if (mix[key].url) mix[key] = { ...mix[key], offset: (mix[key].offset || 0) + start }
  }
  const sliceSounds = <T extends { at: number; offset?: number }>(sounds: T[]): T[] =>
    sounds.filter((sound) => sound.at < end).map((sound) => ({
      ...sound, at: Math.max(0, sound.at - start), offset: (sound.offset || 0) + Math.max(0, start - sound.at),
    }))
  return {
    ...s,
    id: newShot ? uid() : s.id,
    ...(newShot && { transitionIn: undefined, transitionStart: undefined }),
    name: newShot ? s.name + ' · 2' : s.name,
    revision: s.revision + 1,
    seconds: end - start,
    ...(s.dialogue && { dialogue: sliceDialogue(s.dialogue, start, end) }),
    ...(s.voiceover && { voiceover: undefined }),
    ...(s.soundBindings && { soundBindings: sliceSounds(s.soundBindings) }),
    ...(s.folderSounds && { folderSounds: sliceSounds(s.folderSounds) }),
    mix,
    source: s.source
      ? { ...s.source, start: s.source.start + start, duration: end - start, poster: first }
      : undefined,
    frames: [
      ...(first && !s.frames.some((f) => f.at === start && (!s.storyboard || f.origin))
        ? [
            s.storyboard
              ? { at: 0, image: first, id: uid(), origin: 'image' as const }
              : { at: 0, image: first },
          ]
        : []),
      ...s.frames
        .filter((f) => f.at >= start && f.at < end)
        .map((f) => ({ ...f, at: f.at - start })),
    ],
    keys: {
      first: start === 0 ? s.keys.first : { image: first, sketch: '', chosen: false },
      last: end === s.seconds ? s.keys.last : { image: last, sketch: '', chosen: false },
    },
    ...(s.middleKeys &&
      setPickedKeys(
        pickedKeys(s)
          .filter((k) => k.at >= start && (k.at < end || (end === s.seconds && k.at === end)))
          .map((k) => ({ ...k, at: k.at - start })),
        s.middleKeys.filter((k) => !k.image && k.at >= start && k.at < end).map((k) => ({ ...k, at: k.at - start })),
      )),
    takes: [],
    takeId: '',
    takeLocked: undefined,
    title: start > 0 ? undefined : s.title,
    direction: s.direction?.at == null ? s.direction :
      s.direction.at >= start && s.direction.at < end ? {...s.direction, at:s.direction.at-start} :
        {...s.direction, at:undefined, beat:undefined, sound:undefined},
    previewTakeId: undefined,
    lastTakeVersion: newShot ? 0 : lastTakeVersion(s),
  }
}

// Timeline edits retain the existing takes as ranges of their original media. Keep
// sliceScene separate for callers that only need a source/storyboard slice.
function timelineSlice(scene: Scene, start: number, end: number, newShot = false): Scene {
  const part = sliceScene(scene, start, end, newShot)
  const from = start / scene.seconds
  const fraction = part.seconds / scene.seconds
  // Source, selected take, preview take and recorded speech may have different durations.
  function range(clip: Clip) {
    return { start: clip.start + clip.duration * from, duration: clip.duration * fraction }
  }
  const outputLength = activeTake(scene)?.duration ?? scene.seconds
  const voiceover = scene.voiceover
  const voiceStart = voiceover ? voiceover.seconds * from : 0
  const voiceLength = voiceover ? voiceover.seconds * fraction : 0
  const voiceEnd = voiceStart + voiceLength
  for (const track of Object.keys(scene.mix) as Track[]) {
    const layer = scene.mix[track]
    if (!layer.url) continue
    const offset = track === 'voice' && voiceover?.track === layer.url ? voiceStart : outputLength * from
    part.mix[track] = { ...layer, offset: (layer.offset || 0) + offset }
  }
  return {
    ...part,
    source: scene.source && part.source ? { ...part.source, ...range(scene.source) } : undefined,
    takes: scene.takes.map((take) => ({ ...take, ...range(take) })),
    takeId: scene.takeId,
    takeLocked: scene.takeLocked,
    previewTakeId: scene.previewTakeId,
    lastTakeVersion: lastTakeVersion(scene),
    ...(voiceover && {
      voiceover: {
        ...voiceover,
        seconds: voiceLength,
        lines: voiceover.lines
          .filter((line) => line.start < voiceEnd && line.end > voiceStart)
          .map((line) => ({
            ...line,
            start: Math.max(0, line.start - voiceStart),
            end: Math.min(voiceLength, line.end - voiceStart),
          })),
      },
    }),
  }
}

export function trimScene(scene: Scene, start: number, end: number): Scene {
  return timelineSlice(scene, start, end)
}

export function splitScene(project: Project, expected: Scene, cut: number, rightId: string): Project {
  const index = project.scenes.findIndex((s) => s.id === expected.id)
  const scene = project.scenes[index]
  if (
    !scene ||
    scene.revision !== expected.revision ||
    scene.seconds !== expected.seconds ||
    scene.takeId !== expected.takeId ||
    scene.previewTakeId !== expected.previewTakeId
  )
    throw Error(tr('Сцена изменилась. Выберите позицию разреза ещё раз.'))
  if (!(cut > 0 && cut < scene.seconds)) throw Error(tr('Выберите позицию внутри сцены.'))

  function piece(start: number, end: number) {
    const right = start > 0
    return {
      ...timelineSlice(scene, start, end, right),
      ...(right ? { id: rightId, transitionIn: noTransition } : { transitionEnd: undefined }),
    }
  }

  return {
    ...project,
    scenes: project.scenes.toSpliced(index, 1, piece(0, cut), piece(cut, scene.seconds)),
  }
}
