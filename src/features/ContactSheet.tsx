import { tr } from '../i18n.ts'
import { filmStatus } from '../director'
import { useEffect, useState } from 'react'
import { Clapperboard, ListVideo } from 'lucide-react'
import { api } from '../api'
import { JobIdentification } from '../components/GenerationStatus'
import { Button, Empty, Picture } from '../components/UI'
import { FrameReview } from '../components/FrameReview'
import { generationLabel, jobStage } from '../generationActivity'
import { frameLabel, secondsText, type FrameTarget, type Job, type Keyframe } from '../model'
import { currentPage } from '../navigation'
import { submitExport } from '../projectExports'
import { useStudio } from '../session'

type SheetFrame = {
  slot: FrameTarget
  image: string
  ready: boolean
  generated: boolean
  review: Keyframe['review'] | null
  prompt: string
  at?: number
  job?: Job
}
type SheetScene = {
  id: string
  name: string
  seconds: number
  revision: number
  frames: SheetFrame[]
  renderable: boolean
}
type Sheet = {
  aspectRatio: '9:16' | '16:9'
  scenes: SheetScene[]
  counts: { total: number; ready: number; generated: number; reviewed: number }
}

function statusOf(frame: SheetFrame) {
  if (frame.generated) return tr('Сгенерирован')
  if (frame.ready) return tr('Выбран')
  if (frame.image) return tr('Исходный кадр')
  return tr('Кадр ожидается')
}

export function ContactSheet() {
  const { p, w, open, toast } = useStudio()
  const [sheet, setSheet] = useState<Sheet>()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [preview, setPreview] = useState<{ scene: SheetScene; frame: SheetFrame }>()
  const jobStamp = w.jobs
    .filter((job) => job.projectId === p.id && job.kind === 'image')
    .map((job) => `${job.id}:${job.status}:${job.updatedAt || job.time}`)
    .join('/')
  useEffect(() => {
    const controller = new AbortController()
    api<Sheet>('v1/actions/get_contact_sheet', { projectId: p.id }, undefined, controller.signal)
      .then(setSheet)
      .catch((failure: Error) => {
        if (!controller.signal.aborted) setError(failure.message)
      })
    return () => controller.abort()
  }, [p.id, p.updatedAt, jobStamp])

  async function animatic() {
    setBusy(true)
    setError('')
    try {
      const reply = await submitExport({
        projectId: p.id,
        draft: true,
        animatic: true,
      })
      const page = currentPage()
      if (page.projectId === p.id && page.section?.kind === 'contactSheet') open({ kind: 'queue', queueTab: 'exports', jobId: reply.ids[0] })
      toast(tr('Сборка чернового аниматика добавлена в очередь'))
    } catch (failure) {
      setError((failure as Error).message)
    } finally {
      setBusy(false)
    }
  }

  function frameCard(scene: SheetScene, frame: SheetFrame) {
    const job = frame.job
    const active = job?.status === 'queued' || job?.status === 'running'
    const label =
      frame.slot.startsWith('middle:') && frame.at !== undefined
        ? tr('Опорный кадр · ') + secondsText(frame.at)
        : frameLabel(frame.slot)
    return (
      <div className="contact-frame" key={frame.slot}>
        <h3>{label}</h3>
        {frame.image ? (
          <button
            className="contact-image"
            type="button"
            onClick={() => setPreview({ scene, frame })}
            aria-label={tr('Просмотреть ') + label.toLowerCase()}
          >
            <Picture asset={frame.image} />
          </button>
        ) : (
          <div className="contact-image empty-frame">
            <span>{frame.prompt ? tr('Запланирован') : tr('Пока пусто')}</span>
          </div>
        )}
        <small className="contact-frame-status">
          {statusOf(frame)}
          {frame.review ? tr(' · Проверен') : frame.ready ? tr(' · Ожидает проверки') : ''}
        </small>
        {job && (
          <details className="contact-job" open={active || !!job.recovery || undefined}>
            <summary>
              {job.status === 'done'
                ? tr('Задание готово')
                : active
                  ? jobStage(job)
                  : generationLabel(job)}
            </summary>
            <JobIdentification job={job} />
            <Button icon={ListVideo} onClick={() => open({ kind: 'queue', jobId: job.id })}>
              {job.recovery ? tr('Проверить отправку') : tr('Открыть задание')}
            </Button>
          </details>
        )}
      </div>
    )
  }

  return (
    <section
      className={'contact-sheet' + (sheet?.aspectRatio === '9:16' ? ' portrait' : '')}
      aria-label={tr('Кадры серии')}
    >
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {!sheet && !error && <p className="note">{tr('Загружаем контактный лист…')}</p>}
      {sheet &&
        (sheet.scenes.length ? (
          <>
            <div className="row-tools contact-summary">
              <span>
                {sheet.aspectRatio}{tr(' · В монтаже ')}{filmStatus(p).mounted}{tr(' из ')}{p.scenes.length}
                {' · '}{tr('Опорных кадров ')}{sheet.counts.ready}{tr(' из ')}{sheet.counts.total}{tr(' · проверено ')}{sheet.counts.reviewed}
              </span>
              <Button
                icon={Clapperboard}
                disabled={busy || !sheet.scenes.every((scene) => scene.renderable)}
                onClick={() => void animatic()}
              >
                {tr('Собрать черновой аниматик')}
              </Button>
            </div>
            <div className="contact-grid">
              {sheet.scenes.map((scene, index) => (
                <article className="studio-card contact-scene" key={scene.id}>
                  <div className="row-tools">
                    <h2>
                      {String(index + 1).padStart(2, '0')} · {scene.name}
                    </h2>
                    <span>{secondsText(scene.seconds)}</span>
                  </div>
                  <div className="contact-pair">
                    {scene.frames
                      .filter((frame) => !frame.slot.startsWith('middle:'))
                      .map((frame) => frameCard(scene, frame))}
                  </div>
                  {scene.frames.some((frame) => frame.slot.startsWith('middle:')) && (
                    <div className="contact-middle">
                      {scene.frames
                        .filter((frame) => frame.slot.startsWith('middle:'))
                        .map((frame) => frameCard(scene, frame))}
                    </div>
                  )}
                </article>
              ))}
            </div>
          </>
        ) : (
          <Empty title={tr('Добавьте сцены для контактного листа')} />
        ))}
      {preview && (
        <FrameReview projectId={p.id} scene={preview.scene} frame={preview.frame} close={() => setPreview(undefined)} />
      )}
    </section>
  )
}
