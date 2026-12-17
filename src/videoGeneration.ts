import { localized, tr } from './i18n.ts'
import type { ProviderModel } from './api'
import { assignedReferences } from './projectFrames.ts'
import {
  specFor,
  audioLaneMuted,
  pickedKeys,
  sceneAudioFader,
  selectedKeyImage,
  videoReferenceClip,
  type JobSpec,
  type Project,
  type Scene,
  type Resolution,
  type VideoInput,
  type WorkMode,
} from './model.ts'

export type VideoChoices = Partial<
  Pick<JobSpec, 'inputMode' | 'model' | 'resolution' | 'seconds' | 'audio' | 'motionReference' | 'useAudioReference' | 'continuityMotion'>
> & { provider?: string; workMode?: WorkMode }
export type VideoPreference = { model: string; inputMode: VideoInput }

export const videoInputLabels: Record<Exclude<VideoInput, 'reference'>, string> = localized({
  frames: 'Описание и ключевые кадры',
  voice: 'Начальный кадр и готовая озвучка',
  video: 'Исходный видеоотрывок',
  audio: 'Кадр и исходная звуковая дорожка',
})
export const selectVideoFrames = 'Добавьте описание сцены, начальный или конечный кадр.'
export const connectVideoProvider = 'Для генерации видео подключите хотя бы одного провайдера.'
export function acceptsTimedReferences(model?: ProviderModel) {
  return !!model?.visualRefs && (!!model.referenceImageRoles || ['runpod/minimax-h3', 'runpod/minimax-h3/references'].includes(model.templateId || model.id))
}
export function hasRouteGuides(project: Project, scene: Scene) {
  return !!project.reshoot && [scene.keys.first, ...(scene.middleKeys || []), scene.keys.last]
    .some((key) => key.continuity?.image && key.continuity.image === key.originalImage)
}
export function acceptsContinuityMotion(project: Project, scene: Scene) {
  return hasRouteGuides(project, scene) && !!scene.source && Math.abs(scene.source.duration - scene.seconds) <= .001
}
export function frameContract(model: ProviderModel, frameCount = 0, needsPhoto = false) {
  if (model.referenceOpeningField)
    return tr('При наличии других референсов H3 Max может закрепить крайние кадры. Остальные выбранные изображения получает с описанием их роли и времени.')
  if (model.referenceImageRoles)
    return tr('H3 получает выбранные кадры как ориентиры композиции с таймкодами, а изображения персонажей, окружения и реквизита — с описанием их роли.')
  if (acceptsTimedReferences(model))
    return tr('Ключевые кадры задают композицию в выбранные моменты. Референсы сцены задают внешность персонажей, окружение, реквизит и стиль.')
  if (model.fixedReferenceAudio)
    return tr('Кадры необязательны. Можно задать начальный кадр, конечный или оба.')
  if ((model.templateId || model.id) === 'runpod/wan-2.2-i2v-a14b')
    return tr('Нужен начальный кадр. Конечный кадр задаёт позу в конце сцены. Звук воспроизводится с таймлайна.')
  if (model.referenceFrames)
    return tr('Vidu Q4 получает отмеченные кадры как пронумерованные референсы в порядке сцены.')
  if (model.id.startsWith('viduq3-')) {
    if (frameCount === 1) return tr('Vidu получит один начальный кадр.')
    if (frameCount === 2) return tr('Vidu получит начальный и конечный кадры.')
  }
  if ((model.selectionLimit || 0) > 2)
    return tr('Крайние кадры и дополнительные референсы передаются в отдельных полях модели.')
  return model.maxImages === 1
    ? tr('Модель получает начальный кадр.')
    : needsPhoto ? tr('Модель получает описание и один или два ключевых кадра.') :
      tr('Можно использовать описание сцены, один кадр или пару кадров.')
}
const catalogMode = { frames: 'frames-to-video', video: 'video-to-video', audio: 'audio-to-video', voice: 'audio-to-video', reference: 'reference-to-video' }
const isConnectedVideoModel = (model: ProviderModel) => model.configured && !['local', 'comfyui'].includes(model.provider)

export function modelsForInput(catalog: ProviderModel[], mode: VideoInput) {
  return catalog.filter((model) => isConnectedVideoModel(model) && model.modes?.includes(catalogMode[mode]) && (mode === 'voice' || !model.speechOnly))
}

export function modelsForWorkMode(catalog: ProviderModel[], mode: WorkMode) {
  return catalog.filter((model) => isConnectedVideoModel(model) && model.workModes?.includes(mode))
}

export function workVideoInput(mode: WorkMode, model: ProviderModel | undefined): VideoInput {
  if (mode === 'photo-prompt')
    return model?.modes?.includes('reference-to-video') && !model.modes.includes('frames-to-video') ? 'reference' : 'frames'
  if (mode === 'photo-audio-video-prompt' || model?.modes?.includes('reference-to-video')) return 'reference'
  return mode === 'photo-video-prompt' ? 'video' : 'voice'
}

export function defaultVideoInput(model: ProviderModel): VideoInput {
  if (model.modes?.includes('frames-to-video')) return 'frames'
  return model.modes?.includes('video-to-video') ? 'video' : model.speechOnly ? 'voice' : 'audio'
}

export function findVideoModel(models: ProviderModel[], id: string | undefined) {
  return id ? models.find((model) => model.id === id || model.aliases?.includes(id)) : undefined
}

export function chooseVideoModel(
  models: ProviderModel[],
  selected: string | undefined,
  preferred: string,
  provider?: string,
) {
  const connected = models.filter((model) => model.configured)
  const group = provider ? connected.filter((model) => model.provider === provider) : connected
  const available = group.length ? group : connected
  return (
    findVideoModel(available, selected) ||
    findVideoModel(available, preferred) ||
    available.find((model) => model.provider === 'runpod') ||
    available[0]
  )
}

export function modelResolution(model: ProviderModel | undefined, requested: Resolution) {
  return model?.resolutions?.includes(requested) ? requested : model?.resolutions?.[0] || requested
}

export function durationLimit(model: ProviderModel) {
  return model.durations?.length ? Math.max(...model.durations) : model.maxSeconds ?? Infinity
}

export function isRunpodH3(model: ProviderModel) {
  const template = model.templateId || model.id
  return model.provider === 'runpod' && (template === 'runpod/minimax-h3' || template === 'runpod/minimax-h3/references')
}

function videoModelForResolution(model: ProviderModel, resolution: Resolution): ProviderModel {
  const limit = model.maxSecondsByResolution?.[resolution]
  if (limit === undefined) return model
  return { ...model, maxSeconds: Math.min(model.maxSeconds ?? limit, limit),
    durations: model.durations?.filter((value) => value <= limit) }
}

export function suggestedSeconds(model: ProviderModel | undefined, seconds: number, cover = false) {
  if (model?.durations?.length) {
    if (cover) return model.durations.find((value) => value >= seconds) ?? durationLimit(model)
    return model.durations.reduce((best, value) =>
      Math.abs(value - seconds) < Math.abs(best - seconds) ? value : best,
    )
  }
  const value = model?.integerSeconds ? Math.ceil(seconds - 0.00001) : seconds
  return Math.max(model?.minSeconds ?? 1, Math.min(model?.maxSeconds ?? 86400, value))
}

export function acceptsAudioReference(mode: VideoInput, workMode: WorkMode | undefined, model?: ProviderModel) {
  return !!model && (mode === 'voice' || mode === 'audio' || mode === 'frames' && !workMode ||
    mode === 'reference' && workMode !== 'photo-prompt' && workMode !== 'photo-video-prompt' && !!model.referenceFields?.[2])
}

export function modelAudioChoice(model: ProviderModel | undefined, workMode: WorkMode | undefined, requested?: boolean, hasRecording = false) {
  const audio = model?.modelAudio
  if (!audio || audio.withoutReference && (hasRecording || workMode === 'photo-audio')) return undefined
  return requested ?? (workMode || model.provider !== 'vidu' ? audio.default : false)
}

function acceptsTextWithoutFrames(model: ProviderModel | undefined, mode: VideoInput) {
  return !!model?.modes?.includes('text-to-video') &&
    (mode === 'frames' || mode === 'reference' && !!model.audioReferenceWithoutFrames)
}

export function referenceTrackMuted(project: Project, scene: Scene, mode: VideoInput) {
  const origin = mode === 'audio'
  const lane = origin ? 'effects' : 'voice'
  const fader = sceneAudioFader(scene, lane)
  const track = scene.mix[origin ? 'origin' : 'voice']
  return audioLaneMuted(project.audioMuted, lane) || fader.muted || !fader.gain || track.muted || !track.gain ||
    (origin && !!project.audioMuted?.source)
}

export function videoSetup(
  project: Project,
  scene: Scene,
  catalog: ProviderModel[],
  preferred: string,
  choices: VideoChoices,
) {
  const workMode = project.workMode
  const legacy: VideoInput = choices.inputMode === 'voice' ? 'voice' : scene.source
    ? choices.inputMode || (project.mode === 'edit' ? 'video' : 'frames') : 'frames'
  const allowed = project.reshoot ? catalog.filter(isRunpodH3) : catalog
  const models = workMode ? modelsForWorkMode(allowed, workMode) : modelsForInput(allowed, legacy)
  const selected = chooseVideoModel(models, choices.model, preferred, choices.provider)
  const resolution = modelResolution(selected, choices.resolution || project.resolution)
  const model = selected && videoModelForResolution(selected, resolution)
  const mode = workMode ? workVideoInput(workMode, model) : legacy
  const reference = workMode?.includes('video') ? videoReferenceClip(scene) : undefined
  const recordingOnly = workMode === 'photo-audio' && !!model?.fixedReferenceAudio
  const alongRoute = hasRouteGuides(project, scene)
  const sourceMotionAvailable = acceptsContinuityMotion(project, scene)
  const adjustableDuration = !alongRoute && (mode === 'frames' ||
    mode === 'reference' && !(reference && model?.referenceSetsDuration) && !recordingOnly)
  const layer = scene.mix.voice
  const showsAudioReference = acceptsAudioReference(mode, workMode, model)
  const audioReferenceMuted = referenceTrackMuted(project, scene, mode)
  const useAudioReference = showsAudioReference && !audioReferenceMuted && choices.useAudioReference !== false
  const usesVoiceDuration = mode === 'voice' || recordingOnly || (useAudioReference && mode === 'frames' && !workMode && !!layer.url)
  const legacyViduVoice = !workMode && mode === 'frames' && model?.provider === 'vidu' && usesVoiceDuration
  const keepsSourceAudio = model?.referenceFields?.[1] === 'ref_videos' && reference && scene.source &&
    reference.url === scene.source.url && reference.start === scene.source.start && reference.duration === scene.source.duration
  const modelAudio = keepsSourceAudio ? undefined : modelAudioChoice(model, workMode, choices.audio, useAudioReference && !!layer.url)
  const recording = scene.voiceover?.track === layer.url ? scene.voiceover : undefined
  const automaticSeconds = usesVoiceDuration || (useAudioReference && !!layer.url && !!model?.referenceAudioSetsMinimum &&
    !recording?.lines.length && choices.seconds === undefined)
  const voiceSeconds = useAudioReference && (usesVoiceDuration || model?.referenceAudioSetsMinimum) && recording?.lines.length
    ? recording.seconds : undefined
  const sceneSeconds = alongRoute ? scene.seconds
    : recordingOnly ? Math.max(model?.minSeconds ?? 0, voiceSeconds ?? scene.seconds) : mode === 'voice' ? voiceSeconds ?? scene.seconds
    : !adjustableDuration && (reference ?? scene.source) ? (reference ?? scene.source)!.duration : Math.max(scene.seconds, voiceSeconds ?? 0)
  const seconds = alongRoute ? suggestedSeconds(model, sceneSeconds, true) : !adjustableDuration ? sceneSeconds
    : usesVoiceDuration ? suggestedSeconds(model, sceneSeconds, true) : choices.seconds ?? suggestedSeconds(model, sceneSeconds, !!voiceSeconds)
  const previous = project.scenes[project.scenes.findIndex((s) => s.id === scene.id) - 1]
  const previousTake = previous?.takes.find((t) => t.id === previous.takeId)
  const motionAvailable = !workMode && mode === 'frames' && !!previousTake && previousTake.duration >= 3 &&
    !!selectedKeyImage(scene, 'first') && selectedKeyImage(scene, 'first') === selectedKeyImage(previous, 'last')
  const spec = {
    ...specFor(project, scene, model?.id || '', seconds, mode),
    resolution,
    useAudioReference,
    audio: legacyViduVoice ? false : modelAudio,
    motionReference: motionAvailable && model?.motionReference && choices.motionReference || undefined,
    continuityMotion: sourceMotionAvailable ? choices.continuityMotion !== false : undefined,
  }
  if (acceptsTimedReferences(model))
    spec.refs = [...new Set([...spec.refs, ...assignedReferences(scene).map((reference) => reference.image)])]
  const slots = (['first', 'last'] as const).slice(0, model?.maxImages ?? 2)
  if ((mode === 'frames' || workMode && (mode === 'video' || mode === 'reference')) &&
      slots.length === 1 && !spec.start && spec.end) slots[0] = 'last'
  if (!slots.includes('last')) spec.end = ''
  if (!slots.length) spec.start = ''
  const capacity = model?.maxImages ?? 2
  let limit = model?.selectionLimit ?? Math.min(8, capacity)
  if (model?.referenceFrames) limit = Math.min(limit, capacity - spec.refs.length)
  if (model?.combinedImageLimit)
    limit = Math.min(limit, model.combinedImageLimit - spec.refs.length)
  if (model?.provider === 'runware' && mode === 'frames')
    limit = Math.min(limit, capacity + Math.max(0, (model.visualRefs || 0) - spec.refs.length))
  limit = Math.max(0, limit)
  const explicit = !!scene.middleKeys && capacity > 0 && !(mode === 'voice' && capacity === 1)
  const frames = explicit
    ? pickedKeys(scene).map((k) => k.image)
    : [spec.start, spec.end].filter(Boolean)
  if (explicit) {
    spec.frameImages = frames
    if (!(frames.length === 1 && spec.end && !spec.start)) {
      spec.start = frames[0] || ''
      spec.end = frames.length > 1 ? frames.at(-1)! : ''
    }
  }
  const hasReferenceInput = mode === 'reference' && !!model?.visualRefs && spec.refs.length > 0
  const minimum =
    workMode ? Number(!acceptsTextWithoutFrames(model, mode) && !hasReferenceInput) : mode === 'video'
      ? Number(!!(model?.referenceOnly || model?.sourceImages === 'referenceImages'))
      : mode === 'frames' ? 0 : 1
  const hasDescription = !!(scene.script.trim() || scene.direction?.action?.trim() ||
    scene.keys.first.prompt?.trim() || scene.keys.last.prompt?.trim())
  const allowsFrameOnly = workMode === 'photo-prompt' || workMode === 'photo-audio-prompt'
  const missingKeys = workMode ? frames.length < minimum || mode === 'voice' && !spec.start :
    mode === 'frames' ? !hasDescription && !frames.length :
    explicit ? frames.length < minimum : minimum > 0 && !spec.start
  const textOnly = (mode === 'frames' || allowsFrameOnly) && !frames.length && hasDescription
  const endOnly = (mode === 'frames' || mode === 'reference' && !!model?.fixedReferenceAudio) && !spec.start && !!spec.end
  const supports = (m: ProviderModel) =>
    sceneSeconds <= durationLimit(videoModelForResolution(m, modelResolution(m, resolution))) &&
    (!textOnly || acceptsTextWithoutFrames(m, workMode ? workVideoInput(workMode, m) : mode) ||
      (workMode ? workVideoInput(workMode, m) : mode) === 'reference' && !!m.visualRefs && spec.refs.length > 0 ||
      !workMode && m.referenceFrames && spec.refs.length > 0) && (!endOnly || !!m.endOnlyMode)
  const alternative = model && !supports(model) ? models.find((m) => supports(m) && m.provider === model.provider) ||
    models.find(supports) : undefined
  const combinedLimit = model?.combinedImageLimit || (model?.referenceFrames ? capacity : undefined)
  const needsProvider = !allowed.some(isConnectedVideoModel)
  let problem = ''
  if (needsProvider) problem = tr(connectVideoProvider)
  else if (!model) problem = tr('Для этого режима нет подключённых видеомоделей.')
  else if (model && (!usesVoiceDuration || voiceSeconds !== undefined) && sceneSeconds > durationLimit(model))
    problem = model.maxSecondsByResolution?.[resolution] !== undefined
      ? tr('Сцена {0} с · лимит профиля для {1} — {2} с.', sceneSeconds, resolution, durationLimit(model))
      : tr('Сцена {0} с · у модели максимум {1} с.', sceneSeconds, durationLimit(model))
  else if (project.reshoot && (!selectedKeyImage(scene, 'first') || !selectedKeyImage(scene, 'last')))
    problem = tr('Выберите начальный и конечный кадры в целевом стиле.')
  else if (model?.visualRefs && spec.refs.length > model.visualRefs)
    problem = tr('Лимит референсов для этой модели — {0}. Сейчас выбрано {1}.', model.visualRefs, spec.refs.length)
  else if (combinedLimit && frames.length + spec.refs.length > combinedLimit)
    problem = tr('Выберите до {0} изображений вместе с кадрами сцены.', combinedLimit)
  else if (explicit && frames.length > limit)
    problem = tr('Количество кадров для модели — {0}. Сейчас выбрано {1}.', minimum === limit ? limit : minimum + '–' + limit, frames.length)
  else if (missingKeys) problem = workMode ? tr('Добавьте ключевой кадр.') :
    mode === 'frames' ? tr(selectVideoFrames) : tr('Добавьте начальный кадр.')
  else if (recordingOnly && !(useAudioReference && layer.url))
    problem = tr('Добавьте запись и включите дорожку «Речь».')
  else if (workMode && workMode !== 'photo-audio' && !hasDescription && !(allowsFrameOnly && frames.length) &&
    !(mode === 'reference' && model?.fixedReferenceAudio && useAudioReference && layer.url))
    problem = allowsFrameOnly ? tr(selectVideoFrames) : tr('Добавьте описание сцены.')
  else if (workMode?.includes('video') && !reference) problem = tr('Добавьте видео-референс сцены.')
  else if (mode === 'audio' && scene.dialogue?.status === 'no_audio')
    problem = tr('В исходном отрывке нет звуковой дорожки.')
  else if (!usesVoiceDuration && !supports(model)) problem = endOnly ? tr('Выберите модель с поддержкой одного конечного кадра.') : tr('Выберите модель для генерации по описанию.')
  else if (
    !usesVoiceDuration && (!Number.isFinite(seconds) ||
    seconds <= 0 ||
    (model.durations && !model.durations.includes(seconds)) ||
    seconds < (model.minSeconds ?? 0) ||
    seconds > (model.maxSeconds ?? Infinity) ||
    (model.integerSeconds && !Number.isInteger(seconds)))
  )
    problem =
      !adjustableDuration
        ? tr('Длительность исходного отрывка не подходит выбранной модели.')
        : tr('Выберите длительность, которую поддерживает модель.')
  return { models, model, mode, slots, spec, frames, limit, minimum, problem, missingKeys, needsProvider, alternative, endOnly, motionAvailable, sourceMotionAvailable, usesVoiceDuration, automaticSeconds, adjustableDuration, reference, showsAudioReference, audioReferenceMuted, showsModelAudio: modelAudio !== undefined && !legacyViduVoice }
}
