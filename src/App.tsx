import { systemMessage, tr } from './i18n.ts'
import { lazy, Suspense, useCallback, useDeferredValue, useEffect, useMemo, useRef, useState } from 'react'
import {
  Activity,
  BadgeDollarSign,
  Bot,
  Check,
  ChevronRight,
  CircleAlert,
  CircleHelp,
  Clapperboard,
  Video,
  FolderClosed,
  Images,
  Layers3,
  ListVideo,
  NotebookText,
  Palette,
  Settings as SettingsIcon,
  Unplug,
  Upload,
  X,
} from 'lucide-react'
import { useWorkspace, type Commit } from './storage'
import {
  blankProject,
  updateScene,
  type AudioLane,
  type Job,
  type JobSpec,
  type Project,
  type Scene,
  type Workspace,
  type Basis,
  type VideoInput,
} from './model'
import {
  StudioContext,
  isStudioSection,
  referencesTitle,
  startingPoint,
  type ModelPreference,
  type Panel,
  type Point,
  type Session,
} from './session'
import { Button, Glyph, IconButton } from './components/UI'
import { HistoryToolbar } from './components/HistoryToolbar'
import { Assistant } from './features/Assistant'
import { Panels } from './features/Panels'
import { api, notifyWorkspace, requestJobStop, useCatalog, type Catalog, type Receipt, submitJobs } from './api'
import { currentAssistantCard, type AssistantCard } from './assistantContext'
import { isActiveJob, jobErrorMessage, newVideoFailures, projectGenerationJobs, retryableAudioJobs } from './generationActivity'
import { chooseVideoModel, defaultVideoInput, findVideoModel, modelsForInput, modelsForWorkMode, videoInputLabels, videoSetup, workVideoInput, type VideoChoices, type VideoPreference } from './videoGeneration'
import { currentPage, navigate, openCatalog, useStudioPage, type StudioPage } from './navigation'
import { useExportDownloads } from './projectExports'
import { useProjectHistory, type ProjectHistory } from './useProjectHistory'
import { sceneEdit, type AudioSelection } from './projectHistory'

const studioMark = '/mark.svg?v=2'
const emptyLibrary = { ...blankProject('', 'create'), id: '' }
const Editor = lazy(() => import('./features/Editor').then(
  ({ Editor }) => ({ default: Editor }),
  () => ({ default: () => <div className="editor-load-error" role="alert">
    <p>{tr('Монтаж не загрузился.')}</p>
    <Button onClick={() => location.reload()}>{tr('Обновить страницу')}</Button>
  </div> }),
))

function SignIn() {
  const [password, set] = useState(''),
    [error, fail] = useState('')
  return (
    <form
      className="login-form"
      onSubmit={async (e) => {
        e.preventDefault()
        try {
          await api('session', { password })
          fail('')
          notifyWorkspace()
        } catch (e) {
          fail((e as Error).message)
        }
      }}
    >
      <label>
        {tr('Пароль студии')}
        <input
          autoFocus
          type="password"
          required
          autoComplete="current-password"
          value={password}
          onChange={(e) => set(e.target.value)}
        />
      </label>
      <Button primary type="submit">
        {tr('Войти')}
      </Button>
      {error && <p className="error">{systemMessage(error)}</p>}
    </form>
  )
}
const assistantOpenKey = 'kontrplan.assistant.open'

export function App() {
  const { state: w, manualOnly, videoImport, commit, error, refresh } = useWorkspace()
  useExportDownloads(w?.jobs)
  const [assistantOpen, setAssistantVisible] = useState(() => {
    try {
      return sessionStorage.getItem(assistantOpenKey) === '1'
    } catch {
      return false
    }
  })
  const setAssistantOpen = useCallback((open: boolean) => {
    setAssistantVisible(open)
    try {
      if (open) sessionStorage.setItem(assistantOpenKey, '1')
      else sessionStorage.removeItem(assistantOpenKey)
    } catch {}
  }, [])
  const [notice, setNotice] = useState({ text: '', error: false, nonce: 0 })
  const toast = useCallback((text: string, error = false) => {
    setNotice((n) => ({ text, error, nonce: n.nonce + 1 }))
  }, [])
  const previousJobs = useRef<Workspace['jobs'] | undefined>(undefined)
  useEffect(() => {
    if (!notice.text) return
    const timer = setTimeout(() => toast(''), notice.error ? 8000 : 4300)
    return () => clearTimeout(timer)
  }, [notice, toast])
  useEffect(() => {
    if (!w) return
    const previous = previousJobs.current
    previousJobs.current = w.jobs
    if (!previous || previous === w.jobs) return
    const failures = newVideoFailures(previous, w.jobs)
    if (failures.length === 1) {
      const [job] = failures
      const project = w.projects.find((p) => p.id === job.projectId)
      toast([project?.name, job.name, jobErrorMessage(job) || tr('Ошибка генерации видео.')].filter(Boolean).join(' · '), true)
    } else if (failures.length > 1) {
      toast(tr('Ошибок генерации видео · ') + failures.length + tr('. Подробности в очереди генераций.'), true)
    }
  }, [w, toast])
  const [pendingModel, setPendingModel] = useState<ModelPreference>()
  const modelWrites = useRef(Promise.resolve())
  function rememberModel(choice: ModelPreference) {
    setPendingModel(choice)
    // Rapid changes in different panels must reach the workspace in selection order.
    modelWrites.current = modelWrites.current.then(async () => {
      try {
        await commit((old) => ({ ...old, prefs: { ...old.prefs, ...choice } }))
      } catch {
        // useWorkspace exposes the save error in the header.
      } finally {
        setPendingModel((old) => old === choice ? undefined : old)
      }
    })
  }
  const route = useStudioPage()
  const deferredRoute = useDeferredValue(route)
  const opening = route.projectId && deferredRoute.section?.kind === 'projects' && route !== deferredRoute ? route : undefined
  const page = opening ? deferredRoute : route
  const [slowOpening, setSlowOpening] = useState<StudioPage>()
  useEffect(() => {
    if (!opening) return
    const timer = window.setTimeout(() => setSlowOpening(opening), 2000)
    return () => window.clearTimeout(timer)
  }, [opening])
  const history = useProjectHistory(commit, page.projectId)
  useEffect(() => {
    if (route.section?.kind === 'projects' && location.hash.startsWith('#p/')) {
      navigate(route, true)
      return
    }
    if (!w || location.hash) return
    const id = w.projects.find((project) => project.id === w.active)?.id || w.projects[0]?.id
    if (id) navigate({ projectId: id }, true)
    else openCatalog()
  }, [w, route])
  if (!w || error === 'Войдите в студию.' || error === 'Неверный пароль.')
    return (
      <main className="boot">
        <img src={studioMark} alt="" />
        <h1>{tr('JetDraft')}</h1>
        {error === 'Неверный пароль.' || error === 'Войдите в студию.' ? (
          <SignIn />
        ) : (
          <p>{systemMessage(error) || tr('Открываем монтажную…')}</p>
        )}
      </main>
    )
  const p = w.projects.find((project) => project.id === page.projectId) || emptyLibrary
  const openingProject = opening && slowOpening === opening
    ? w.projects.find((project) => project.id === opening.projectId)?.name : undefined
  return (
    <Suspense fallback={<main className="boot"><img src={studioMark} alt="" /><h1>{tr('JetDraft')}</h1></main>}>
      <Studio
        key={p.id}
        {...{ p, page, manualOnly, videoImport, commit, error, refresh, rememberModel, toast, history, openingProject }}
        assistantOpen={!manualOnly && assistantOpen}
        setAssistantOpen={setAssistantOpen}
        notice={notice}
        w={{ ...w, prefs: { ...w.prefs, ...pendingModel } }}
      />
    </Suspense>
  )
}
function Studio({
  manualOnly,
  videoImport,
  w,
  p,
  page,
  commit,
  error,
  refresh,
  rememberModel,
  notice,
  toast,
  assistantOpen,
  setAssistantOpen,
  history: projectHistory,
  openingProject,
}: {
  manualOnly: boolean
  videoImport: boolean
  w: Workspace
  p: Project
  page: StudioPage
  commit: Commit
  error: string
  refresh: () => Promise<void>
  rememberModel: Session['rememberModel']
  notice: { text: string; error: boolean }
  toast: Session['toast']
  assistantOpen: boolean
  setAssistantOpen: (open: boolean) => void
  history: ProjectHistory
  openingProject?: string
}) {
  const [point, setPoint] = useState<Point>(() => startingPoint(p))
  const assistantTrigger = useRef<HTMLButtonElement>(null)
  const closeAssistant = () => {
    setAssistantOpen(false)
    assistantTrigger.current?.focus({ preventScroll: true })
  }
  const [focus, setFocus] = useState(page.sceneId || point.id)
  const focusRef = useRef(focus)
  const follow = useCallback((id: string) => { focusRef.current = id; setFocus(id) }, [])
  const pendingWizard = !!p.wizard && !p.wizard.approvedAt
  const section = page.projectId && page.projectId !== p.id ? { kind: 'projects' as const }
    : page.section || (!p.id ? { kind: 'projects' as const }
      : pendingWizard ? { kind: 'wizard' as const } : undefined)
  const detail = page.detail
  const panel = detail || section || null
  const assistantScope = JSON.stringify(section || null)
  const [selection, setSelection] = useState<{ scope: string; card: AssistantCard }>()
  const assistantCard = selection?.scope === assistantScope ? currentAssistantCard(p, selection.card) : undefined
  const selectAssistantCard = useCallback((card?: AssistantCard) => {
    if (!manualOnly) setSelection(card && { scope: assistantScope, card })
  }, [assistantScope, manualOnly])
  useEffect(() => {
    setSelection((current) => current?.scope === assistantScope ? current : undefined)
  }, [assistantScope])
  const referencePlacement = page.placement || null
  useEffect(() => {
    const jobId = page.newProjectImportId
    if (!jobId || page.section?.kind !== 'queue' || detail || page.layers || !p.scenes.length) return
    const job = w.jobs.find((item) => item.id === jobId && item.projectId === p.id)
    if (job?.kind !== 'analyze' || job.status !== 'done') return
    if (JSON.stringify(currentPage()) === JSON.stringify(page)) navigate({ projectId: p.id }, true)
  }, [page, detail, p.id, p.scenes.length, w.jobs])
  useEffect(() => {
    if (page.sceneId && page.sceneId !== focusRef.current && p.scenes.some((s) => s.id === page.sceneId)) {
      follow(page.sceneId)
      setPoint((old) => ({ id: page.sceneId!, fraction: 0, serial: old.serial + 1 }))
    }
  }, [page.sceneId, follow, p.id])
  const open = useCallback((next: Panel) => {
    const current = currentPage()
    const base = { projectId: p.id, sceneId: focusRef.current || undefined }
    if (current.projectId === p.id && !current.section && !current.detail && !current.placement && !current.layers)
      navigate(base, true, location.hash)
    if (next.kind === 'projects') {
      openCatalog(false)
      return
    }
    navigate(isStudioSection(next.kind) ? { ...base, section: next }
      : { ...base, section: current.section, detail: next })
  }, [p.id])
  const s = p.scenes.find((s) => s.id === focus) || p.scenes[0]
  const generationJobs = useMemo(() => projectGenerationJobs(w.jobs, p.id), [w.jobs, p.id])
  const frameAttempts = useMemo(() => projectGenerationJobs(w.jobs, p.id, (j) => j.spec.kind === 'image'), [w.jobs, p.id])
  const videoAttempts = useMemo(() => projectGenerationJobs(w.jobs, p.id, (j) => j.spec.kind === 'video' && !j.spec.voiceSync), [w.jobs, p.id])
  const audioAttempts = useMemo(() => projectGenerationJobs(w.jobs, p.id, (j) => j.spec.kind === 'audio'), [w.jobs, p.id])
  const catalog = useCatalog()
  const preferredVideoModel = catalog.value?.defaults.videoModel || w.prefs.model
  const connections = catalog.value?.connections
  const imageReady = catalog.value?.catalog.image.some((model) => model.configured)
  const videoReady = catalog.value?.catalog.video.some((model) => model.configured && model.provider !== 'local')
  const manualMessage = tr('Генерация через API выключена настройкой сервера.')
  const imageGenerationIssue = manualOnly ? manualMessage : catalog.error ||
    (!connections ? tr('Проверяем подключения…') : !imageReady ? tr('Для генерации кадров подключите модель изображений в настройках студии.') : '')
  let connectionNotice = ''
  if (manualOnly) connectionNotice = tr('Генерация через API выключена')
  else if (catalog.error) connectionNotice = tr('Статус API неизвестен')
  else if (connections) {
    if (!Object.values(connections).some(Boolean) && !imageReady && !videoReady && !catalog.value?.assistant?.configured)
      connectionNotice = tr('API не подключён')
    else if (!imageReady) connectionNotice = tr('Нет API изображений')
    else if (!videoReady) connectionNotice = tr('Нет видео-API')
  }
  const [drafts, setDrafts] = useState<Record<string, VideoChoices>>({})
  const videoPreferenceKey = 'kontrplan.video-model.v1.' + p.id
  const [videoPreferences, setVideoPreferences] = useState<Partial<Record<NonNullable<Project['workMode']> | 'legacy', VideoPreference>>>(() => {
    try { return JSON.parse(localStorage.getItem(videoPreferenceKey) || '{}') || {} }
    catch { return {} }
  })
  const videoPreferenceMode = p.workMode || 'legacy'
  const savedPreference = videoPreferences[videoPreferenceMode]
  const videoPreference = savedPreference && typeof savedPreference.model === 'string' &&
    (savedPreference.inputMode === 'reference' || Object.hasOwn(videoInputLabels, savedPreference.inputMode)) ? savedPreference : undefined
  function rememberVideoPreference(choice: VideoPreference) {
    const next = { ...videoPreferences, [videoPreferenceMode]: choice }
    setVideoPreferences(next)
    try { localStorage.setItem(videoPreferenceKey, JSON.stringify(next)) } catch {}
  }
  const inFlight = useRef(new Set<string>())
  const [submitting, setSubmitting] = useState<ReadonlySet<string>>(() => new Set())
  const stopping = useRef(new Set<string>())
  const [stoppingJobs, setStoppingJobs] = useState<ReadonlySet<string>>(() => new Set())
  const showEditor = useCallback(() => {
    if (p.id) navigate({ projectId: p.id, sceneId: focusRef.current || undefined })
  }, [p.id])
  const close = useCallback(() => {
    const current = currentPage()
    const section = current.detail ? current.section : current.section?.kind === 'wizardStart' ? { kind: 'new' as const }
      : current.section?.kind === 'prompts' ? { kind: 'settings' as const }
      : current.section?.kind === 'new' || !p.id ? { kind: 'projects' as const } : undefined
    if (!current.detail && pendingWizard && (!current.section || current.section.kind === 'wizard')) {
      openCatalog(false)
      return
    }
    const target = { projectId: p.id, sceneId: focusRef.current || undefined, section }
    const parent = history.state?.kontrplan?.parent
    const fromGeneration = current.detail && parent === JSON.stringify({ ...target, detail: { kind: 'generate' } })
    if (parent === JSON.stringify(target) || fromGeneration) history.back()
    else navigate(target, true)
  }, [p.id, pendingWizard])
  const jump = useCallback((id: string, fraction = 0, basis?: Basis) => {
    follow(id)
    setPoint((old) => ({ id, fraction, basis, serial: old.serial + 1 }))
  }, [])
  const { change, record } = projectHistory
  const historyError = useCallback((message: string) => toast(message, true), [toast])
  const changeProject = useCallback(
    (fn: (pr: Project, workspace: Workspace) => Project, event?: string, detail = '', projectId = p.id) => change(projectId, fn, event, detail),
    [change, p.id],
  )
  const changeScene = useCallback(
    async (id: string, patch: Partial<Scene>, event?: string, input = true) => {
      await changeProject(
        (project) => updateScene(project, id, patch, input),
        event,
        patch.name || p.scenes.find((x) => x.id === id)?.name,
      )
    },
    [changeProject, p.scenes],
  )
  const selectAudioVersion: Session['selectAudioVersion'] = (scene, jobId, previous) => record(p.id, async () => {
    const result = await api<{ before?: AudioSelection; scene?: AudioSelection }>(
      'projects/' + encodeURIComponent(p.id) + '/scenes/' + encodeURIComponent(scene.id) + '/audio-version',
      { jobId, previous, revision: scene.revision },
    )
    notifyWorkspace()
    await refresh()
    if (result.before && result.scene) return sceneEdit(result.before, result.scene, 'Выбрана версия аудио')
  })
  async function generationQueued(receipt: Receipt) {
    toast(
      receipt.count === 1 ? tr('Задание добавлено в очередь') : tr('Добавлено заданий · ') + receipt.count,
    )
    await refresh()
    if (detail && detail.kind !== 'sources' && page.projectId === currentPage().projectId &&
        JSON.stringify(page) === JSON.stringify(currentPage())) close()
  }
  function videoMode(scene: Scene, models = catalog.value?.catalog.video || []): VideoInput {
    const previous = videoAttempts.get(scene.id)?.video?.spec.inputMode
    const planned = findVideoModel(models.filter((model) => model.configured), p.videoModel)
    const saved = videoPreference?.inputMode || (planned ? previous || defaultVideoInput(planned) : w.prefs.videoInput || previous)
    const choice = saved === 'reference' ? undefined : saved
    if (choice === 'voice') {
      if (scene.mix.voice.url || scene.mix.origin.url || scene.source || drafts[scene.id]?.inputMode === 'voice' || previous === 'voice') return choice
      return scene.source && p.mode === 'edit' ? 'video' : 'frames'
    }
    return scene.source ? choice || (p.mode === 'edit' ? 'video' : 'frames') : 'frames'
  }
  function videoSettings(scene: Scene, models = catalog.value?.catalog.video || []) {
    if (p.workMode) {
      const saved = drafts[scene.id]
      const draft = saved?.workMode === p.workMode ? saved : undefined
      const remembered = findVideoModel(modelsForWorkMode(models, p.workMode), videoPreference?.model)
      const setup = videoSetup(p, scene, models, preferredVideoModel, { model: remembered?.id || p.videoModel })
      if (draft && setup.model && findVideoModel(setup.models, draft.model) === setup.model)
        return videoSetup(p, scene, models, preferredVideoModel, draft)
      return setup
    }
    const inputMode = videoMode(scene, models)
    const previous = videoAttempts.get(scene.id)?.video?.spec
    const draft = drafts[scene.id]
    const available = modelsForInput(models, inputMode)
    const selected = findVideoModel(available, videoPreference?.model)?.id ||
      (p.videoModel ? (previous?.inputMode === inputMode ? previous.model : undefined) || p.videoModel
        : w.prefs.videoInput ? w.prefs.model : previous?.model)
    const model = chooseVideoModel(available, selected, preferredVideoModel)?.id
    const saved =
      previous?.model === model && previous?.inputMode === inputMode ? previous : undefined
    return videoSetup(p, scene, models, preferredVideoModel, {
      resolution: saved?.resolution,
      motionReference: saved?.motionReference,
      seconds: saved?.seconds,
      ...(draft?.model === model && draft?.inputMode === inputMode ? draft : {}),
      model,
      inputMode,
    })
  }
  function editVideoSettings(scene: Scene, patch: VideoChoices) {
    const current = videoSettings(scene)
    const { model = current.spec.model } = patch
    const option = current.models.find((item) => item.id === model)
    const inputMode = p.workMode ? workVideoInput(p.workMode, option) : patch.inputMode ?? current.mode
    const previous = drafts[scene.id]
    const sameModel = previous?.model === model && previous.inputMode === inputMode && previous.workMode === p.workMode
    if (patch.model || patch.inputMode) rememberVideoPreference({ model, inputMode })
    setDrafts((old) => ({
      ...old,
      [scene.id]: {
        resolution: current.spec.resolution,
        seconds: current.spec.seconds,
        audio: sameModel ? previous.audio : undefined,
        motionReference: current.spec.motionReference,
        continuityMotion: current.spec.continuityMotion,
        useAudioReference: previous?.useAudioReference,
        ...patch,
        workMode: p.workMode,
        model,
        inputMode,
      },
    }))
  }
  async function submitSingle(
    input: JobSpec | 'video',
    scene = s,
    { saveProjectResolution, retryJobId, planToken }: { saveProjectResolution?: boolean; retryJobId?: string; planToken?: string } = {},
  ) {
    if (!scene) return
    const target =
      input === 'video' ? 'video' : input.kind === 'image' ? input.slot || 'first' : input.kind
    const key = scene.id + '/' + target
    const blocker = target !== 'audio' ? generationJobs.get(scene.id)?.[target] : undefined
    if (inFlight.current.has(key) || (blocker && !(blocker.recovery && blocker.id === retryJobId))) return
    inFlight.current.add(key)
    setSubmitting(new Set(inFlight.current))
    try {
      const providers = await api<Catalog>('providers')
      let spec: JobSpec
      let automaticallyTimed = false
      if (input === 'video') {
        const settings = videoSettings(scene, providers.catalog.video)
        if (settings.problem) throw Error(settings.problem)
        spec = settings.spec
        automaticallyTimed = settings.automaticSeconds
      } else spec = input
      const group = providers.catalog[spec.kind].filter((m) => m.configured)
      const model =
        group.find((m) => m.id === (spec.model || (spec.kind === 'image' && w.prefs.imageModel))) ||
        (spec.kind === 'image' ? group[0] : undefined)
      if (!model) throw Error(tr('Подключите модель в настройках студии.'))
      const receipt = await submitJobs({
        operation: 'single',
        kind: spec.kind,
        projectId: p.id,
        sceneIds: [scene.id],
        model: model.id,
        revision: scene.revision,
        seconds: automaticallyTimed ? undefined : spec.seconds,
        start: spec.start,
        slot: spec.slot,
        inputMode: spec.inputMode,
        audio: spec.audio,
        motionReference: spec.motionReference,
        continuityMotion: spec.continuityMotion,
        resolution: spec.kind === 'video' ? spec.resolution : undefined,
        useAudioReference: spec.kind === 'video' ? spec.useAudioReference : undefined,
        saveProjectResolution: saveProjectResolution || undefined,
        retryJobId,
        planToken,
      })
      if (input === 'video')
        setDrafts((old) => {
          if (!old[scene.id] || old[scene.id] !== drafts[scene.id]) return old
          const next = { ...old }
          delete next[scene.id]
          return next
        })
      await generationQueued(receipt)
    } catch (e) {
      notifyWorkspace()
      const message = (e as Error).message
      toast(message)
      return message
    } finally {
      inFlight.current.delete(key)
      setSubmitting(new Set(inFlight.current))
    }
  }
  async function retryAudio(scene: Scene, lane?: AudioLane) {
    const key = scene.id + '/audio'
    const jobIds = retryableAudioJobs(audioAttempts.get(scene.id), scene.revision, lane).map((job) => job.id)
    if (!catalog.value?.canRetryAudio || !jobIds.length || inFlight.current.has(key)) return
    inFlight.current.add(key)
    setSubmitting(new Set(inFlight.current))
    try {
      const receipt = await submitJobs({ kind: 'audio-retry', projectId: p.id, sceneId: scene.id, jobIds })
      await generationQueued(receipt)
    } catch (error) {
      notifyWorkspace()
      toast((error as Error).message)
    } finally {
      inFlight.current.delete(key)
      setSubmitting(new Set(inFlight.current))
    }
  }
  async function stopJobs(jobs: Job[]) {
    const targets = jobs.filter((job) => isActiveJob(job) && !stopping.current.has(job.id))
    if (!targets.length) return false
    for (const job of targets) stopping.current.add(job.id)
    setStoppingJobs(new Set(stopping.current))
    try {
      const { count, failed } = await requestJobStop(targets)
      await refresh()
      if (failed) toast(tr('Остановлено · ') + count + tr('. Не удалось остановить · ') + failed)
      else toast(count ? tr('Остановлено заданий · ') + count : tr('Выбранные задания уже завершились'))
      return failed === 0
    } catch (error) {
      notifyWorkspace()
      toast((error as Error).message)
      return false
    } finally {
      for (const job of targets) stopping.current.delete(job.id)
      setStoppingJobs(new Set(stopping.current))
    }
  }
  const session: Session = {
    manualOnly,
    videoImport,
    imageGenerationIssue,
    w,
    p,
    s,
    commit,
    refresh,
    panel,
    openingProject,
    askDirector: (message) => {
      if (currentPage().detail?.kind === 'review') close()
      setAssistantOpen(true)
      window.dispatchEvent(new CustomEvent('kontrplan-director', { detail: message }))
    },
    assistantCard,
    selectAssistantCard,
    referencePlacement,
    pickReferenceTarget: (placement) => {
      jump(placement.sceneId, point.id === placement.sceneId ? point.fraction : 0)
      navigate({ projectId: p.id, sceneId: placement.sceneId, placement })
    },
    open,
    close,
    toast,
    jump,
    follow,
    point,
    changeProject,
    changeScene,
    selectAudioVersion,
    queue: submitSingle,
    catalog,
    rememberModel,
    rememberVideoPreference,
    videoPreference,
    videoSettings,
    editVideoSettings,
    generateVideo: (scene, fromSettings, planToken) => submitSingle('video', scene, { saveProjectResolution: fromSettings, planToken }),
    retryAudio,
    stopJobs,
    stoppingJobs,
    isSubmitting: (sceneId, target) => submitting.has(sceneId + '/' + target),
    generationJobs,
    frameAttempts,
    videoAttempts,
    audioAttempts,
    generationQueued,
  }
  const nav = [
    { kind: 'projects', label: tr('Проекты'), icon: FolderClosed },
    ...(p.id ? [
      { kind: 'director', label: tr('Режиссёр'), icon: Video },
      { kind: 'editor', label: tr('Монтаж'), icon: Clapperboard },
      { kind: 'contactSheet', label: tr('Контактный лист'), icon: Images },
      { kind: 'visuals', label: tr(referencesTitle), icon: Layers3 },
      { kind: 'styles', label: tr('Библиотека стилей'), icon: Palette },
    ] as const : []),
    { kind: 'queue', label: manualOnly ? tr('Очередь монтажа') : tr('Очередь генераций'), icon: ListVideo },
  ] as const
  const aux = [
    { kind: 'balances', label: tr('Балансы моделей'), icon: BadgeDollarSign },
    { kind: 'log', label: tr('Журнал действий'), icon: NotebookText },
    { kind: 'settings', label: tr('Настройки студии'), icon: SettingsIcon },
    { kind: 'system', label: tr('О системе'), icon: CircleHelp },
  ] as const
  const activeNav = section?.kind === 'new' ? 'projects' : section?.kind || 'editor'
  return (
    <StudioContext.Provider value={session}>
      <div className={'app ' + (w.prefs.compact ? 'compact' : '') + (assistantOpen ? ' assistant-open' : '')}>
        <header className="app-header">
          <button
            type="button"
            className="brand"
            onClick={() => open({ kind: 'projects' })}
            aria-label={tr('Открыть проекты')}
            title={tr('Открыть проекты')}
          >
            <img src={studioMark} width="36" height="36" alt="" draggable={false} />
          </button>
          <span className="header-rule" />
          <nav className="crumb">
            <button onClick={() => open({ kind: 'projects' })}>
              <Glyph icon={FolderClosed} /> <span>{tr('Проекты')}</span>
            </button>
            {p.id && (
              <>
                <Glyph icon={ChevronRight} size={13} />
                <button className="project-name" title={pendingWizard ? tr('Открыть мастер проекта') : tr('Открыть монтаж проекта')} onClick={showEditor}>
                  <span>{p.name}</span>
                </button>
              </>
            )}
          </nav>
          <div className="header-end">
            {connectionNotice && (
              <button
                className="connection-notice"
                title={manualOnly ? manualMessage : connectionNotice + tr(' · Открыть настройки подключений')}
                onClick={() => open({ kind: 'settings' })}
              >
                <Glyph icon={Unplug} size={15} />
                {connectionNotice}
              </button>
            )}
            {(error || notice.text) && (
              <div className={'toast' + (notice.error ? ' bad' : '')} role="status">
                <Glyph icon={notice.error ? CircleAlert : error ? Activity : Check} />
                <span>{(notice.error && notice.text) || error || notice.text}</span>
                {(!error || notice.error) && (
                  <IconButton label={tr('Скрыть сообщение')} icon={X} onClick={() => toast('')} />
                )}
              </div>
            )}
            <span
              className={'save ' + (error ? 'bad' : '')}
              title={error || tr('Проект сохранён на сервере')}
            >
              <Glyph icon={error ? Activity : Check} size={14} />
              {error ? tr('Ошибка сохранения') : tr('Сохранено')}
            </span>
            {p.id && <HistoryToolbar {...projectHistory} shortcuts={!panel && !referencePlacement}
              onError={historyError} />}
            {p.id && section?.kind !== 'director' && <Button className="director-toggle" icon={Video}
              onClick={() => open({ kind: 'director' })}>{tr('Режиссёр')}</Button>}
            {p.id && <Button className="export-toggle" title={tr('Экспорт')} icon={Upload} onClick={() => open({ kind: 'export' })}>
              {tr('Экспорт')}
            </Button>}
            {!manualOnly && (
              <Button
                icon={Bot}
                className="assistant-toggle"
                ref={assistantTrigger}
                aria-label={tr('ИИ-помощник')}
                aria-expanded={assistantOpen}
                aria-controls="studio-assistant"
                onClick={() => assistantOpen ? closeAssistant() : setAssistantOpen(true)}
              >
                <span>{tr('ИИ-помощник')}</span>
              </Button>
            )}
          </div>
        </header>
        <nav className="rail" aria-label={tr('Разделы студии')}>
          <div>
            {nav.map((item) => (
              <IconButton
                key={item.kind}
                label={item.label}
                icon={item.icon}
                active={activeNav === item.kind}
                aria-current={activeNav === item.kind ? 'page' : undefined}
                onClick={() =>
                  item.kind === 'editor'
                    ? showEditor()
                    : open({ kind: item.kind, scope: 'project' })
                }
              />
            ))}
          </div>
          <div>
            {aux.filter((item) => !manualOnly || item.kind !== 'balances').map((item) => (
              <IconButton
                key={item.kind}
                label={item.label}
                icon={item.icon}
                active={section?.kind === item.kind || item.kind === 'settings' && section?.kind === 'prompts'}
                aria-current={section?.kind === item.kind || item.kind === 'settings' && section?.kind === 'prompts' ? 'page' : undefined}
                onClick={() => open({ kind: item.kind })}
              />
            ))}
          </div>
        </nav>
        <main className="workspace" hidden={!!section || !p.id}>
          {p.id && <Editor />}
        </main>
        {section && <Panels panel={section} />}
        {detail && <Panels panel={detail} />}
        {!manualOnly && <Assistant visible={assistantOpen} close={closeAssistant} section={section} />}
      </div>
    </StudioContext.Provider>
  )
}
