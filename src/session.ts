import { tr } from './i18n.ts'
import { createContext, useContext } from 'react'
import { audioLaneNames, frameLabel, timelineKeys, type AudioLane, type Basis, type FrameTarget, type Job, type JobSpec, type Project, type Scene, type SceneVoice, type Workspace } from './model'
import type { AssistantCard } from './assistantContext'
import type { Commit } from './storage'
import type { projectGenerationJobs } from './generationActivity'
import type { Receipt, useCatalog } from './api'
import type { videoSetup, VideoChoices, VideoPreference } from './videoGeneration'
import type { ReferencePlacement } from './projectFrames'

export type PanelName =
  | 'projects'
  | 'new'
  | 'wizardStart'
  | 'wizard'
  | 'prompts'
  | 'add'
  | 'scene'
  | 'script'
  | 'sources'
  | 'continuity'
  | 'motion'
  | 'director'
  | 'review'
  | 'contactSheet'
  | 'visuals'
  | 'styles'
  | 'sketch'
  | 'frame'
  | 'generate'
  | 'batchImages'
  | 'batchVideos'
  | 'batchVoice'
  | 'generateAudio'
  | 'mixTracks'
  | 'ready'
  | 'queue'
  | 'balances'
  | 'log'
  | 'system'
  | 'settings'
  | 'export'
  | 'audio'
  | 'monitor'
export type Panel = {
  kind: PanelName
  stage?: 'finish' | 'check'
  scriptTab?: 'dialogue'
  slot?: FrameTarget
  side?: Basis
  scope?: 'project' | 'scene'
  audioLane?: AudioLane
  speechSource?: 'dialogue' | 'mounted'
  synthesis?: SceneVoice['synthesis']
  jobId?: string
  queueTab?: 'jobs' | 'exports'
  folderId?: string
  frameIndex?: number
  frameAt?: number
  continuityOnly?: boolean
  openingSceneIds?: string[]
}
export type Point = { id: string; fraction: number; basis?: Basis; serial: number }
export const referencesTitle = 'Референсы'

export function panelTitle(panel: Panel, s?: Scene, manualOnly = false) {
  const slot = panel.slot || 'first'
  const audioTitle = panel.audioLane && audioLaneNames[panel.audioLane]
  const titles: Record<PanelName, string> = {
    projects: tr('Проекты'),
    new: tr('Новый проект'),
    wizardStart: tr('Мастер контента'),
    wizard: tr('Мастер контента'),
    prompts: tr('Редактор промптов'),
    add: tr('Добавить сцену'),
    scene: tr('Параметры сцены'),
    script: tr('Сценарий сцены'),
    sources: tr('Кадры для видео'),
    continuity: tr('Маршрут и персонажи'),
    motion: tr('Схема движения'),
    director: tr('Режиссёр'),
    review: tr('Проверка монтажа'),
    contactSheet: tr('Контактный лист'),
    visuals: tr(referencesTitle),
    styles: tr('Библиотека стилей'),
    sketch: tr('Эскиз пользователя'),
    frame: s && slot.startsWith('middle:') ? (timelineKeys(s).find((key) => key.slot === slot)?.label || frameLabel(slot)) : frameLabel(slot),
    generate: tr('Генерация видео'),
    batchImages: panel.openingSceneIds ? tr('Начальные кадры с персонажами') : panel.continuityOnly ? tr('Опоры маршрута') : tr('Кадры для таймлайна'),
    batchVideos: tr('Видео для таймлайна'),
    batchVoice: tr('Аудио для таймлайна'),
    generateAudio: audioTitle ? tr('Генерация · ') + audioTitle : tr('Генерация аудио'),
    mixTracks: audioTitle ? tr('Сведение · ') + audioTitle : tr('Сведение дорожек'),
    ready: s?.takes.length ? tr('Готовое видео') : tr('Видео сцены'),
    queue: manualOnly ? tr('Очередь монтажа') : tr('Очередь генераций'),
    balances: tr('Балансы моделей'),
    log: tr('Журнал действий'),
    system: tr('О системе'),
    settings: tr('Настройки студии'),
    export: tr('Экспорт'),
    audio: audioTitle || tr('Готовое аудио'),
    monitor: panel.side === 'source' ? tr('Исходник') : tr('Результат'),
  }
  return titles[panel.kind]
}

export function isStudioSection(kind?: PanelName) {
  return (
    !!kind &&
    [
      'projects',
      'new',
      'wizardStart',
      'wizard',
      'prompts',
      'contactSheet',
      'director',
      'visuals',
      'styles',
      'queue',
      'balances',
      'log',
      'system',
      'settings',
    ].includes(kind)
  )
}
export type ModelPreference = { imageModel: string }
export function startingPoint(p: Project): Point {
  const route = location.hash.split('/')
  const basis = p.mode === 'create' ? 'result' : 'source'
  if (route[1] === p.id && route[2] === 's' && p.scenes.some((s) => s.id === route[3]))
    return { id: route[3], fraction: 0, basis, serial: 0 }
  try {
    const value = JSON.parse(sessionStorage.getItem('kontrplan.cursor.' + p.id) || 'null')
    if (
      value &&
      p.scenes.some((s) => s.id === value.id) &&
      ['source', 'result'].includes(value.basis) &&
      Number.isFinite(value.fraction)
    ) {
      return {
        id: value.id,
        basis: value.basis,
        fraction: Math.min(1, Math.max(0, value.fraction)),
        serial: 0,
      }
    }
  } catch {
    /* Storage can be unavailable in private browsing. */
  }
  if (p.id === 'last-train' && p.scenes.some((s) => s.id === 'scene-2'))
    return { id: 'scene-2', fraction: 0.2, serial: 0 }
  return { id: p.scenes[0]?.id || '', fraction: 0, basis, serial: 0 }
}
export type Session = {
  manualOnly: boolean
  videoImport: boolean
  imageGenerationIssue: string
  w: Workspace
  p: Project
  s?: Scene
  panel: Panel | null
  openingProject?: string
  askDirector: (message: string) => void
  assistantCard?: AssistantCard
  selectAssistantCard: (card?: AssistantCard) => void
  referencePlacement: ReferencePlacement | null
  pickReferenceTarget: (placement: ReferencePlacement) => void
  point: Point
  generationJobs: ReturnType<typeof projectGenerationJobs>
  frameAttempts: ReturnType<typeof projectGenerationJobs>
  videoAttempts: ReturnType<typeof projectGenerationJobs>
  audioAttempts: ReturnType<typeof projectGenerationJobs>
  generationQueued: (receipt: Receipt) => Promise<void>
  commit: Commit
  refresh: () => Promise<void>
  open: (p: Panel) => void
  close: () => void
  toast: (s: string, error?: boolean) => void
  jump: (id: string, fraction?: number, basis?: Basis) => void
  follow: (id: string) => void
  changeProject: (fn: (p: Project, w: Workspace) => Project, event?: string, detail?: string, projectId?: string) => Promise<void>
  changeScene: (id: string, patch: Partial<Scene>, event?: string, input?: boolean) => Promise<void>
  selectAudioVersion: (scene: Scene, jobId: string, previous: string) => Promise<void>
  queue: (spec: JobSpec, scene?: Scene, options?: { retryJobId?: string; planToken?: string }) => Promise<string | undefined>
  catalog: ReturnType<typeof useCatalog>
  rememberModel: (choice: ModelPreference) => void
  videoPreference?: VideoPreference
  rememberVideoPreference: (choice: VideoPreference) => void
  videoSettings: (scene: Scene) => ReturnType<typeof videoSetup>
  editVideoSettings: (scene: Scene, patch: VideoChoices) => void
  generateVideo: (scene: Scene, fromSettings?: boolean, planToken?: string) => Promise<string | undefined>
  retryAudio: (scene: Scene, lane?: AudioLane) => Promise<void>
  stopJobs: (jobs: Job[]) => Promise<boolean>
  stoppingJobs: ReadonlySet<string>
  isSubmitting: (sceneId: string, target: FrameTarget | 'video' | 'audio') => boolean
}
export const StudioContext = createContext<Session | null>(null)
export function useStudio() {
  const session = useContext(StudioContext)
  if (!session) throw Error(tr('Редактор не открыт'))
  return session
}
