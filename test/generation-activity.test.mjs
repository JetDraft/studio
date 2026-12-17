import test from 'node:test'
import assert from 'node:assert/strict'
import {
  projectGenerationJobs,
  retryableAudioJobs,
  sceneAudioJob,
  estimateVideoDuration,
  failedFrameAttempt,
  failedVideoAttempt,
  generationLabel,
  hasQueueVideo,
  isActiveJob,
  isExportJob,
  jobErrorMessage,
  jobGroup,
  jobStage,
  newVideoFailures,
  providerPercent,
} from '../src/generationActivity.ts'
import { blankScene } from '../src/model.ts'

const job = (kind, slot, status, fields = {}) => ({
  projectId: 'film',
  sceneId: 'plan-17',
  spec: { kind, slot },
  status,
  ...fields,
})
const sceneAudio = (revision, ...jobs) => sceneAudioJob(
  projectGenerationJobs(jobs, 'film', (entry) => entry.spec.kind === 'audio').get('plan-17'),
  revision,
)
test('Queue player is available for completed movies and takes, including unselected versions', () => {
  const output = 'srv:movie'
  for (const kind of ['video', 'export']) {
    for (const status of ['done', 'stale']) {
      const result = job(kind, null, status, { output })
      assert.equal(hasQueueVideo(result), true)
      assert.equal(isExportJob(result), kind === 'export')
    }
    assert.equal(hasQueueVideo(job(kind, null, 'done')), false)
    for (const status of ['queued', 'running', 'error', 'cancelled'])
      assert.equal(hasQueueVideo(job(kind, null, status, { output })), false)
  }
  const film = job('export', null, 'done', { output, kind: 'export' })
  film.spec.exportFormat = 'mp4'
  assert.equal(hasQueueVideo(film), true)
  film.spec.exportFormat = 'package'
  assert.equal(hasQueueVideo(film), false)
  for (const kind of ['audio', 'image']) assert.equal(hasQueueVideo(job(kind, null, 'done', { output })), false)
})
test('An acknowledged request, a provider queue and an interrupted poll have distinct stages', () => {
  const running = job('video', null, 'running', { phase: 'processing' })
  assert.match(jobStage({ ...running, providerState: 'awaiting_result' }), /Ожидаем результат/)
  assert.match(jobStage({ ...running, providerState: 'IN_QUEUE', queuePosition: 4 }), /перед заданием 4/)
  assert.match(jobStage({ ...running, providerState: 'processing' }), /обрабатывает/)
  assert.match(jobStage({ ...running, phase: 'waiting' }), /повторяет опрос/)
  const interrupted = job('audio', null, 'error', { kind: 'voiceover', recovery: 'resume', providerTaskId: 'known' })
  assert.equal(generationLabel({ ...interrupted, submissionState: 'accepted' }), 'Получение результата прервано')
  assert.equal(generationLabel({ ...interrupted, submissionState: 'uncertain' }), 'Результат отправки неизвестен')
})

test('A frame reports its original-photo reading before its image render', () => {
  const reading = job('image', 'first', 'running', { frameCompositionModel: 'vision' })
  assert.equal(generationLabel(reading), 'Разбор исходного кадра')
  assert.equal(generationLabel({ ...reading, status: 'error' }), 'Ошибка разбора исходника')
  assert.equal(generationLabel({ ...reading, frameComposition: { subjects: [] } }), 'Генерация кадра')
})

test('Video time estimates use comparable past results and wait for a provider to leave its queue', () => {
  const spec = { kind: 'video', model: 'runpod/minimax-h3', resolution: '768p', inputMode: 'reference', seconds: 5 }
  const running = job('video', null, 'running', { spec, kind: 'video', provider: 'runpod',
    phase: 'processing', providerState: 'IN_PROGRESS', submittedAt: 200_000 })
  const finished = (duration, params = {}, fields = {}) => ({
    ...running, status: 'done', submittedAt: 100_000, finishedAt: 100_000 + duration,
    ...fields, spec: { ...spec, ...params },
  })
  const history = [
    finished(500_000),
    finished(10_000, { resolution: '480p' }),
    finished(20_000, { inputMode: 'frames' }),
    finished(30_000, {}, { provider: 'fal' }),
    finished(50_000, {}, { manualImport: true }),
    finished(60_000, { voiceSync: true }),
    finished(100_000, { seconds: 6 }),
  ]
  assert.equal(estimateVideoDuration(running, history), 300_000)
  assert.equal(estimateVideoDuration(running, [...history, finished(85_000)]), 100_000)
  assert.equal(estimateVideoDuration(running, [finished(60_000, { seconds: 8 }), history[0]]), undefined)
  assert.equal(estimateVideoDuration({ ...running, providerState: 'IN_QUEUE' }, history), undefined)
  assert.equal(estimateVideoDuration({ ...running, phase: 'waiting' }, history), undefined)
  assert.equal(estimateVideoDuration({ ...running, submissionState: 'completed' }, history), undefined)
  assert.equal(providerPercent({ ...running, providerPercent: 0 }), 0)
  assert.equal(providerPercent({ ...running, providerPercent: 130 }), undefined)
  assert.equal(providerPercent({ ...running, phase: 'downloading', providerPercent: 94 }), undefined)
})

test('Generation indicators follow the specific project, scene and endpoint', () => {
  const first = job('image', 'first', 'running')
  const last = job('image', 'last', 'queued')
  const video = job('video', null, 'queued', { phase: 'waiting_frames' })
  const jobs = projectGenerationJobs(
    [
      job('image', 'first', 'running', { projectId: 'other' }),
      job('image', 'first', 'done'),
      first,
      last,
      video,
      job('image', 'last', 'running', { sceneId: 'plan-18' }),
    ],
    'film',
  )
  assert.deepEqual(jobs.get('plan-17'), { first, last, video })
  assert.deepEqual(Object.keys(jobs.get('plan-18')), ['last'])
  assert.equal(generationLabel(video), 'Ждёт ключевых кадров')
  assert.equal(generationLabel(last), 'В очереди')
  assert.equal(generationLabel({ ...last, phase: 'waiting_first' }), 'Ждёт начального кадра')
})

test('Scene audio shows running work before queued work and clears completed jobs', () => {
  const voice = job('audio', null, 'queued', { kind: 'voiceover', phase: 'waiting_cast' })
  const ambience = job('audio', null, 'running', { kind: 'audio' })
  const selected = (...jobs) => sceneAudio(1, ...jobs)
  assert.equal(selected(ambience, voice), ambience)
  assert.equal(generationLabel(ambience), 'Генерация атмосферы')
  assert.equal(selected({ ...ambience, status: 'done' }, voice), voice)
  assert.equal(generationLabel(voice), 'Озвучка в очереди')
  const runningVoice = { ...voice, status: 'running', phase: 'processing' }
  assert.equal(selected(ambience, runningVoice), runningVoice)
  assert.equal(generationLabel(runningVoice), 'Генерация озвучки')
  const withProgress = { ...runningVoice, timelineSpeechProgress: { ready: 12, total: 18 } }
  assert.equal(generationLabel(withProgress), 'Речь · 12 из 18')
  assert.equal(generationLabel({ ...withProgress, phase: 'rendering' }), 'Сборка озвучки')
  assert.equal(selected({ ...voice, status: 'done' }, { ...ambience, status: 'cancelled' },
    { ...ambience, projectId: 'other' }, { ...voice, sceneId: 'plan-18' }), undefined)
})

test('A failed audio job remains visible even if it failed between polls, until retried or the scene changes', () => {
  const revision = 4
  const voice = job('audio', null, 'error', {
    kind: 'voiceover', revision, batchId: 'first', provider: 'fal',
    error: 'Провайдер ответил HTTP 403. User is locked. Reason: Exhausted balance.',
  })
  const ambience = job('audio', null, 'running', { kind: 'audio', revision, batchId: 'first' })
  assert.equal(sceneAudio(revision, voice), voice)
  assert.equal(sceneAudio(revision, ambience, voice), voice)
  assert.equal(generationLabel(voice), 'Баланс fal.ai исчерпан')
  assert.equal(sceneAudio(revision + 1, voice), undefined)
  const retry = { ...voice, batchId: 'retry', status: 'queued', error: undefined }
  assert.equal(sceneAudio(revision, retry, voice), retry)
  assert.equal(sceneAudio(revision, { ...ambience, batchId: 'retry' }, voice)?.status, 'running')
  assert.equal(sceneAudio(revision, { ...retry, status: 'done' }, voice), undefined)

  const otherError = { ...ambience, status: 'error', error: 'Провайдер ответил HTTP 403. Invalid API key.' }
  assert.equal(sceneAudio(revision, otherError), otherError)
  assert.equal(generationLabel(otherError), 'Ошибка генерации атмосферы')
  assert.equal(generationLabel({ ...voice, error: otherError.error }), 'Ошибка озвучки')
})

test('The scene audio retry offers only the latest confirmed failures for the current inputs', () => {
  const revision = 4
  const voice = job('audio', null, 'error', { id: 'voice', kind: 'voiceover', revision, submissionState: 'rejected' })
  const ambience = job('audio', null, 'error', { id: 'sound', kind: 'audio', revision })
  const attempts = (...jobs) => projectGenerationJobs(jobs, 'film', (entry) => entry.spec.kind === 'audio').get('plan-17')
  assert.deepEqual(retryableAudioJobs(attempts(ambience, voice), revision), [voice, ambience])
  assert.deepEqual(retryableAudioJobs(attempts(ambience, voice), revision, 'voice'), [voice])
  assert.deepEqual(retryableAudioJobs(attempts(ambience, voice), revision, 'effects'), [ambience])
  assert.deepEqual(retryableAudioJobs(attempts({ ...voice, status: 'done' }, voice, ambience), revision), [ambience])
  assert.deepEqual(retryableAudioJobs(attempts({ ...voice, status: 'queued' }, voice), revision), [])
  assert.deepEqual(retryableAudioJobs(attempts({ ...ambience, blocksGeneration: true }), revision), [])
  assert.deepEqual(retryableAudioJobs(attempts({ ...ambience, providerTaskId: 'accepted-id' }), revision), [])
  assert.deepEqual(retryableAudioJobs(attempts(voice, ambience), revision + 1), [])
})

test('Stopping soundtrack work includes lip sync and separates it from video generation', () => {
  const sync = job('video', null, 'queued')
  sync.spec.voiceSync = true
  const video = job('video', null, 'running')
  assert.equal(jobGroup(sync), 'audio')
  assert.equal(jobGroup(job('audio', null, 'running')), 'audio')
  assert.equal(jobGroup(video), 'video')
  assert.equal(jobGroup(job('image', 'first', 'queued')), 'image')
  assert.equal(isActiveJob(sync), true)
  assert.equal(isActiveJob({ ...video, status: 'done' }), false)
  const stopped = { ...video, status: 'cancelled', recovery: 'resume' }
  assert.equal(isActiveJob(stopped), false)
  assert.equal(generationLabel(stopped), 'Остановлено в студии')
})

test('Only unresolved submissions keep the slot blocked after the worker stops', () => {
  for (const status of ['cancelled', 'error', 'stale', 'done']) {
    assert.equal(projectGenerationJobs([job('image', 'last', status)], 'film').size, 0)
  }
  const unknown = job('image', 'last', 'error', { blocksGeneration: true })
  assert.deepEqual(projectGenerationJobs([unknown], 'film').get('plan-17'), { last: unknown })
  assert.equal(generationLabel(unknown), 'Проверить задание')
})

test('A rejected replacement labels the saved frame and allows retry until the next attempt or a manual change', () => {
  const scene = blankScene('Клоун')
  scene.id = 'plan-17'
  scene.keys.last = { image: 'saved', sketch: '', chosen: true }
  const rejected = job('image', 'last', 'error')
  rejected.spec.start = 'saved'
  const attempts = (jobs) => projectGenerationJobs(jobs, 'film', (j) => j.spec.kind === 'image')
  assert.equal(failedFrameAttempt(attempts([rejected]), scene, 'last'), rejected)
  assert.equal(failedFrameAttempt(attempts([rejected]), scene, 'first'), undefined)
  assert.equal(generationLabel(rejected), 'Ошибка генерации кадра')
  assert.equal(projectGenerationJobs([rejected], 'film').size, 0)
  assert.equal(failedFrameAttempt(attempts([job('image', 'last', 'done'), rejected]), scene, 'last'), undefined)
  scene.keys.last.image = 'replacement'
  assert.equal(failedFrameAttempt(attempts([rejected]), scene, 'last'), undefined)
})

test('The latest video failure stays visible until the scene changes or a new attempt starts', () => {
  const scene = { ...blankScene('Сцена'), id: 'plan-17', revision: 4 }
  const rejected = job('video', null, 'error', {
    revision: scene.revision,
    provider: 'vidu',
    error: 'Vidu завершил задачу с ошибкой. AuditSubmitIllegal',
  })
  const attempts = (...jobs) => projectGenerationJobs(jobs, 'film', (j) => j.spec.kind === 'video')
  const latest = attempts(rejected, job('video', null, 'error'))
  assert.equal(failedVideoAttempt(latest, scene), rejected)
  assert.equal(generationLabel(rejected), 'Vidu отклонил материалы')
  assert.equal(jobErrorMessage(rejected), 'Vidu отклонил входные материалы при проверке (AuditSubmitIllegal).')
  const rejectedText = { ...rejected, providerBlockedInputs: ['text'] }
  assert.equal(generationLabel(rejectedText), 'Vidu отклонил текст запроса')
  assert.equal(jobErrorMessage(rejectedText), 'Vidu отклонил текст запроса при проверке (AuditSubmitIllegal).')
  assert.equal(projectGenerationJobs([rejected], 'film').size, 0)
  assert.equal(failedVideoAttempt(latest, { ...scene, revision: 5 }), undefined)
  for (const status of ['queued', 'running', 'done']) {
    assert.equal(failedVideoAttempt(attempts({ ...rejected, status }, rejected), scene), undefined)
  }
  assert.equal(failedVideoAttempt(attempts({ ...rejected, blocksGeneration: true }), scene), undefined)
})

test('A video error triggers a notice once, including a job that fails before the next poll', () => {
  const historical = job('video', null, 'error', { id: 'old' })
  const running = job('video', null, 'running', { id: 'running' })
  const failed = { ...running, status: 'error' }
  const immediate = job('video', null, 'error', { id: 'immediate' })
  const image = job('image', 'first', 'error', { id: 'image' })
  const cancelled = job('video', null, 'cancelled', { id: 'cancelled' })
  const next = [immediate, failed, historical, image, cancelled]
  assert.deepEqual(newVideoFailures([historical, running], next), [immediate, failed])
  assert.deepEqual(newVideoFailures(next, next.map((entry) => ({ ...entry }))), [])
})
