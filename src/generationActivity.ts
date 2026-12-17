import { byLocale, locale, localized, systemMessage, tr } from './i18n.ts'
import { frameInput, keyFor, type AudioLane, type Scene, type Job, type FrameTarget } from './model.ts'

type SceneJobs = Partial<Record<FrameTarget | 'video' | 'voiceover' | 'audio', Job>>

export function isActiveJob(job: Job | undefined): job is Job & { status: 'queued' | 'running' } {
  return job?.status === 'queued' || job?.status === 'running'
}

export function isExportJob(job: Job) {
  return job.kind === 'export' || String(job.spec?.kind) === 'export'
}

// Job names also contain free-form project, scene and character names.
const exportLabels = ['Быстрый фильм', 'Фильм из выбранных версий', 'Пакет проекта', 'Аниматик',
  'Схема движения · контуры', 'Схема движения · серые объёмы']
const jobLabels = ['схема движения', 'голос', 'речь исходника', 'атмосфера', 'Атмосфера', 'Музыка',
  'исходная речь', 'озвучка', 'образец голоса', 'синхронизация губ', 'озвучка после синхронизации', 'весь таймлайн',
  'музыка фильма', 'звук папки']
export function jobTitle(job: Job) {
  const { name } = job
  if (name === 'Озвучка · весь таймлайн' || name === 'Атмосфера · весь таймлайн')
    return name.split(' · ').map((part) => tr(part)).join(' · ')
  const labels = isExportJob(job) ? exportLabels : jobLabels
  const suffix = labels.find((label) => name.endsWith(' · ' + label))
  if (suffix) return name.slice(0, -suffix.length) + tr(suffix)
  if (job.spec.lookName && name.startsWith('Образ · ')) return name.replace('Образ · ', tr('Образ · '))
  if (job.kind === 'audio' && name.startsWith('Звуковая дорожка · '))
    return name.replace('Звуковая дорожка · ', tr('Звуковая дорожка · '))
  return name
}

export function hasQueueVideo(job: Job) {
  return !!job.output && (job.status === 'done' || job.status === 'stale') &&
    job.spec.exportFormat !== 'package' && (job.spec.kind === 'video' || job.kind === 'video' || isExportJob(job))
}

export function jobGroup(job: Job) {
  if (job.spec.kind === 'audio' || job.spec.voiceSync) return 'audio'
  if (job.spec.kind === 'video') return 'video'
  if (job.spec.kind === 'image') return 'image'
  return 'other'
}

export function projectGenerationJobs(jobs: Job[], projectId: string, include = (job: Job) =>
  job.status === 'queued' || job.status === 'running' || !!job.blocksGeneration) {
  const scenes = new Map<string, SceneJobs>()
  for (const job of jobs) {
    if (job.projectId !== projectId || !include(job)) continue
    const { kind, slot } = job.spec
    if (kind !== 'image' && kind !== 'video' && kind !== 'audio') continue
    const target = kind === 'image' ? slot ?? 'first' : job.kind === 'voiceover' ? 'voiceover' : kind
    const ids = job.timelineScenes ? Object.keys(job.timelineScenes) : job.sceneId ? [job.sceneId] : []
    for (const id of ids) {
      const entries = scenes.get(id) ?? {}
      if (entries[target]) continue // The server returns the most recent jobs first.
      entries[target] = job.timelineScenes ? { ...job, revision: job.timelineScenes[id] } : job
      scenes.set(id, entries)
    }
  }
  return scenes
}

function audioFailure(job: Job | undefined, revision: number): job is Job {
  return job?.status === 'error' && !job.blocksGeneration && job.revision === revision
}

function soundJobs(jobs: SceneJobs | undefined, lane?: AudioLane) {
  if (lane === 'voice') return [jobs?.voiceover]
  if (lane === 'effects') return [jobs?.audio]
  if (lane === 'music' || lane === 'model') return []
  return [jobs?.voiceover, jobs?.audio]
}

export function retryableAudioJobs(jobs: SceneJobs | undefined, revision: number, lane?: AudioLane) {
  return soundJobs(jobs, lane).filter((job): job is Job =>
    audioFailure(job, revision) && job.phase !== 'archived' &&
    (!job.providerTaskId || job.submissionState === 'rejected' || job.providerTerminalError === true),
  )
}

export function sceneAudioJob(jobs: SceneJobs | undefined, revision: number, lane?: AudioLane) {
  const audioJobs = soundJobs(jobs, lane)
  const active = audioJobs.find((job) => job?.status === 'running')
    ?? audioJobs.find((job) => job?.status === 'queued')
  const failure = audioJobs.find((job) =>
    audioFailure(job, revision) &&
    (!active || (job.batchId !== undefined && job.batchId === active.batchId)),
  )
  return failure ?? active ?? audioJobs.find((job) => job?.blocksGeneration)
}

export function failedFrameAttempt(attempts: Map<string, SceneJobs>, scene: Scene, slot: FrameTarget) {
  const job = attempts.get(scene.id)?.[slot]
  const key = keyFor(scene, slot)
  return job?.status === 'error' && !job.blocksGeneration && job.spec.start === frameInput(scene, slot)
    && !!job.spec.geometryOnly === !!key?.geometryOnly
    && (!key?.geometryOnly || !!job.spec.preserveSmallObjects === (key.preserveSmallObjects ?? true))
    ? job : undefined
}

export function failedVideoAttempt(attempts: Map<string, SceneJobs>, scene: Scene) {
  const job = attempts.get(scene.id)?.video
  return job?.status === 'error' && !job.blocksGeneration && job.revision === scene.revision
    ? job : undefined
}

export function newVideoFailures(previous: Job[], jobs: Job[]) {
  const errors = new Set(previous.filter((job) => job.status === 'error').map((job) => job.id))
  return jobs.filter((job) => job.spec.kind === 'video' && !job.spec.voiceSync && job.status === 'error' && !errors.has(job.id))
}

const inputNames = localized({ text: 'текст запроса', image: 'изображения', audio: 'звук', video: 'видео' })
const inputList = byLocale(() => new Intl.ListFormat(locale))
function viduBlockedInput(job: Job) {
  if (job.provider !== 'vidu' || !/\bAuditSubmitIllegal\b/.test(job.error || '')) return
  const names = job.providerBlockedInputs?.map((input) => inputNames[input]).filter(Boolean)
  return names?.length ? inputList().format(names) : 'материалы'
}

export function jobErrorMessage(job: Job) {
  if (job.recovery === 'review') return tr('Ответ провайдера потерян. Сверьте отправку по ID и времени перед новым запросом.')
  const input = viduBlockedInput(job)
  if (!input) return job.error && systemMessage(job.error)
  return tr('Vidu отклонил ') + (input === 'материалы' ? tr('входные материалы') : input) +
    tr(' при проверке (AuditSubmitIllegal).')
}

export function generationLabel(job: Job) {
  const score = job.spec.audioRole === 'design' || job.spec.audioRole === 'music'
  if (job.status === 'cancelled') return tr('Остановлено в студии')
  if (job.recovery) return job.submissionState === 'accepted'
    ? tr('Получение результата прервано')
    : tr('Результат отправки неизвестен')
  if (job.status === 'error' && !job.blocksGeneration) {
    if (job.spec.kind === 'audio') {
      if (job.provider === 'fal' && /\bexhausted balance\b/i.test(job.error || '')) return tr('Баланс fal.ai исчерпан')
      return job.kind === 'voiceover' ? tr('Ошибка озвучки') : score ? tr('Ошибка записи звуковой дорожки') : tr('Ошибка генерации атмосферы')
    }
    if (job.spec.voiceSync) return tr('Ошибка синхронизации губ')
    if (job.spec.kind === 'image') return job.frameCompositionModel && !job.frameComposition ? tr('Ошибка разбора исходника') : tr('Ошибка генерации кадра')
    if (job.spec.kind === 'video') {
      const input = viduBlockedInput(job)
      return input ? tr('Vidu отклонил ') + (input === 'материалы' ? tr('материалы') : input) : tr('Ошибка генерации видео')
    }
  }
  if (job.status !== 'queued' && job.status !== 'running') return tr('Проверить задание')
  if (job.phase === 'balance-hold') return tr('Пауза · недостаточно средств')
  if (job.phase === 'waiting_frames') return tr('Ждёт ключевых кадров')
  if (job.phase === 'waiting_voice') return tr('Ждёт озвучки')
  if (job.status === 'queued' && job.phase === 'waiting_first') return tr('Ждёт начального кадра')
  if (job.status === 'queued') {
    if (job.kind === 'voiceover') return tr('Озвучка в очереди')
    if (job.spec.kind === 'audio') return score ? tr('Звуковая дорожка в очереди') : tr('Атмосфера в очереди')
    return tr('В очереди')
  }
  if (job.kind === 'voiceover') {
    if (job.phase === 'rendering') return tr('Сборка озвучки')
    const count = job.timelineSpeechProgress
    return count ? tr('Речь · {0} из {1}', count.ready, count.total) : tr('Генерация озвучки')
  }
  if (job.spec.kind === 'audio') return score ? tr('Запись звуковой дорожки') : tr('Генерация атмосферы')
  if (job.frameCompositionModel && !job.frameComposition) return tr('Разбор исходного кадра')
  if (job.phase === 'preparing') return tr('Подготовка')
  if (job.phase === 'downloading') return tr('Получение результата')
  if (job.phase === 'waiting') return tr('Ожидание ответа')
  if (job.spec.voiceSync) return tr('Синхронизация губ')
  return job.spec.kind === 'image' ? tr('Генерация кадра') : tr('Генерация видео')
}

export function jobUpdateTime(job: Job) {
  return job.updatedAt || Math.max(job.providerCheckedAt || 0, job.finishedAt || 0, job.submittedAt || 0, job.startedAt || 0, job.time)
}

export function providerIsQueued(job: Job) {
  return ['in_queue', 'queueing', 'queued', 'created', 'pending'].includes(job.providerState?.toLowerCase() || '')
}

export function providerPercent(job: Job) {
  const percent = job.providerPercent
  return job.phase === 'processing' && typeof percent === 'number' && percent >= 0 && percent <= 100
    ? percent : undefined
}

function generatedVideo(job: Job) {
  return (job.kind === 'video' || !job.kind) && job.spec.kind === 'video' &&
    !job.spec.voiceSync && !job.manualImport
}

export function estimateVideoDuration(job: Job, history: Job[]) {
  if (!generatedVideo(job) || job.status !== 'running' || job.phase !== 'processing' ||
      !job.submittedAt || job.submissionState === 'completed' || providerIsQueued(job)) return
  const { model, resolution, inputMode, seconds } = job.spec
  if (!Number.isFinite(seconds) || seconds <= 0) return
  const tolerance = Math.max(1, seconds * 0.2)
  const samples: number[] = []
  // Workspace jobs are ordered newest first. Measure from submission through the saved result.
  for (const previous of history) {
    if (previous.status !== 'done' || !generatedVideo(previous) ||
        previous.spec.model !== model || previous.spec.resolution !== resolution ||
        (previous.provider && job.provider && previous.provider !== job.provider) ||
        previous.spec.inputMode !== inputMode ||
        !(Math.abs(previous.spec.seconds - seconds) <= tolerance) ||
        !previous.submittedAt || !previous.finishedAt) continue
    const duration = previous.finishedAt - previous.submittedAt
    if (!Number.isFinite(duration) || duration <= 0) continue
    samples.push(duration)
    if (samples.length === 9) break
  }
  if (samples.length < 2) return
  samples.sort((a, b) => a - b)
  const middle = Math.floor(samples.length / 2)
  return (samples[middle] + samples[Math.ceil(samples.length / 2) - 1]) / 2
}

export function jobStage(job: Job) {
  if (job.status === 'queued') {
    if (job.phase === 'waiting_frames') return tr('Ожидает ключевых кадров')
    if (job.phase === 'waiting_first') return tr('Ожидает начального кадра')
    if (job.phase === 'waiting_cast') return tr('Ожидает голоса предыдущей сцены')
    if (job.phase === 'waiting_voice') return tr('Ожидает озвучку')
    return tr('В очереди студии')
  }
  if (job.phase === 'waiting') return tr('Связь с провайдером прервана. Студия повторяет опрос')
  if (job.phase === 'downloading') return tr('Результат готов. Скачиваем файл')
  if (job.phase === 'submitting') return tr('Запрос отправляется. Ожидаем ответ провайдера')
  if (job.phase === 'processing') {
    const status = job.providerState?.toLowerCase()
    if (providerIsQueued(job))
      return tr('В очереди провайдера') + (job.queuePosition != null ? tr(' · перед заданием ') + job.queuePosition : '')
    if (['in_progress', 'processing', 'running', 'generating'].includes(status || '')) return tr('Провайдер обрабатывает задание')
    return tr('Запрос принят. Ожидаем результат провайдера')
  }
  return systemMessage(job.progress) || (job.phase === 'preparing' ? tr('Подготавливаем материалы') : tr('Обработка на сервере'))
}
