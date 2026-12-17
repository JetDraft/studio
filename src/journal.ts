import { tr } from './i18n.ts'
import { frameLabel, timelineKeys, type Job, type Project, type Workspace } from './model.ts'

export type JournalFile = {
  output: string
  name: string
  poster?: string
  type: 'image' | 'video' | 'audio'
}
export type JournalMedia = JournalFile & { job: Job }

export function journalMedia({ jobs, log, projects }: Pick<Workspace, 'jobs' | 'log' | 'projects'>) {
  const byId = new Map<string, JournalMedia>()
  for (const job of jobs) {
    if (!job.output || job.spec?.exportFormat === 'package' || (job.status !== 'done' && job.status !== 'stale')) continue
    const kind = job.kind || job.spec.kind
    const type = kind === 'export' ? 'video' : kind === 'voiceover' ? 'audio' : kind
    if (type === 'image' || type === 'video' || type === 'audio') {
      byId.set(job.id, { job, type, output: job.output, name: job.name, poster: job.poster })
    }
  }
  const projectIds = new Map<string, string | undefined>()
  for (const project of projects) {
    projectIds.set(project.name, projectIds.has(project.name) ? undefined : project.id)
  }
  const linked = new Map<string, JournalMedia>()
  const used = new Set<string>()
  for (const entry of log) {
    const media = entry.jobId && byId.get(entry.jobId)
    if (!media || media.job.projectId !== (entry.projectId || projectIds.get(entry.project))) continue
    linked.set(entry.id, media)
    used.add(media.job.id)
  }
  // Older completion entries carry the scene name and the time of Store.finish.
  const completions = [...byId.values()].filter(({ job }) => job.finishedAt != null)
    .sort((a, b) => b.job.finishedAt! - a.job.finishedAt!)
  for (const entry of log) {
    if (entry.jobId) continue
    const status = entry.text === 'Результат сохранён' ? 'done'
      : entry.text === 'Входы изменились · результат в очереди' ? 'stale' : undefined
    if (!status) continue
    const projectId = entry.projectId || projectIds.get(entry.project)
    const media = completions.find(({ job }) =>
      !used.has(job.id) && job.projectId === projectId && job.name === entry.detail &&
      job.status === status && job.finishedAt! <= entry.time && entry.time - job.finishedAt! <= 5000,
    )
    if (media) {
      linked.set(entry.id, media)
      used.add(media.job.id)
    }
  }
  return linked
}

export function projectJournalFiles(project: Project): JournalFile[] {
  const files = new Map<string, JournalFile>()
  function add(file: JournalFile) {
    if (file.output && !files.has(file.output)) files.set(file.output, file)
  }
  for (const scene of project.scenes) {
    for (const take of scene.takes) {
      add({ type: 'video', output: take.url, poster: take.poster, name: tr('Дубль · ') + scene.name })
    }
    if (scene.source) {
      add({ type: 'video', output: scene.source.url, poster: scene.source.poster, name: tr('Исходник · ') + scene.name })
    }
    for (const { slot, key } of timelineKeys(scene)) {
      add({ type: 'image', output: key.image, name: frameLabel(slot) + ' · ' + scene.name })
    }
  }
  for (const visual of project.visuals) {
    for (const look of visual.looks) {
      add({ type: 'image', output: look.image, name: visual.name + ' · ' + look.name })
    }
  }
  return [...files.values()]
}
