import { systemMessage, tr } from '../i18n.ts'
import { useEffect, useState, type ReactNode } from 'react'
import { Check, CircleAlert, Clapperboard, FileText, Images, LoaderCircle, RotateCcw, Sparkles, Square, type LucideIcon } from 'lucide-react'
import { api, ApiError } from '../api'
import { assistantCardProps } from '../assistantContext'
import { AssistantCardTitle } from '../components/AssistantCardTitle'
import { Button, Glyph } from '../components/UI'
import { isActiveJob } from '../generationActivity'
import type { Job, Project } from '../model'
import { useStudio } from '../session'

export const wizardRunsPath = 'project-wizard/runs/'
export type WizardRun = {
  id: string
  status: Job['status']
  progress?: string
  error?: string | null
  wizardStage?: 'reading' | 'planning' | 'preparing'
  wizardStoppedAt?: number
  retryable: boolean
  projects: { id: string; name: string }[]
  attachments?: { asset: string; name: string; mime: string }[]
  activity?: { id: string; text: string; time: number }[]
}

export function isWizardAnalyzing(run?: WizardRun) {
  return run?.status === 'queued' || run?.status === 'running'
}

export function useWizardRun(runId?: string, required = false) {
  const { refresh } = useStudio()
  const [run, setRun] = useState<WizardRun>()
  const [fetchError, setFetchError] = useState('')
  const [actionError, setActionError] = useState('')
  const [action, setAction] = useState<'cancel' | 'retry'>()

  useEffect(() => {
    if (!runId || action) return
    const controller = new AbortController()
    let timer: number
    async function poll() {
      let delay = 3600
      try {
        const result = await api<WizardRun>(wizardRunsPath + runId, undefined, undefined, controller.signal)
        if (controller.signal.aborted) return
        setRun(result)
        setFetchError('')
        if (isWizardAnalyzing(result)) delay = 1000
      } catch (error) {
        if (controller.signal.aborted) return
        if (!required && error instanceof ApiError && error.status === 404) return
        setFetchError((error as Error).message)
      }
      timer = window.setTimeout(poll, delay)
    }
    void poll()
    return () => { controller.abort(); window.clearTimeout(timer) }
  }, [runId, action, required])

  async function control(next: 'cancel' | 'retry') {
    if (!runId || action) return
    setAction(next)
    setActionError('')
    try {
      setRun(await api<WizardRun>(wizardRunsPath + runId + '/' + next, {}))
      await refresh()
    } catch (error) { setActionError((error as Error).message) }
    finally { setAction(undefined) }
  }

  return { run: run?.id === runId ? run : undefined, action, error: actionError || fetchError, control }
}

function ProgressCard({ title, detail, action, active, children }: {
  title: string; detail?: string; action?: ReactNode; active?: boolean; children: ReactNode
}) {
  const { assistantCard, selectAssistantCard } = useStudio()
  const card = { kind: 'block', id: 'progress', title: tr('Ход подготовки') } as const
  return <section className="studio-card wizard-progress" data-active={active || undefined} aria-label={card.title}
    {...assistantCardProps(card, assistantCard, selectAssistantCard)}>
    <div className="wizard-progress-head">
      <span className="wizard-progress-icon"><Glyph icon={active ? LoaderCircle : Sparkles} size={22} /></span>
      <div role="status" className="wizard-progress-title">
        <h2><AssistantCardTitle card={card}>{title}</AssistantCardTitle></h2>
        {detail && <p>{detail}</p>}
      </div>
      {action}
    </div>
    {children}
  </section>
}

export function WizardUploadProgress({ completed, total, sending, stopping, stop }: {
  completed: number; total: number; sending: boolean; stopping: boolean; stop: () => void
}) {
  return <ProgressCard title={sending ? tr('Открываем подготовку проекта') : tr('Загружаем исходные материалы')} active
    detail={total ? tr('Загружено {0} из {1}', completed, total) : undefined}
    action={<Button icon={Square} disabled={stopping} onClick={stop}>{stopping ? tr('Останавливаем…') : tr('Остановить')}</Button>}>
    <progress className="wizard-progress-meter" aria-label={sending ? tr('Отправка сценария') : tr('Загрузка исходников')}
      max={total || 1} value={sending ? undefined : completed} />
  </ProgressCard>
}

function Milestone({ icon, label, detail, state }: {
  icon: LucideIcon; label: string; detail: string; state: 'waiting' | 'active' | 'done' | 'attention'
}) {
  return <li className="wizard-milestone" data-state={state} aria-current={state === 'active' ? 'step' : undefined}>
    <span className="wizard-milestone-icon"><Glyph icon={state === 'done' ? Check : state === 'attention' ? CircleAlert : icon} size={17} /></span>
    <div><strong>{label}</strong><p>{detail}</p></div>
  </li>
}

function MaterialMeter({ label, ready, total }: { label: string; ready: number; total: number }) {
  return <div className="wizard-material-meter">
    <span>{label}</span><strong>{ready}{tr(' из ')}{total}</strong>
    <progress className="wizard-progress-meter" data-complete={ready === total || undefined} aria-label={label + tr(' готовы')} value={ready} max={total} />
  </div>
}

export function WizardRunProgress({ state, projects, jobs, legacyStop }: {
  state: ReturnType<typeof useWizardRun>; projects: Project[]; jobs: Job[]; legacyStop?: () => void
}) {
  const { w } = useStudio()
  const { run, action, error, control } = state
  const analyzing = isWizardAnalyzing(run)
  const activeJobs = jobs.filter(isActiveJob)
  const stoppable = !!run && activeJobs.some((job) => job.wizardTurnId === run.id)
  const running = activeJobs.filter((job) => job.status === 'running')
  const queued = activeJobs.length - running.length
  const readyTrials = new Set(jobs.flatMap((job) => job.status === 'done' && job.output && job.voiceSampleTarget
    ? [job.voiceSampleTarget.lookId || job.voiceSampleTarget.folderVisualId || job.voiceSampleTarget.visualId] : []))
  const visuals = [...new Map(projects.flatMap((project) => project.visuals.map((visual) =>
    [visual.folderVisualId || visual.id, visual] as const))).values()]
  const looks = visuals.flatMap((visual) => visual.looks)
  const readyLooks = looks.filter((look) => look.image).length
  const speaking = new Map<string, boolean>()
  for (const project of projects) {
    for (const visual of project.visuals) {
      const id = visual.folderVisualId || visual.id
      if (visual.voice || project.wizard?.voices[visual.id] || visual.voiceTrials?.length)
        speaking.set(id, !!(visual.voice || visual.voiceTrials?.length || readyTrials.has(id)))
      for (const look of visual.looks) {
        if (look.voice || project.wizard?.voices[look.id] || look.voiceTrials?.length)
          speaking.set(look.id, !!(look.voice || look.voiceTrials?.length || readyTrials.has(look.id)))
      }
    }
  }
  const readyVoices = [...speaking.values()].filter(Boolean).length
  const sounds = new Map<string, boolean>()
  for (const project of projects) {
    const folder = w.projectFolders?.find((item) => item.id === project.folderId)
    const selected = new Set([...(project.wizard?.soundIds || []), ...project.scenes.flatMap((scene) =>
      (scene.soundBindings || []).map((binding) => binding.soundId))])
    for (const sound of folder?.content?.sounds || []) {
      if (selected.has(sound.id)) sounds.set(sound.id, !!sound.url)
    }
  }
  const readySounds = [...sounds.values()].filter(Boolean).length
  const draftsReady = projects.length > 0
  const sourcesReady = draftsReady || run?.wizardStage === 'planning'
  const complete = draftsReady && readyLooks === looks.length && readyVoices === speaking.size && readySounds === sounds.size
  const failed = run?.status === 'error'
  const stoppedAt = run?.wizardStoppedAt || 0
  const stopped = (run?.status === 'cancelled' || !!stoppedAt) && !jobs.some((job) =>
    job.wizardTurnId === run?.id && job.time > stoppedAt)
  const settled = !analyzing && !activeJobs.length
  const title = analyzing && !draftsReady ? (run?.status === 'queued' ? tr('Мастер в очереди') : tr('Мастер готовит проект'))
    : !settled ? tr('Подготовка материалов')
    : stopped && !complete ? tr('Подготовка остановлена')
    : failed ? tr('Подготовка прервалась')
    : draftsReady ? (complete ? tr('Материалы готовы к проверке') : tr('Черновик готов к проверке'))
    : error ? tr('Не удалось открыть подготовку') : tr('Загружаем состояние подготовки')
  const queueDetail = [running.length && tr('В работе {0}', running.length), queued && tr('В очереди {0}', queued)].filter(Boolean).join(' · ')
  const detail = analyzing ? [systemMessage(run?.progress) || (run?.status === 'queued' ? tr('Ожидает помощника') : tr('Открывает исходные материалы')), queueDetail].filter(Boolean).join(' · ')
    : !settled ? queueDetail
    : draftsReady && !complete && !stopped && !failed ? tr('Готовые материалы можно проверить, недостающие — запустить отдельно.') : undefined
  const canStopRun = analyzing || stoppable
  const subjects = [visuals.filter((v) => v.kind === 'Персонаж').length, visuals.filter((v) => v.kind === 'Фон').length,
    visuals.filter((v) => v.kind === 'Реквизит').length]
  const history = run?.activity?.slice(-4).reverse() || []
  return <ProgressCard title={title} detail={detail} active={!settled || (!run && !draftsReady && !error)}
    action={canStopRun || (legacyStop && activeJobs.length) ? <Button icon={Square} disabled={!!action}
      onClick={() => canStopRun ? void control('cancel') : legacyStop?.()}>{action === 'cancel' ? tr('Останавливаем…') : tr('Остановить')}</Button>
      : run?.retryable ? <Button icon={RotateCcw} disabled={!!action} onClick={() => void control('retry')}>
        {action === 'retry' ? tr('Запускаем…') : tr('Повторить разбор')}</Button> : undefined}>
    <ol className="wizard-milestones" aria-label={tr('Этапы подготовки')}>
      <Milestone icon={FileText} label={tr('Исходные материалы')} state={sourcesReady ? 'done' : analyzing ? 'active' : 'waiting'}
        detail={sourcesReady ? (run?.attachments?.length ? tr('Обработано вложений {0}', run.attachments.length) : tr('Сценарий прочитан'))
          : run?.status === 'running' ? tr('Читает документы и смотрит фото') : tr('Ожидает разбора')} />
      <Milestone icon={Clapperboard} label={tr('Раскадровка')} state={draftsReady ? 'done' : failed ? 'attention' : sourcesReady && analyzing ? 'active' : 'waiting'}
        detail={draftsReady ? tr('Проектов {0} · Сцен {1}', projects.length, projects.reduce((count, project) => count + project.scenes.length, 0))
          : sourcesReady && analyzing ? tr('Планирует сцены и материалы') : tr('Черновик пока не сохранён')} />
      <Milestone icon={Images} label={sounds.size ? tr('Референсы и звук') : tr('Референсы и голоса')} state={complete ? 'done' : draftsReady ? (settled ? 'attention' : 'active') : 'waiting'}
        detail={draftsReady ? tr('Персонажи {0} · Локации {1} · Реквизит {2}', subjects[0], subjects[1], subjects[2]) : tr('Ожидают раскадровку')} />
    </ol>
    {!!(looks.length || speaking.size || sounds.size) && <div className="wizard-material-meters">
      {!!looks.length && <MaterialMeter label={tr('Референсы')} ready={readyLooks} total={looks.length} />}
      {!!speaking.size && <MaterialMeter label={tr('Пробы голоса')} ready={readyVoices} total={speaking.size} />}
      {!!sounds.size && <MaterialMeter label={tr('Звуки папки')} ready={readySounds} total={sounds.size} />}
    </div>}
    {!!history.length && <details className="wizard-progress-history" open={(analyzing && !draftsReady) || failed}>
      <summary>{tr('Выполнено')}</summary>
      <ul>{history.map((item) => <li key={item.id}><Glyph icon={Check} size={14} />{item.text}</li>)}</ul>
    </details>}
    {(run?.error || error) && <p className="error" role="alert">{systemMessage(error || run?.error)}</p>}
  </ProgressCard>
}
