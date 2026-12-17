import { localized, systemMessage, tr } from './i18n.ts'
import { useEffect, useState } from 'react'
import { uid, type FrameTarget, type Job, type Resolution, type WorkMode } from './model'

export class ApiError extends Error {
  constructor(
    message: string,
    public status: number,
  ) {
    super(message)
  }
}

export async function api<T>(path: string, body?: unknown, method?: string, signal?: AbortSignal): Promise<T> {
  const form = body instanceof FormData
  const response = await fetch('/api/' + path, {
    method: method || (body === undefined ? 'GET' : 'POST'),
    credentials: 'same-origin',
    cache: 'no-store',
    signal,
    headers: body !== undefined && !form ? { 'Content-Type': 'application/json' } : undefined,
    body: body === undefined ? undefined : form ? body : JSON.stringify(body),
  })
  if (!response.ok) {
    const info = await response.json().catch(() => null)
    throw new ApiError(
      typeof info?.detail === 'string' ? (response.status === 401 ? info.detail : systemMessage(info.detail))
        : tr('Сервер вернул HTTP ') + response.status,
      response.status,
    )
  }
  return response.json() as Promise<T>
}

export type ProviderModel = {
  id: string
  aliases?: string[]
  provider: string
  providerId?: string
  providerLabel?: string
  templateId?: string
  label: string
  configured: boolean
  modes?: string[]
  workModes?: WorkMode[]
  resolutions?: Resolution[]
  minSeconds?: number
  maxSeconds?: number
  maxSecondsByResolution?: Partial<Record<Resolution, number>>
  durations?: number[]
  integerSeconds?: boolean
  maxImages?: number
  selectionLimit?: number
  lastFrame?: boolean
  endOnlyMode?: 'native' | 'reference'
  motionReference?: boolean
  referenceFrames?: boolean
  referenceImageRoles?: boolean
  referenceOpeningField?: string
  referenceFields?: [string | null, string | null, string | null]
  modelAudio?: { default: boolean; outputOnly?: boolean; withoutReference?: boolean }
  audioReferenceWithoutFrames?: boolean
  fixedReferenceAudio?: boolean
  referenceAudioSetsMinimum?: boolean
  referenceSetsDuration?: boolean
  visualRefs?: number
  combinedImageLimit?: number
  referenceOnly?: boolean
  sourceImages?: string
  sizing?: string
  role?: string
  storyMusic?: boolean
  speechFirst?: boolean
  speechOnly?: boolean
  per1000?: number
  emotion?: boolean
  languages?: string[]
  gpu?: { name: string; vramGb: number; precision: string; usdPerHour: number }
}
export type AssistantProvider = 'openai' | 'openrouter'
export const assistantProviderNames: Record<string, string> = { openai: 'OpenAI', openrouter: 'OpenRouter', anthropic: 'Anthropic' }
export const assistantEffortNames = localized({
  auto: 'По умолчанию',
  none: 'Без рассуждений',
  minimal: 'Минимальное',
  low: 'Низкое',
  medium: 'Среднее',
  high: 'Высокое',
  xhigh: 'Очень высокое',
  max: 'Максимальное',
})
export type AssistantEffort = keyof typeof assistantEffortNames
export type AssistantSettings = {
  provider: string
  providerLabel?: string
  vision?: boolean
  model: string
  effort: AssistantEffort
  configured: boolean
  providers: Record<AssistantProvider, string>
  models: Record<AssistantProvider, { id: string; label: string; efforts: AssistantEffort[] }[]>
  customEfforts: AssistantEffort[]
}
export type Catalog = {
  assistant?: AssistantSettings
  canRetryAudio?: boolean
  timelineAudio?: boolean
  voiceLanguages?: string[]
  voicePresets?: Record<string, string[]>
  voicePresetGenders?: Record<string, 'female' | 'male'>
  voiceDesignLanguages?: string[]
  voiceSampleModels?: (ProviderModel & { sampleMode: 'design' | 'preset' | 'reference'; descriptionLimit: number })[]
  voiceDesignDescriptionLimit?: number
  catalog: Record<'image' | 'video' | 'audio', ProviderModel[]>
  connections: Record<string, boolean>
  balanceProviders?: BalanceProvider[]
  rolesReady?: Record<string, boolean>
  defaults: Partial<Record<
    'imageModel' | 'videoModel' | 'speechModel' | 'effectsModel' | 'musicModel' | 'filmMusicModel'
    | 'voiceReferenceModel' | 'russianVoiceReferenceModel' | 'voiceDesignModel' | 'voicePresetModel', string | null
  >>
  analysis: {
    configured: boolean
    vision: boolean
    frameCompositionModel?: string | null
    speech?: boolean
    languages?: string[]
  }
}
export type BalanceProvider = {
  id: string; adapter?: string; label?: string; configured: boolean; remaining: number | null; unit: string
  status?: string; error?: string
}
export function useCatalog(path: 'providers' | 'providers/settings' = 'providers') {
  const [value, setValue] = useState<Catalog>()
  const [error, fail] = useState('')
  const [nonce, reset] = useState(0)
  useEffect(() => {
    let alive = true
    api<Catalog>(path)
      .then((r) => {
        if (alive) {
          setValue(r)
          fail('')
        }
      })
      .catch((e) => {
        if (alive) fail(e.message)
      })
    return () => {
      alive = false
    }
  }, [nonce, path])
  return { value, setValue, error, refresh: () => reset((n) => n + 1) }
}
export async function uploadMedia(blob: Blob, projectId?: string, signal?: AbortSignal) {
  const ext: Record<string, string> = {
    'image/jpeg': 'jpg',
    'image/webp': 'webp',
    'image/png': 'png',
    'video/mp4': 'mp4',
    'video/webm': 'webm',
    'audio/wav': 'wav',
    'audio/mpeg': 'mp3',
    'audio/mp4': 'm4a',
    'audio/ogg': 'ogg',
    'text/plain': 'txt',
    'text/markdown': 'md',
    'application/rtf': 'rtf',
    'application/msword': 'doc',
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document': 'docx',
  }
  const form = new FormData()
  form.append(
    'file',
    blob,
    blob instanceof File ? blob.name : 'Материал.' + (ext[blob.type.split(';')[0]] || 'bin'),
  )
  const result = await api<{ media: { assetId: string }; durationMs?: number; hasVideo?: boolean; hasAudio?: boolean }>(
    projectId ? 'media?project=' + encodeURIComponent(projectId) : 'media',
    form,
    undefined,
    signal,
  )
  return { ...result, url: 'srv:' + result.media.assetId }
}
export async function upload(blob: Blob, projectId?: string, signal?: AbortSignal) {
  return (await uploadMedia(blob, projectId, signal)).url
}
export function serverUrl(key: string) {
  // Legacy media URLs may still be cached as immutable by browsers.
  return /^srv:[\da-f-]{36}$/i.test(key) ? '/api/v1/media/' + key.slice(4) : ''
}
export function notifyWorkspace() {
  window.dispatchEvent(new Event('kontrplan-sync'))
}

export async function requestJobStop(jobs: Job[]) {
  try {
    const receipt = await api<{ count: number }>('jobs/stop', { jobIds: jobs.map((job) => job.id) })
    return { ...receipt, failed: 0 }
  } catch (error) {
    if (!(error instanceof ApiError) || (error.status !== 404 && error.status !== 405)) throw error
  }

  // Older servers expose the per-job action. Clear their queued work before releasing running slots.
  let count = 0
  let failed = 0
  for (const status of ['queued', 'running']) {
    const results = await Promise.allSettled(jobs.filter((job) => job.status === status)
      .map((job) => api<Job>('jobs/' + encodeURIComponent(job.id) + '/cancel', {})))
    for (const result of results) {
      if (result.status === 'rejected') failed++
      else if (result.value.status === 'cancelled') count++
    }
  }
  return { count, failed }
}

export type Receipt = { ids: string[]; count: number; skipped: number }

// Retain the original client request ID across a lost response and a page reload.
const uncertainRequests = new Map<string, string>()
export async function submitJobs(body: Record<string, unknown>, sending?: (requestId: string) => void): Promise<Receipt> {
  const signature = JSON.stringify(body)
  const storageKey = 'kontrplan.submit.' + signature
  let id = uncertainRequests.get(signature)
  try {
    id ||= sessionStorage.getItem(storageKey) || undefined
  } catch {}
  id ||= uid()
  uncertainRequests.set(signature, id)
  try {
    sessionStorage.setItem(storageKey, id)
  } catch {}
  const clear = () => {
    uncertainRequests.delete(signature)
    try {
      sessionStorage.removeItem(storageKey)
    } catch {}
  }
  try {
    sending?.(id)
    const result = await api<Receipt>('submit', { ...body, requestId: id })
    clear()
    return result
  } catch (e) {
    if (e instanceof ApiError && e.status >= 400 && e.status < 500) clear()
    throw e
  }
}

export type QuoteRow = {
  promptPreview?: string
  promptWarnings?: string[]
  motionGuideView?: 'clay' | 'outline'
  keyframeCount?: number
  sourceMotion?: boolean
  optionalGuidesSkipped?: number
  visualDelivery?: 'references' | 'keyframes'
  visualReferenceCount?: number
  separateReferenceCount?: number
  visualSubjects?: string[]
  visualStyle?: string
  needsVisualKeyframe?: boolean
  characterOpening?: 'missing' | 'pending' | 'review' | 'reviewed'
  sceneId: string
  name: string
  slot: FrameTarget | null
  seconds: number
  sceneSeconds?: number
  voiceSeconds?: number
  speechDelivery?: 'recording' | 'reference' | 'timings' | 'duration'
  audioRequired?: boolean
  maxSeconds?: number
  cutAt?: number | null
  job?: Job
  alternatives?: { id: string; label: string; resolution: Resolution; seconds: number; reason: string; quote?: QuoteRow['quote'] | null }[]
  waitingForFrames?: boolean
  waitingForFirst?: boolean
  reason: string
  quote?: { amount: number | null; unit: string; note?: string }
}
export type Plan = { token: string; count: number; rows: QuoteRow[] }
