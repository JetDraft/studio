import { localized, systemMessage, tr } from '../i18n.ts'
import { useEffect, useState } from 'react'
import { Images, Route, ScanSearch, Slice } from 'lucide-react'
import { api, notifyWorkspace, submitJobs } from '../api'
import { Button, Picture } from '../components/UI'
import { timecode, type Scene } from '../model'
import { useStudio } from '../session'

type SourceMatch = {
  asset: string
  frame: number
  fromFrame: number
  time: number
  fromTime: number
  through: number
  method: 'points' | 'region'
}
type RoutePlan = {
  current: boolean
  returns: SourceMatch[]
  scenes: {
    id: string
    anchors: { frame: number; at: number; image: string; reason: string }[]
    splitAt: number | null
  }[]
}

const reasons: Record<string, string> = localized({
  first: 'Начало',
  last: 'Конец',
  return: 'Возврат к месту',
  turn: 'Смена ракурса',
  camera_view: 'Опорный ракурс',
  pan_start: 'Начало разворота',
  detail: 'Появление фигуры',
  approach: 'До поворота',
  reference: 'Первый вид места',
  interval: 'Промежуточный ракурс',
})
const sourceThumb = (asset: string, frame: number) =>
  '/api/v1/media/' + encodeURIComponent(asset) + '/frames/' + frame + '?thumb=true'

function sourceTime(seconds: number) {
  const milliseconds = Math.max(0, Math.round(seconds * 1000))
  const minutes = Math.floor(milliseconds / 60_000)
  const remainder = milliseconds % 60_000
  return String(minutes).padStart(2, '0') + ':' +
    String(Math.floor(remainder / 1000)).padStart(2, '0') + '.' +
    String(remainder % 1000).padStart(3, '0')
}

export function Continuity() {
  const { p, w, open, refresh, toast } = useStudio()
  const [snapshot, setSnapshot] = useState<{ input: string; plan: RoutePlan }>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const latest = w.jobs.find((job) => job.projectId === p.id && job.kind === 'continuity')
  const readyId = latest?.status === 'done' ? latest.id : undefined
  const input = JSON.stringify(p.scenes.map((s) => [s.id, s.source?.url, s.source?.start, s.source?.duration, s.seconds]))
  const plan = snapshot?.input === input ? snapshot.plan : undefined
  const hasGuides = p.scenes.some((scene) => [scene.keys.first, ...(scene.middleKeys || []), scene.keys.last]
    .some((key) => key.continuity?.image && key.continuity.image === key.originalImage))
  const running = latest?.status === 'queued' || latest?.status === 'running'

  useEffect(() => {
    if (!readyId) return
    const controller = new AbortController()
    api<RoutePlan>('projects/' + p.id + '/continuity/' + readyId, undefined, undefined, controller.signal)
      .then((result) => setSnapshot({ input, plan: result }))
      .catch((e: Error) => { if (!controller.signal.aborted) setError(e.message) })
    return () => controller.abort()
  }, [input, p.id, readyId])

  async function analyze() {
    setBusy(true)
    setError('')
    try {
      await submitJobs({ kind: 'continuity', projectId: p.id })
      await refresh()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  async function apply() {
    if (!readyId) return
    setBusy(true)
    setError('')
    try {
      const result = await api<{ guideCount: number }>('v1/actions/apply_continuity', {
        projectId: p.id, jobId: readyId,
      })
      notifyWorkspace()
      await refresh()
      toast(result.guideCount ? tr('Опоры маршрута расставлены') : tr('Опоры уже расставлены'))
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  async function split(scene: Scene, at: number) {
    setBusy(true)
    setError('')
    try {
      await api('v1/actions/split_scene', {
        projectId: p.id, sceneId: scene.id, revision: scene.revision, at, sharedReshootGuide: true,
      })
      await submitJobs({ kind: 'continuity', projectId: p.id })
      notifyWorkspace()
      await refresh()
    } catch (e) {
      setError((e as Error).message)
      await refresh()
    } finally {
      setBusy(false)
    }
  }

  const matches = plan?.returns || []
  return (
    <section className="route-panel">
      <p>{tr('JetDraft находит смены ракурса и возвраты к одному месту в исходном видео. При подготовке опор он сверяет видимые фигуры с оригиналом.')}</p>
      {running && <p className="note" role="status">{systemMessage(latest.progress) || tr('Анализ маршрута в очереди')}…</p>}
      {readyId && !plan && !error && <p className="note" role="status">{tr('Загружаем ракурсы и опоры…')}</p>}
      {(error || (latest?.status === 'error' && latest.error)) &&
        <p className="error" role="alert">{systemMessage(error || latest?.error)}</p>}
      {plan && !plan.current && <p className="note">{tr('Обновите анализ маршрута.')}</p>}
      {plan?.current && (
        <>
          <h3>{tr('Повторные ракурсы')}</h3>
          {matches.length === 0 && <p className="note">{tr('Уверенных совпадений между удалёнными моментами пока нет.')}</p>}
          <div className="route-views">
            {matches.map((view) => (
              <figure key={view.asset + ':' + view.frame + ':' + view.method}>
                <div>
                  <img loading="lazy" src={sourceThumb(view.asset, view.fromFrame)} alt={tr('Ранний вид, ') + sourceTime(view.fromTime)} />
                  <img loading="lazy" src={sourceThumb(view.asset, view.frame)} alt={tr('Повторный вид, ') + sourceTime(view.time)} />
                </div>
                <figcaption>{sourceTime(view.fromTime)} → {sourceTime(view.time)} · {view.method === 'region' ? tr('Виден тот же участок') : tr('Совпали ориентиры')}</figcaption>
              </figure>
            ))}
          </div>
          <h3>{tr('Опорные кадры')}</h3>
          {plan.scenes.map((part) => {
            const scene = p.scenes.find((s) => s.id === part.id)
            return (
              <details key={part.id} open={plan.scenes.length === 1}>
                <summary>{scene?.name} · {part.anchors.length}{tr(' кадров')}</summary>
                {part.splitAt !== null && scene && (
                  <div className="row-tools">
                    <p className="note">{tr('Разделите сцену, чтобы поставить опоры плотнее.')}</p>
                    <Button icon={Slice} disabled={busy || running}
                      onClick={() => void split(scene, part.splitAt!)}>{tr('Разделить на ')}{timecode(part.splitAt)}</Button>
                  </div>
                )}
                <div className="route-guides">
                  {part.anchors.map((anchor) => (
                    <figure key={anchor.reason + ':' + anchor.frame}>
                      <Picture asset={anchor.image} alt={reasons[anchor.reason]} />
                      <figcaption>{sourceTime(anchor.at)} · {reasons[anchor.reason]}</figcaption>
                    </figure>
                  ))}
                </div>
              </details>
            )
          })}
        </>
      )}
      <div className="actions">
        <Button icon={ScanSearch} disabled={busy || running || plan?.current} onClick={() => void analyze()}>
          {plan ? tr('Обновить анализ') : tr('Проанализировать маршрут')}
        </Button>
        <Button icon={Route} disabled={busy || !plan?.current} onClick={() => void apply()}>
          {tr('Поставить опоры')}
        </Button>
        <Button primary icon={Images} disabled={busy || !hasGuides || !plan?.current}
          onClick={() => open({ kind: 'batchImages', continuityOnly: true })}>
          {tr('Подготовить опоры')}
        </Button>
      </div>
    </section>
  )
}
