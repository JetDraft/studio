import { tr } from '../i18n.ts'
import { useState } from 'react'
import { LoaderCircle, Square } from 'lucide-react'
import { isActiveJob, jobGroup } from '../generationActivity'
import type { Job } from '../model'
import { useStudio } from '../session'
import { Button, Dialog, Field, Glyph } from './UI'

const groups = [
  ['all', 'Все задания'],
  ['audio', 'Озвучка, атмосфера и синхронизация губ'],
  ['video', 'Видео'],
  ['image', 'Кадры и образы'],
] as const

export function StopJobsDialog({ jobs, close, chooseGroup = false, scopeName }: {
  jobs: Job[]
  close: () => void
  chooseGroup?: boolean
  scopeName?: string
}) {
  const { p, stopJobs, stoppingJobs } = useStudio()
  const [group, setGroup] = useState('all')
  const active = jobs.filter(isActiveJob)
  const selected = group === 'all' ? active : active.filter((job) => jobGroup(job) === group)
  const queued = selected.filter((job) => job.status === 'queued').length
  const busy = selected.some((job) => stoppingJobs.has(job.id))
  return (
    <Dialog title={chooseGroup ? tr('Остановить задания') : tr('Остановить все задания')} sub={scopeName ?? (p.name || tr('Все проекты'))} close={close}
      footer={<>
        <Button onClick={close}>{tr('Назад')}</Button>
        <Button icon={Square} disabled={busy || !selected.length} onClick={async () => {
          if (await stopJobs(selected)) close()
        }}>
          {busy ? tr('Останавливаем…') : tr('Остановить · ') + selected.length}
        </Button>
      </>}>
      {chooseGroup && <Field label={tr('Какие задания остановить')}>
        <select value={group} disabled={busy} onChange={(event) => setGroup(event.target.value)}>
          {groups.map(([key, label]) => <option key={key} value={key}
            disabled={key !== 'all' && !active.some((job) => jobGroup(job) === key)}>{tr(label)}</option>)}
        </select>
      </Field>}
      <p className="note">{tr('В очереди · ')}{queued}{tr('. Выполняются · ')}{selected.length - queued}.</p>
      {selected.some((job) => job.submissionAttempted || job.providerTaskId) && (
        <p className="note">{tr('Для уже отправленных запросов остановка зависит от провайдера.')}</p>
      )}
    </Dialog>
  )
}

export function TrackStop({ jobs, label, inline = false }: {
  jobs: Job[]
  label: string
  inline?: boolean
}) {
  const { stopJobs, stoppingJobs } = useStudio()
  const busy = jobs.some((job) => stoppingJobs.has(job.id))
  return (
    <button type="button" className={(inline ? 'sound-retry' : 'quick-generate') + ' track-stop'}
      aria-label={label} title={label} disabled={busy} aria-busy={busy} onClick={() => void stopJobs(jobs)}>
      <Glyph icon={busy ? LoaderCircle : Square} size={12} />
      {inline && <span>{tr('Стоп')}</span>}
    </button>
  )
}
