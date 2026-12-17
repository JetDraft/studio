import { byLocale, locale, modelLabel, systemMessage, tr } from '../i18n.ts'
import { CircleAlert, Clock3, ListVideo, LoaderCircle } from 'lucide-react'
import { estimateVideoDuration, generationLabel, jobErrorMessage, jobStage, jobUpdateTime, providerIsQueued, providerPercent } from '../generationActivity'
import { useEffect, useMemo, useState } from 'react'
import type { Job } from '../model'
import { useStudio } from '../session'
import { Button, Glyph } from './UI'

export function GenerationMark({ job }: { job: Job }) {
  const icon =
    job.status === 'running' ? LoaderCircle : job.status === 'queued' ? Clock3 : CircleAlert
  return (
    <i className={'generation-mark ' + job.status} aria-hidden="true">
      <Glyph icon={icon} size={15} />
    </i>
  )
}

const clock = byLocale(() => new Intl.DateTimeFormat(locale, { timeStyle: 'medium' }))
function elapsed(ms: number) {
  const seconds = Math.max(0, Math.floor(ms / 1000))
  return seconds < 60 ? seconds + tr(' с') : Math.floor(seconds / 60) + tr(' мин ') + String(seconds % 60).padStart(2, '0') + tr(' с')
}

export function SendingProgress({ name }: { name: string }) {
  return <div className="generation-status" role="status">
    <strong>{name}</strong>
    <span>{tr('Отправляем задание…')}</span>
    <progress aria-label={tr('Отправка задания')} />
  </div>
}

function useJobTiming(job: Job) {
  const { w } = useStudio()
  const [time, setTime] = useState(Date.now)
  useEffect(() => {
    const timer = window.setInterval(() => setTime(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [])
  const since = job.providerCheckedAt ? Math.max(0, time - job.providerCheckedAt) : 0
  const checking = job.phase === 'processing' || job.phase === 'waiting'
  const stale = checking && (since >= 60000 || (!job.providerCheckedAt && time - (job.submittedAt || job.time) >= 60000))
  const expected = useMemo(() => estimateVideoDuration(job, w.jobs), [job, w.jobs])
  const duration = elapsed(time - (job.startedAt || job.time))
  const pct = stale ? undefined : providerPercent(job)
  const remaining = expected && !stale ? expected - Math.max(0, time - (job.submittedAt || time)) : undefined
  const estimatedPercent = expected && remaining !== undefined && remaining > 0
    ? 100 * (1 - remaining / expected) : undefined
  const estimate = remaining === undefined ? undefined : remaining <= 0 ? tr('Дольше обычного')
    : tr('Осталось ≈ ') + (remaining <= 30_000 ? tr('30 с') : Math.ceil(remaining / 60_000) + tr(' мин'))
  return { since, checking, stale, duration, pct, estimate, estimatedPercent }
}

export function TimelineVideoProgress({ job, name, onClick }: { job: Job; name: string; onClick: () => void }) {
  const { stale, duration, pct, estimate, estimatedPercent } = useJobTiming(job)
  const stage = jobStage(job)
  const label = job.phase === 'processing' && !providerIsQueued(job) ? generationLabel(job) : stage
  const amount = pct === undefined ? undefined : pct + '%'
  const detail = [name, stage, amount && tr('Готовность у провайдера · ') + amount, estimate, tr('Прошло ') + duration,
    stale && tr('Статус давно не обновлялся')].filter(Boolean).join('\n')
  return <button type="button" className="pending-clip working-clip video-progress-clip" data-job-state={job.status}
    title={detail} aria-label={detail} onClick={onClick}>
    <GenerationMark job={job} />
    <span>{[stale ? tr('Ожидаем обновления') : label, amount, estimate || duration].filter(Boolean).join(' · ')}</span>
    <progress className="video-progress-meter" max={100} value={pct ?? estimatedPercent} aria-hidden="true" />
  </button>
}

export function JobProgress({ job, showActivity = false, compact = false }: {
  job: Job
  showActivity?: boolean
  compact?: boolean
}) {
  const { since, checking, stale, duration, pct, estimate, estimatedPercent } = useJobTiming(job)
  const speech = job.timelineSpeechProgress
  const status = jobStage(job)
  return <div className="job-progress">
    <strong>{status}{pct !== undefined && ' · ' + pct + '%'}</strong>
    {pct !== undefined && <progress aria-label={tr('Готовность у провайдера')} max={100} value={pct} />}
    {pct === undefined && estimatedPercent !== undefined &&
      <progress aria-label={tr('Оценка времени генерации')} max={100} value={estimatedPercent} aria-valuetext={estimate} />}
    {speech && <>
      <progress aria-label={tr('Записанные сцены')} max={speech.total} value={speech.ready} />
      <small>{tr('Записано сцен с репликами · ')}{speech.ready}{tr(' из ')}{speech.total}</small>
    </>}
    {showActivity && !speech && pct === undefined && estimatedPercent === undefined && <progress aria-label={status} />}
    {job.progress && status !== systemMessage(job.progress) && <span>{systemMessage(job.progress)}</span>}
    <small>{job.status === 'queued' ? tr('В очереди') : tr('В работе')} · {duration}{estimate && ' · ' + estimate}</small>
    {!compact && job.providerCheckedAt && <small>{tr('Последний ответ провайдера в ')}{clock().format(job.providerCheckedAt)}
      {checking && ' · ' + Math.floor(since / 1000) + tr(' с назад')}</small>}
    {stale &&
      <span className="note">{tr('Статус давно не обновлялся. Результат ещё не подтверждён.')}</span>}
  </div>
}

export function GenerationStatus({ job, previousFrame = false, compact = false }: {
  job: Job
  previousFrame?: boolean
  compact?: boolean
}) {
  const { open } = useStudio()
  const active = job.status === 'queued' || job.status === 'running'
  const label = generationLabel(job)
  const detail = !active
    ? jobErrorMessage(job) || tr('Уточните статус отправленного запроса в очереди.')
    : job.phase === 'waiting_frames'
      ? tr('Видео запустится, когда оба кадра будут готовы.')
      : systemMessage(job.progress) || (job.phase === 'submitting' ? tr('Ожидаем ответ модели') : '')
  return (
    <section
      className={'generation-status' + (active ? '' : ' unresolved')}
      aria-label={tr('Состояние задания')}
    >
      <div className="generation-summary" role="status">
        <GenerationMark job={job} />
        <div>
          <strong>{label}</strong>
          <small>{modelLabel(job.spec.model)}</small>
        </div>
      </div>
      {active && <JobProgress job={job} compact={compact} />}
      {!active && detail && <p>{/safety system|safety_violations|content_policy_violation/i.test(detail)
        ? tr('Провайдер отклонил запрос по правилам содержимого.') : detail}</p>}
      {previousFrame && <p>{tr('Показан ранее сохранённый кадр.')}</p>}
      {!compact && <JobIdentification job={job} />}
      <Button icon={ListVideo} onClick={() => open({ kind: 'queue', jobId: job.id })}>
        {job.recovery && job.submissionState !== 'accepted' ? tr('Разобраться с отправкой') : tr('Открыть задание')}
      </Button>
    </section>
  )
}

export function JobIdentification({ job }: { job: Job }) {
  const lastUpdate = jobUpdateTime(job)
  return (
    <div className="job-identification">
      <small>{job.providerTaskId ? tr('ID провайдера') : tr('ID запроса')} · <code>{job.providerTaskId || job.stepRequestId || job.id}</code></small>
      {!!lastUpdate && <small>{tr('Обновлено · ')}<time dateTime={new Date(lastUpdate).toISOString()}>{new Date(lastUpdate).toLocaleString(locale)}</time></small>}
    </div>
  )
}
