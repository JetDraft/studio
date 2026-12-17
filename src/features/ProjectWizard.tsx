import { localized, modelLabel, systemMessage, tr } from '../i18n.ts'
import { useEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import { Check, FileText, Folder, ImagePlus, Mic, PencilLine, Plus, Settings2, Sparkles, Trash2 } from 'lucide-react'
import { api, serverUrl, submitJobs, upload } from '../api'
import { assistantCardProps, type AssistantCard } from '../assistantContext'
import { AssistantCardTitle } from '../components/AssistantCardTitle'
import { FilmFormat } from '../components/FilmFormat'
import { JobProgress } from '../components/GenerationStatus'
import { Button, Dialog, Field, FilePick, Glyph, IconButton, Picture } from '../components/UI'
import { WorkModeSelect } from '../components/WorkModeSelect'
import { isActiveJob, jobErrorMessage } from '../generationActivity'
import { appendLog, resolutions, secondsText, uid, type Job, type Look, type Project, type ProjectWizard, type Resolution, type Visual } from '../model'
import { currentPage, navigate, openWizardRun } from '../navigation'
import { useStudio } from '../session'
import { useMedia } from '../storage'
import { chooseVideoModel, findVideoModel, modelResolution, modelsForWorkMode } from '../videoGeneration'
import { editVisual, lookSource, removeLook, type LookSource, type VisualSnapshot } from '../visualReferences'
import { FolderSounds } from './FolderSounds'
import { FolderSelect, ProjectCreationMethod } from './Projects'
import { VisualVoiceEditor } from './VisualVoiceEditor'
import { isWizardAnalyzing, useWizardRun, wizardRunsPath, WizardRunProgress, WizardUploadProgress, type WizardRun } from './WizardProgress'

const imageFiles = '.png,.jpg,.jpeg,.webp'
const wizardFiles = imageFiles + ',.txt,.md,.rtf,.doc,.docx,.mp3,.wav,.m4a,.ogg'
const kinds = localized({ 'Персонаж': 'Персонажи', 'Фон': 'Локации и ракурсы', 'Реквизит': 'Реквизит' })
type Preparation = { ids: string[]; errors: NonNullable<ProjectWizard['errors']> }
type ProjectSettings = Partial<Pick<Project, 'name' | 'folderId' | 'aspectRatio' | 'workMode' | 'videoModel' | 'resolution'>>
const wizardBlocks = {
  library: { kind: 'block', id: 'folder-library', title: 'Библиотека папки' },
  projects: { kind: 'block', id: 'projects', title: 'Проекты из сценария' },
  draft: { kind: 'block', id: 'draft', title: 'Черновик проекта' },
  settings: { kind: 'block', id: 'settings', title: 'Параметры проекта' },
  notes: { kind: 'block', id: 'notes', title: 'Вопросы по сценарию и материалам' },
  errors: { kind: 'block', id: 'material-errors', title: 'Материалы, которые не удалось запустить' },
  source: { kind: 'block', id: 'source', title: 'Исходный сценарий и вложения' },
  attachments: { kind: 'block', id: 'attachments', title: 'Исходные вложения' },
  storyboard: { kind: 'block', id: 'storyboard', title: 'Раскадровка' },
} as const

export function ProjectWizardStart() {
  const { catalog, w, open, panel } = useStudio()
  const [script, setScript] = useState('')
  const [folderId, setFolderId] = useState(panel?.folderId || '')
  const [files, setFiles] = useState<File[]>([])
  const [submission, setSubmission] = useState<{ completed: number; sending: boolean; stopping?: boolean }>()
  const [previousRun, setPreviousRun] = useState<WizardRun>()
  const [error, setError] = useState('')
  const uploads = useRef(new Map<File, string>())
  const request = useRef<{ json: string; id: string }>(undefined)
  const sending = useRef<AbortController | null>(null)
  const stopRequested = useRef(false)
  const configured = !!catalog.value?.assistant?.configured
  useEffect(() => () => sending.current?.abort(), [])

  useEffect(() => {
    const controller = new AbortController()
    void api<WizardRun | null>(wizardRunsPath + 'latest', undefined, undefined, controller.signal)
      .then((value) => { if (!controller.signal.aborted) setPreviousRun(value ?? undefined) })
      .catch(() => {})
    return () => controller.abort()
  }, [])
  const canReturn = previousRun && (isWizardAnalyzing(previousRun) || previousRun.retryable ||
    w.jobs.some((job) => job.wizardTurnId === previousRun.id && isActiveJob(job)))

  async function start(event: FormEvent) {
    event.preventDefault()
    if (sending.current || !configured) return
    if (!script.trim() && !files.some((file) => /\.(txt|md|rtf|docx?)$/i.test(file.name))) {
      setError(tr('Введите сценарий или выберите файл со сценарием.'))
      return
    }
    const controller = new AbortController()
    sending.current = controller
    stopRequested.current = false
    setError('')
    setSubmission({ completed: 0, sending: !files.length })
    try {
      const attachments: { assetId: string }[] = []
      for (const [index, file] of files.entries()) {
        let url = uploads.current.get(file)
        if (!url) {
          url = await upload(file, undefined, controller.signal)
          uploads.current.set(file, url)
        }
        attachments.push({ assetId: url.slice(4) })
        setSubmission({ completed: index + 1, sending: false })
      }
      controller.signal.throwIfAborted()
      setSubmission({ completed: attachments.length, sending: true })
      const body = { dialogId: null, message: 'Prepare wizard drafts from the script and attached materials. Preserve the language of the script.', attachments,
        projectWizard: { script, ...(folderId && { folderId }) } }
      const json = JSON.stringify(body)
      const requestId = request.current?.json === json ? request.current.id : uid()
      request.current = { json, id: requestId }
      const turn = await api<{ id: string }>('assistant/turns', { ...body, requestId }, undefined, controller.signal)
      if (stopRequested.current) await api(wizardRunsPath + turn.id + '/cancel', {})
      if (!controller.signal.aborted) openWizardRun(turn.id)
    } catch (failure) {
      setError(controller.signal.aborted ? tr('Подготовка остановлена.') : (failure as Error).message)
    } finally {
      sending.current = null
      setSubmission(undefined)
    }
  }

  if (submission) return <WizardUploadProgress completed={submission.completed} total={files.length}
    sending={submission.sending} stopping={!!submission.stopping} stop={() => {
      if (!submission.sending) sending.current?.abort()
      else stopRequested.current = true
      setSubmission({ ...submission, stopping: true })
    }} />

  return <form className="project-setup" onSubmit={(event) => void start(event)}>
    <ProjectCreationMethod wizard />
    {canReturn && <div className="studio-card wizard-row">
      <div><strong>{previousRun.retryable ? (previousRun.status === 'cancelled' ? tr('Предыдущий разбор остановлен') : tr('Предыдущий разбор прерван')) : tr('Идёт подготовка проекта')}</strong>
        {previousRun.error && <p className="note">{systemMessage(previousRun.error)}</p>}</div>
      <Button icon={Folder} onClick={() => openWizardRun(previousRun.id)}>{tr('Открыть подготовку')}</Button>
    </div>}
    <div className="studio-card project-setup-card">
      <fieldset>
        {!!w.projectFolders?.length && <FolderSelect folders={w.projectFolders} value={folderId} change={setFolderId} />}
        <Field label={tr('Идея или сценарий')}><textarea rows={11} maxLength={120000} value={script}
          placeholder={tr('Опишите героя, событие и финал, вставьте сценарий или приложите документ')} onChange={(e) => setScript(e.target.value)} /></Field>
      </fieldset>
    </div>
    <div className="studio-card project-setup-card">
      <fieldset className="wizard-layout">
        <Field label={tr('Сценарий и исходные референсы')}>
          <input type="file" multiple accept={wizardFiles} onChange={(e) => {
            const chosen = Array.from(e.target.files || [])
            e.target.value = ''
            const combined = [...files, ...chosen].filter((file, index, all) =>
              all.findIndex((item) => item.name === file.name && item.size === file.size && item.lastModified === file.lastModified) === index)
            if (combined.length > 12) setError(tr('Добавьте до 12 материалов за один раз.'))
            else { setFiles(combined); setError('') }
          }} />
        </Field>
        {!!files.length && <ul className="wizard-file-list" aria-label={tr('Выбранные материалы')}>
          {files.map((file, index) => <li key={index}><span>{file.name}</span>
            <Button onClick={() => setFiles(files.filter((item) => item !== file))} aria-label={tr('Убрать ') + file.name}>{tr('Убрать')}</Button>
          </li>)}
        </ul>}
      </fieldset>
      <div className="actions">
        <Button icon={Sparkles} primary type="submit" disabled={!configured}>{tr('Разобрать сценарий и подготовить материалы')}</Button>
        {!configured && catalog.value && <Button onClick={() => open({ kind: 'settings' })}>{tr('Подключить помощника')}</Button>}
      </div>
      {(error || catalog.error) && <p className="error" role="alert">{error || catalog.error}</p>}
    </div>
  </form>
}

export function ProjectWizardRun({ runId }: { runId: string }) {
  const { w, refresh, open, assistantCard, selectAssistantCard } = useStudio()
  const state = useWizardRun(runId, true)
  const stagedId = state.run?.projects[0]?.id
  const staged = !!stagedId && w.projects.some((project) => project.id === stagedId)
  useEffect(() => {
    if (!stagedId) return
    if (!staged) {
      void refresh()
      return
    }
    const page = currentPage()
    if (!page.projectId && page.section?.kind === 'wizard' && page.section.jobId === runId)
      navigate({ projectId: stagedId, section: { kind: 'wizard', jobId: runId } }, true)
  }, [stagedId, staged, runId, refresh])

  const attachments = state.run?.attachments || []
  return <div className="wizard-layout">
    <WizardRunProgress state={state} projects={[]} jobs={[]} />
    {!!attachments.length && <section className="studio-card wizard-layout"
      {...assistantCardProps(wizardBlocks.attachments, assistantCard, selectAssistantCard)}>
      <h2 className="studio-icon-title"><Glyph icon={FileText} /><AssistantCardTitle card={wizardBlocks.attachments} /></h2>
      <div className="wizard-inputs">
        {attachments.map((file) => <a href={serverUrl(file.asset) + '?download=true'} download={file.name} key={file.asset}>
          {file.mime.startsWith('image/') ? <Picture asset={file.asset} alt="" /> : <Glyph icon={FileText} size={19} />}
          <span>{file.name}</span>
        </a>)}
      </div>
    </section>}
    {!isWizardAnalyzing(state.run) && (state.run?.retryable || state.error) &&
      <div className="wizard-buttons"><Button onClick={() => open({ kind: 'wizardStart' })}>{tr('Новый разбор')}</Button></div>}
  </div>
}

function WizardLookForm({ visual, look, kind, draft, close }: {
  visual?: Visual; look?: Look; kind: Visual['kind']; draft: ProjectWizard; close: () => void
}) {
  const { p, w, changeProject, imageGenerationIssue, generationQueued } = useStudio()
  const [snapshot] = useState(() => visual && look && { name: visual.name, kind: visual.kind, look })
  const [name, setName] = useState(visual?.name ?? '')
  const [angle, setAngle] = useState(look?.name ?? (kind === 'Фон' ? '' : 'Основной образ'))
  const [description, setDescription] = useState(look?.description ?? '')
  const [context, setContext] = useState(look?.context ?? '')
  const [image, setImage] = useState(look?.image || '')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const sources = w.projectFolders?.find((folder) => folder.id === p.folderId)?.content?.sources || []
  const images = [...new Map([...sources, ...draft.attachments.filter((item) => item.mime.startsWith('image/'))]
    .map((file) => [file.url, file])).values()]
  const valid = !!(name.trim() && angle.trim() && (description.trim() || image))
  async function save(event: FormEvent, generate = false) {
    event.preventDefault()
    if (!valid || busy) return
    setBusy(true)
    setError('')
    try {
      const next = { id: snapshot?.look.id || uid(), name: angle.trim(), description: description.trim(), context: context.trim(), image }
      if (generate && snapshot && visual) {
        const job = await submitJobs({ kind: 'image', operation: 'look', projectId: p.id, visualId: visual.id,
          replaceLookId: next.id, expected: snapshot, objectName: name.trim(), objectKind: kind, lookName: next.name,
          description: next.description, lookContext: next.context,
          reference: image || draft.guides[next.id]?.url || visual.looks.find((item) => item.image)?.image || '' })
        await generationQueued(job)
      } else {
        const entry = { id: visual?.id || uid(), name: name.trim(), kind, looks: [next] }
        await changeProject((current) => {
          if (snapshot && visual) return editVisual(current, visual.id, snapshot, { name: entry.name, kind, look: next })
          const wizard = current.wizard?.plannedLooks ? { ...current.wizard, plannedLooks: [...current.wizard.plannedLooks, next.id] } : current.wizard
          if (!visual) return { ...current, wizard, visuals: [...current.visuals, entry] }
          if (!current.visuals.some((item) => item.id === visual.id)) throw Error(tr('Объект уже удалён.'))
          return { ...current, wizard, visuals: current.visuals.map((item) => item.id === visual.id ? { ...item, looks: [...item.looks, next] } : item) }
        }, 'Обновлён референс мастера', entry.name, p.id)
      }
      close()
    } catch (failure) {
      setError((failure as Error).message)
    } finally { setBusy(false) }
  }

  return <Dialog title={look ? tr('Редактировать референс') : visual ? tr('Добавить ракурс') : tr('Добавить объект')} close={() => !busy && close()}>
    <form className="wizard-layout" onSubmit={(event) => void save(event, (event.nativeEvent as SubmitEvent).submitter?.getAttribute('value') === 'generate')}>
      <Field label={tr('Объект')}><input required maxLength={160} value={name} readOnly={!!visual && !look} onChange={(e) => setName(e.target.value)} /></Field>
      <Field label={tr('Ракурс или образ')}><input required maxLength={160} value={angle} onChange={(e) => setAngle(e.target.value)} /></Field>
      <Field label={tr('Описание референса')}><textarea rows={4} maxLength={12000} value={description} onChange={(e) => setDescription(e.target.value)} /></Field>
      {!!p.folderId && <Field label={tr('Когда использовать')}><textarea rows={2} maxLength={1000} value={context}
        placeholder={tr('Возраст, время действия, место или условие сцены')} onChange={(e) => setContext(e.target.value)} /></Field>}
      <div className="wizard-asset-picker">
        <Picture asset={image} alt={angle} />
        <div>
          <Field label={p.folderId ? tr('Из референсов папки') : tr('Из вложений сценария')}><select value={image} onChange={(e) => setImage(e.target.value)}>
            <option value="">{tr('Без готового изображения')}</option>
            {image && !images.some((item) => item.url === image) && <option value={image}>{tr('Текущее изображение')}</option>}
            {images.map((item) => <option key={item.url} value={item.url}>{item.name}</option>)}
          </select></Field>
          <FilePick accept={imageFiles} disabled={busy} onPick={async (file) => {
            setBusy(true)
            setError('')
            try { setImage(await upload(file, p.id)) } catch (failure) { setError((failure as Error).message) }
            finally { setBusy(false) }
          }}>{tr('Загрузить фото')}</FilePick>
        </div>
      </div>
      {error && <p className="error" role="alert">{error}</p>}
      <div className="actions">
        {snapshot && <Button type="submit" value="generate" icon={Sparkles} disabled={busy || !valid || !!imageGenerationIssue}
          title={imageGenerationIssue || undefined}>{tr('Сгенерировать вариант')}</Button>}
        <Button primary type="submit" icon={Check} disabled={busy || !valid}>{tr('Сохранить')}</Button>
      </div>
    </form>
  </Dialog>
}

function WizardVoice({ visual, jobs, edit }: { visual: Visual; jobs: Job[]; edit: () => void }) {
  const { p, changeProject, assistantCard, selectAssistantCard } = useStudio()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const trial = jobs.find((job) => job.status === 'done' && job.output)
  const saved = visual.voiceTrials?.at(-1)
  const next = trial?.voiceSampleTarget || saved
  const trialUrl = trial?.output || saved?.url
  const matchingTrial = !visual.voice || (visual.voice.preset === next?.preset && visual.voice.language === next?.language)
  const sample = useMedia(visual.voice?.sample?.url || (matchingTrial ? trialUrl : undefined))
  const active = jobs.find(isActiveJob)
  const card = { kind: 'voice', id: visual.id, title: `${visual.name} · Голос` } as const
  async function choose() {
    if (busy || !trialUrl || !next) return
    const voice = next.preset ? { language: next.language, preset: next.preset } : { language: next.language,
      sample: { url: trialUrl, name: 'Проба из мастера', description: trial?.spec.style || saved?.description,
        text: trial?.spec.script || saved?.text } }
    setBusy(true)
    setError('')
    try {
      await changeProject((current) => {
        const actor = current.visuals.find((item) => item.id === visual.id)
        if (!actor || JSON.stringify(actor.voice) !== JSON.stringify(visual.voice)) throw Error(tr('Голос персонажа изменился.'))
        return { ...current, visuals: current.visuals.map((item) => item === actor ? { ...item, voice } : item) }
      }, 'Утверждена проба голоса', visual.name, p.id)
    } catch (failure) { setError((failure as Error).message) }
    finally { setBusy(false) }
  }
  return <div className="wizard-voice" {...assistantCardProps(card, assistantCard, selectAssistantCard)}>
    <div className="wizard-row"><strong><AssistantCardTitle card={card}>
      {visual.voice ? tr('Голос выбран') : trialUrl ? tr('Проба голоса готова') : tr('Голос')}
    </AssistantCardTitle></strong>
      <Button icon={Mic} onClick={edit}>{tr('Настроить голос')}</Button>
    </div>
    {sample && <audio controls preload="none" src={sample} aria-label={tr('Голос · ') + visual.name} />}
    {!visual.voice && trialUrl && <Button icon={Check} disabled={busy} onClick={() => void choose()}>{tr('Выбрать эту пробу')}</Button>}
    {active && <JobProgress job={active} />}
    {jobs[0]?.status === 'cancelled' && !sample && <p className="note">{tr('Подготовка пробы остановлена.')}</p>}
    {jobs[0]?.status === 'error' && <p className="error">{jobErrorMessage(jobs[0])}</p>}
    {error && <p className="error" role="alert">{error}</p>}
  </div>
}

function LookVoiceSample({ look }: { look: Look }) {
  const sample = useMedia(look.voice?.sample?.url || look.voiceTrials?.at(-1)?.url)
  return sample ? <audio controls preload="none" src={sample} aria-label={tr('Голос · ') + look.name} /> : null
}

export function ProjectWizardReview({ draft, runId }: { draft: ProjectWizard; runId?: string }) {
  const { p, w, commit, changeProject, refresh, open, jump, toast, manualOnly, catalog, stopJobs, stoppingJobs,
    assistantCard, selectAssistantCard } = useStudio()
  const runState = useWizardRun(runId)
  const [settings, setSettings] = useState<ProjectSettings>({})
  const [projectName, setProjectName] = useState<string>()
  const [savingSettings, setSavingSettings] = useState(false)
  const settingsQueue = useRef(Promise.resolve())
  const [editor, setEditor] = useState<{ kind: Visual['kind']; visualId?: string; lookId?: string }>()
  const [voiceEditor, setVoiceEditor] = useState<{ visualId: string; lookId?: string }>()
  const [preview, setPreview] = useState<Look>()
  const [removal, setRemoval] = useState<{ source: LookSource; expected: VisualSnapshot }>()
  const [removalError, setRemovalError] = useState('')
  const [confirm, setConfirm] = useState(false)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const folder = w.projectFolders?.find((item) => item.id === p.folderId)
  const folderVisuals = folder?.content?.visuals
  const editable = !!folder || !draft.approvedAt
  const visibleVisuals = folderVisuals ? [...folderVisuals.map((asset) =>
    p.visuals.find((visual) => visual.folderVisualId === asset.id) || asset),
    ...p.visuals.filter((visual) => !visual.folderVisualId)] : p.visuals
  const usage = useMemo(() => {
    const results = new Map<string, { episode: string; scene: string; places: string }[]>()
    if (!folder) return results
    for (const project of w.projects) {
      if (project.folderId !== folder.id) continue
      const visuals = new Map(project.visuals.map((visual) => [visual.id, visual]))
      for (const scene of project.scenes) {
        const bindings = Object.entries(scene.bindings)
        const places = bindings.flatMap(([visualId]) => {
          const visual = visuals.get(visualId)
          return visual?.kind === 'Фон' ? [visual.name] : []
        }).join(', ')
        for (const [visualId, lookId] of bindings) {
          const shared = visuals.get(visualId)?.folderVisualId
          if (!shared) continue
          const key = shared + '/' + lookId
          if (!results.has(key)) results.set(key, [])
          results.get(key)!.push({ episode: project.name, scene: scene.name, places })
        }
      }
    }
    return results
  }, [w.projects, folder?.id])
  const { name = p.name, folderId = p.folderId || '', aspectRatio = p.aspectRatio || '16:9', workMode = p.workMode,
    videoModel = p.videoModel || '', resolution = p.resolution } = settings
  const batch = runId ? w.projects.filter((project) => project.wizard?.turnId === runId || runState.run?.projects.some((item) => item.id === project.id))
    : draft.batchId ? w.projects.filter((project) => project.wizard?.batchId === draft.batchId) : []
  const videoCatalog = catalog.value?.catalog.video || []
  const videoChoices = workMode ? modelsForWorkMode(videoCatalog, workMode) : []
  const preferredVideoModel = catalog.value?.defaults.videoModel || w.prefs.model
  const model = findVideoModel(videoChoices, videoModel)
  const effectiveResolution = modelResolution(model, resolution)
  const jobs = w.jobs.filter((job) => job.projectId === p.id)
  const batchProjects = batch.length ? batch : [p]
  const batchProjectsById = new Set(batchProjects.map((project) => project.id))
  const materialJobs = w.jobs.filter((job) => batchProjectsById.has(job.projectId) && (job.lookTarget || job.voiceSampleTarget || job.folderSoundTarget))
  const missingLooks = p.visuals.flatMap((visual) => visual.looks).filter((look) => !look.image).length
  const needsLook = p.visuals.some((visual) => visual.looks.some((look) => !look.image && look.description &&
    !jobs.some((job) => job.lookTarget?.replaceLookId === look.id && job.blocksGeneration)))
  const missingVoices = p.visuals.filter((visual) => draft.voices[visual.id] && !visual.voice)
  const needsVoiceTrial = missingVoices.some((visual) => !jobs.some((job) => job.voiceSampleTarget?.visualId === visual.id &&
    (job.blocksGeneration || job.status === 'done' && job.output)) && !visual.voiceTrials?.length)
  const needsLookVoice = p.visuals.some((visual) => visual.looks.some((look) => draft.voices[look.id] &&
    !look.voice && !look.voiceTrials?.length && !w.jobs.some((job) => job.voiceSampleTarget?.lookId === look.id && job.blocksGeneration)))
  const soundIds = new Set([...(draft.soundIds || []), ...p.scenes.flatMap((scene) =>
    (scene.soundBindings || []).map((binding) => binding.soundId))])
  const needsSound = folder?.content?.sounds.some((sound) => soundIds.has(sound.id) && !sound.url && sound.description &&
    !w.jobs.some((job) => job.folderSoundTarget?.folderId === folder.id && job.folderSoundTarget.soundId === sound.id && job.blocksGeneration))
  const editedVisual = p.visuals.find((v) => v.id === editor?.visualId)
  const editedVoice = p.visuals.find((v) => v.id === voiceEditor?.visualId)
  const cardProps = (card: AssistantCard) => assistantCardProps(card, assistantCard, selectAssistantCard)

  function saveSettings(patch: ProjectSettings) {
    setSettings((current) => ({ ...current, ...patch }))
    setSavingSettings(true)
    setError('')
    const save: Promise<void> = settingsQueue.current.then(async () => {
      try {
        await changeProject((current) => {
          if (!current.wizard || current.wizard.approvedAt) throw Error('Настройки черновика изменились. Откройте мастер ещё раз.')
          const next = { ...current, ...patch }
          if ('folderId' in patch) next.folderId = patch.folderId || undefined
          if ('videoModel' in patch) next.videoModel = patch.videoModel || undefined
          if (patch.workMode || 'videoModel' in patch || patch.resolution) {
            const selected = findVideoModel(videoCatalog, next.videoModel)
            next.resolution = modelResolution(selected, next.resolution)
          }
          return next
        }, undefined, '', p.id)
      } catch (failure) { setError((failure as Error).message) }
      finally {
        if (settingsQueue.current === save) {
          setSavingSettings(false)
          setSettings({})
        }
      }
    })
    settingsQueue.current = save
  }

  async function openVisual(visual: Visual, open: (id: string) => void) {
    if (p.visuals.some((item) => item.id === visual.id)) {
      open(visual.id)
      return
    }
    if (!folder || busy) return
    setBusy(tr('Открываем общий объект…'))
    setError('')
    let id = uid()
    try {
      await changeProject((project) => {
        if (project.folderId !== folder.id) throw Error(tr('Папка проекта изменилась.'))
        const linked = project.visuals.find((item) => item.folderVisualId === visual.id)
        if (linked) {
          id = linked.id
          return project
        }
        return { ...project, visuals: [...project.visuals, { ...visual, id, folderVisualId: visual.id }] }
      }, undefined, '', p.id)
      open(id)
    } catch (failure) { setError((failure as Error).message) }
    finally { setBusy('') }
  }

  async function prepare() {
    if (busy || savingSettings) return
    setBusy(tr('Подготавливаем материалы…'))
    setError('')
    try {
      await api<Preparation>('project-wizard/' + encodeURIComponent(p.id) + '/prepare', { requestId: uid() })
      await refresh()
    } catch (failure) { setError((failure as Error).message) }
    finally { setBusy('') }
  }

  async function approve() {
    if (busy || savingSettings) return
    setBusy(tr('Сохраняем…'))
    setError('')
    const page = JSON.stringify(currentPage())
    try {
      await changeProject((current) => {
        if (!current.wizard || current.wizard.approvedAt || current.updatedAt !== p.updatedAt)
          throw Error(tr('Материалы проекта изменились. Проверьте их перед утверждением.'))
        return { ...current, resolution: effectiveResolution, wizard: { ...current.wizard, approvedAt: Date.now() } }
      }, tr('Проект утверждён в мастере'), p.name, p.id)
      if (JSON.stringify(currentPage()) === page) {
        navigate({ projectId: p.id }, true)
        toast(tr('Проект утверждён и открыт в монтаже'))
      }
    } catch (failure) { setConfirm(false); setError((failure as Error).message); await refresh() }
    finally { setBusy('') }
  }

  async function confirmLookRemoval() {
    if (!removal || busy) return
    setBusy(tr('Удаляем ракурс…'))
    setRemovalError('')
    try {
      await commit((workspace) => appendLog(removeLook(workspace, removal.source, removal.expected), p.id,
        'Удалён ракурс', `${removal.expected.name} · ${removal.expected.look.name}`))
      setRemoval(undefined)
      toast(tr('Ракурс удалён'))
    } catch (failure) { setRemovalError((failure as Error).message) }
    finally { setBusy('') }
  }

  return <div className="wizard-layout">
    <WizardRunProgress state={runState} projects={batchProjects} jobs={materialJobs}
      legacyStop={!draft.turnId ? () => void stopJobs(materialJobs.filter((job) => !stoppingJobs.has(job.id))) : undefined} />
    {batch.length > 1 && <section className="studio-card project-setup-card" {...cardProps(wizardBlocks.projects)}>
      <h2 className="studio-icon-title"><Glyph icon={Folder} /><AssistantCardTitle card={wizardBlocks.projects} /></h2>
      <nav aria-label={tr('Проекты из сценария')} className="wizard-fields">
        {batch.map((project) => <Button key={project.id} className="wizard-project-choice"
          aria-current={project.id === p.id ? 'page' : undefined} disabled={!!busy}
          onClick={() => navigate({ projectId: project.id, section: { kind: 'wizard', jobId: runId } })}>
          <strong>{project.name}</strong>
          <small>{w.projectFolders?.find((folder) => folder.id === project.folderId)?.name || tr('Без папки')} · {project.wizard?.approvedAt ? tr('Утверждён') : tr('Черновик')}</small>
        </Button>)}
      </nav>
    </section>}
    <div className="studio-card wizard-layout" {...cardProps(wizardBlocks.draft)}>
      <div className="wizard-row">
        <div><strong><AssistantCardTitle card={wizardBlocks.draft}>
          {draft.approvedAt ? tr('Материалы утверждены') : tr(wizardBlocks.draft.title)}
        </AssistantCardTitle></strong>
          <p className="note">{tr('Сцен ')}{p.scenes.length}{tr(' · Референсов осталось ')}{missingLooks}{tr(' · Голосов к проверке ')}{missingVoices.length}</p></div>
        {!draft.approvedAt && <div className="wizard-buttons">
          <Button icon={Sparkles} disabled={!!busy || savingSettings || manualOnly || isWizardAnalyzing(runState.run) ||
            (!needsLook && !needsVoiceTrial && !needsLookVoice && !needsSound)}
            onClick={() => void prepare()}>{tr('Догенерировать материалы')}</Button>
          <Button primary icon={Check} disabled={!!busy || savingSettings || !(projectName ?? name).trim()} onClick={() => missingLooks || missingVoices.length ? setConfirm(true) : void approve()}>
            {tr('Утвердить и открыть монтаж')}
          </Button>
        </div>}
      </div>
      {!draft.approvedAt && <details className="wizard-settings" {...cardProps(wizardBlocks.settings)}>
        <summary><Glyph icon={Settings2} />{tr(wizardBlocks.settings.title)}</summary>
        <fieldset disabled={!!busy}>
          <div className="wizard-fields">
            <Field label={tr('Название проекта')}><input value={projectName ?? name} maxLength={160} required
              onChange={(e) => setProjectName(e.target.value)} onBlur={(e) => {
                const next = e.currentTarget.value.trim()
                setProjectName(undefined)
                if (next && next !== name) saveSettings({ name: next })
              }} onKeyDown={(e) => {
                if (e.key === 'Enter' && !e.nativeEvent.isComposing) e.currentTarget.blur()
              }} /></Field>
            <FolderSelect folders={w.projectFolders || []} value={folderId} change={(next) => saveSettings({ folderId: next })} />
            <FilmFormat value={aspectRatio} onChange={(next) => saveSettings({ aspectRatio: next })} />
            <Field label={tr('Режим работы')}><WorkModeSelect value={workMode} disabled={manualOnly || !catalog.value} onChange={(next) => {
              const compatible = chooseVideoModel(modelsForWorkMode(videoCatalog, next), videoModel, preferredVideoModel)
              saveSettings({ workMode: next, videoModel: compatible?.id || '' })
            }} /></Field>
          </div>
          <div className="wizard-fields">
            <Field label={tr('Видеомодель проекта')}><select value={model?.id || ''} disabled={manualOnly || !catalog.value || !videoChoices.length}
              onChange={(e) => saveSettings({ videoModel: e.target.value })}>
              <option value="">{videoChoices.length ? tr('По умолчанию') : tr('Нет подключённых видеомоделей')}</option>
              {videoChoices.map((item) => <option key={item.id} value={item.id}>
                {modelLabel(item.label)} · {item.providerLabel || item.provider}
              </option>)}
            </select></Field>
            <Field label={tr('Разрешение')}><select value={effectiveResolution}
              onChange={(e) => saveSettings({ resolution: e.target.value as Resolution })}>
              {(model?.resolutions || resolutions).map((value) => <option key={value} value={value}>{value}</option>)}
            </select></Field>
          </div>
        </fieldset>
      </details>}
      {savingSettings && <p className="note" role="status">{tr('Сохраняем параметры проекта…')}</p>}
      {busy && <p role="status">{busy}</p>}
      {error && <p className="error" role="alert">{error}</p>}
      {!draft.approvedAt && !!draft.errors?.length && <details {...cardProps(wizardBlocks.errors)}>
        <summary>{tr(wizardBlocks.errors.title)} · {draft.errors.length}</summary>
        <ul>{draft.errors.map((entry, index) => <li key={index}>{entry.label} — {systemMessage(entry.message)}</li>)}</ul>
      </details>}
      {!!draft.notes.length && <details open {...cardProps(wizardBlocks.notes)}><summary>{tr(wizardBlocks.notes.title)}</summary>
        <ul>{draft.notes.map((note, index) => <li key={index}>{note}</li>)}</ul>
      </details>}
    </div>
    {folder && <div className="studio-card wizard-row" {...cardProps(wizardBlocks.library)}>
      <h2 className="studio-icon-title"><Glyph icon={Folder} />
        <AssistantCardTitle card={wizardBlocks.library}>{tr('Библиотека папки «')}{folder.name}»</AssistantCardTitle>
      </h2>
    </div>}
    {!!folder?.content?.sources?.length && <details className="studio-card wizard-source">
      <summary>{tr('Исходные референсы папки · ')}{folder.content.sources.length}</summary>
      <div className="wizard-looks">{folder.content.sources.map((source) => <button className="wizard-look-image"
        key={source.url} type="button" aria-label={tr('Увеличить ') + source.name}
        onClick={() => setPreview({ id: source.url, name: source.name, image: source.url })}>
        <Picture asset={source.url} alt={source.name} loading="lazy" />
      </button>)}</div>
    </details>}
    {(Object.keys(kinds) as Visual['kind'][]).map((kind) => {
      const group = { kind: 'block', id: kind, title: kinds[kind] } as const
      return <section className="wizard-layout" key={kind} {...cardProps(group)}>
        <div className="wizard-row"><h2><AssistantCardTitle card={group} /></h2>
          {editable && <Button icon={Plus} onClick={() => setEditor({ kind })}>{tr('Добавить ')}{kind === 'Персонаж' ? tr('персонажа') : kind === 'Фон' ? tr('локацию') : tr('предмет')}</Button>}
        </div>
        {visibleVisuals.filter((visual) => visual.kind === kind).map((visual) => {
          const linked = p.visuals.some((item) => item.id === visual.id)
          const assetId = visual.folderVisualId || (!linked && folder ? visual.id : '')
          const visualCard = { kind: 'visual', id: visual.id, title: visual.name } as const
          const matchesJob = (job: Job) => {
            const target = job.lookTarget || job.voiceSampleTarget
            return target?.visualId === visual.id && job.projectId === p.id ||
              !!assetId && target?.folderVisualId === assetId && target.folderId === folder?.id
          }
          return <article key={visual.id} className="studio-card wizard-layout" {...(linked && cardProps(visualCard))}>
            <div className="wizard-row"><h3>{linked ? <AssistantCardTitle card={visualCard} /> : visual.name}</h3>
              {editable && <Button icon={ImagePlus} onClick={() => void openVisual(visual,
                (visualId) => setEditor({ kind, visualId }))}>{tr('Добавить ракурс')}</Button>}
            </div>
            {!visual.looks.length && <p className="note">{tr('Ракурсов пока нет')}</p>}
            <div className="wizard-looks">
              {visual.looks.map((look) => {
                const job = w.jobs.find((item) => item.lookTarget?.replaceLookId === look.id && matchesJob(item))
                const extraImage = job?.status === 'stale' ? job.output : undefined
                const lookCard = { kind: 'look', id: look.id, visualId: visual.id, title: `${visual.name} · ${look.name}` } as const
                const uses = usage.get(assetId + '/' + look.id) || []
                return <div className="wizard-look" key={look.id} {...(linked && cardProps(lookCard))}>
                  {look.image ? <button type="button" className="wizard-look-image" aria-label={tr('Увеличить ') + visual.name + ' · ' + look.name}
                    onClick={() => setPreview(look)}><Picture asset={look.image} alt={look.name} loading="lazy" /></button>
                    : <Picture className="wizard-look-image" />}
                  <div className="wizard-look-body">
                    <div className="wizard-look-copy">
                      <strong title={look.name}>{linked ? <AssistantCardTitle card={lookCard}>{look.name}</AssistantCardTitle> : look.name}</strong>
                      {uses.length > 0 ? <details className="wizard-look-uses"><summary>{tr('Где используется · ')}{uses.length}</summary>
                        <ul>{uses.map((use, index) => <li key={index}>
                          {use.episode} · {use.scene}{use.places && ' · ' + use.places}
                        </li>)}</ul>
                      </details> : look.origin && <small className="wizard-look-context">{look.origin.episode}</small>}
                      {isActiveJob(job) && <JobProgress job={job} />}
                      {job?.status === 'error' && <small className="error wizard-look-description" title={jobErrorMessage(job)}>{jobErrorMessage(job)}</small>}
                      {job?.status === 'cancelled' && !look.image && <small>{tr('Генерация остановлена')}</small>}
                      {look.context && <small className="wizard-look-context">{look.context}</small>}
                      {look.description && <small className="wizard-look-description">{look.description}</small>}
                    </div>
                    {kind === 'Персонаж' && !!folder && <LookVoiceSample look={look} />}
                  </div>
                  <div className="wizard-look-actions">
                    {extraImage && <IconButton icon={ImagePlus} label={tr('Посмотреть готовый вариант')}
                      onClick={() => setPreview({ ...look, image: extraImage })} />}
                    {editable && <IconButton icon={PencilLine} label={tr('Редактировать ракурс')} disabled={!!busy}
                      onClick={() => void openVisual(visual, (visualId) => setEditor({ kind, visualId, lookId: look.id }))} />}
                    {kind === 'Персонаж' && !!folder && <IconButton icon={Mic} label={tr('Настроить голос варианта')} disabled={!!busy}
                      onClick={() => void openVisual(visual, (visualId) => setVoiceEditor({ visualId, lookId: look.id }))} />}
                    {editable && <IconButton icon={Trash2} className="danger" label={tr('Удалить ракурс')} disabled={!!busy || savingSettings}
                      onClick={() => {
                        const source = folder && !linked ? { folderId: folder.id, visualId: visual.id } : lookSource(w, p, visual)
                        setRemoval({ source, expected: { name: visual.name, kind, look } })
                        setRemovalError('')
                      }} />}
                  </div>
                </div>
              })}
            </div>
            {kind === 'Персонаж' && (linked ? <WizardVoice visual={visual} edit={() => setVoiceEditor({ visualId: visual.id })}
              jobs={w.jobs.filter((job) => job.voiceSampleTarget && !job.voiceSampleTarget.lookId && matchesJob(job))} />
              : <Button icon={Mic} onClick={() => void openVisual(visual, (visualId) => setVoiceEditor({ visualId }))}>{tr('Настроить голос')}</Button>)}
          </article>
        })}
      </section>
    })}
    {folder && <FolderSounds folder={folder} />}
    <details className="studio-card wizard-source" {...cardProps(wizardBlocks.source)}>
      <summary>{tr(wizardBlocks.source.title)}</summary>
      <pre>{draft.script}</pre>
      {!!draft.attachments.length && <ul className="wizard-file-list">
        {draft.attachments.map((file) => <li key={file.url}>
          <a href={serverUrl(file.url) + '?download=true'} download={file.name}>{file.name}</a>
        </li>)}
      </ul>}
    </details>
    <details className="studio-card wizard-source" {...cardProps(wizardBlocks.storyboard)}>
      <summary>{tr(wizardBlocks.storyboard.title)} · {p.scenes.length}</summary>
      <ol className="wizard-scenes">
        {p.scenes.map((scene) => {
          const sceneCard = { kind: 'scene', id: scene.id, title: scene.name } as const
          return <li key={scene.id} {...cardProps(sceneCard)}>
            <div className="wizard-row"><strong><AssistantCardTitle card={sceneCard} /> · {secondsText(scene.seconds)}</strong>
              <Button icon={FileText} onClick={() => { jump(scene.id); open({ kind: 'script' }) }}>{tr('Править сцену')}</Button>
            </div>
            <p>{scene.script}</p>
            {!!Object.keys(scene.bindings).length && <small>{p.visuals.flatMap((visual) => {
              const look = visual.looks.find((item) => item.id === scene.bindings[visual.id])
              return look ? [`${visual.name} (${look.name})`] : []
            }).join(' · ')}</small>}
            {!!scene.folderSounds?.length && <small>{tr('Звуки папки · ')}{scene.folderSounds.map((sound) => sound.name).join(' · ')}</small>}
          </li>
        })}
      </ol>
    </details>
    {editor && (!editor.visualId || editedVisual) && (!editor.lookId || editedVisual?.looks.some((item) => item.id === editor.lookId)) &&
      <WizardLookForm draft={draft} kind={editor.kind} visual={editedVisual}
      look={editedVisual?.looks.find((item) => item.id === editor.lookId)} close={() => setEditor(undefined)} />}
    {editedVoice && (!voiceEditor?.lookId || editedVoice.looks.some((item) => item.id === voiceEditor.lookId)) &&
      <VisualVoiceEditor project={p} visual={editedVoice}
      look={editedVoice.looks.find((item) => item.id === voiceEditor?.lookId)} close={() => setVoiceEditor(undefined)} />}
    {preview && <Dialog title={preview.name} close={() => setPreview(undefined)} wide>
      <div className="contact-enlarged"><Picture asset={preview.image} alt={preview.name} /></div>
    </Dialog>}
    {removal && <Dialog title={tr('Удалить ракурс?')} sub={`${removal.expected.name} · ${removal.expected.look.name}`}
      close={() => !busy && setRemoval(undefined)}>
      <p>{'folderId' in removal.source ? tr('Ракурс будет удалён из общей библиотеки папки.') : tr('Ракурс будет удалён из библиотеки проекта.')}
        {' '}{tr('Привязки к нему будут сняты во всех сценах, где он используется.')}</p>
      {removalError && <p className="error" role="alert">{removalError}</p>}
      <div className="actions">
        <Button disabled={!!busy} onClick={() => setRemoval(undefined)}>{tr('Отмена')}</Button>
        <Button className="danger" icon={Trash2} disabled={!!busy} onClick={() => void confirmLookRemoval()}>
          {busy || tr('Удалить ракурс')}
        </Button>
      </div>
    </Dialog>}
    {confirm && <Dialog title={tr('Утвердить проект с недостающими материалами?')} close={() => !busy && setConfirm(false)}>
      <p>{tr('В монтаж перейдёт текущая раскадровка. Референсов осталось ')}{missingLooks}{tr(', голосов к проверке ')}{missingVoices.length}.</p>
      <div className="actions">
        <Button disabled={!!busy} onClick={() => setConfirm(false)}>{tr('Продолжить проверку')}</Button>
        <Button primary disabled={!!busy} onClick={() => void approve()}>{tr('Утвердить проект')}</Button>
      </div>
    </Dialog>}
  </div>
}
