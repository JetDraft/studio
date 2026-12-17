import { locale, localized, modelLabel, systemMessage, tr } from '../i18n.ts'
import { localClock } from '../director'
import { api, notifyWorkspace, uploadMedia } from '../api'
import { useEffect, useRef, useState } from 'react'
import {
  Download,
  Eye,
  Film,
  ListVideo,
  Mic,
  Music2,
  Play,
  RotateCcw,
  RotateCw,
  Sparkles,
  Square,
  Upload,
  Video,
  Volume2,
  VolumeX,
  Wind,
} from 'lucide-react'
import {
  audioLaneMuted,
  secondsText,
  emptyKey,
  frameLabel,
  hasOnCameraSpeech,
  keyFor,
  nativeSoundTake,
  originSound,
  workHasAudio,
  workModeLabels,
  previewTake,
  replaceKey,
  resetSceneSound,
  selectedKeyImage,
  trackNames,
  updateScene,
  voiceSoundTake,
  type AudioLane,
  type Job,
  type Project,
  type Resolution,
  type Track,
  type VideoInput,
} from '../model'
import { useStudio } from '../session'
import { MotionSourceSelect, motionViews } from './MotionGuide'
import { downloadMedia, storeBlob, useMedia } from '../storage'
import { Button, Dialog, Empty, Field, FilePick, Glyph, IconButton, Picture } from '../components/UI'
import { GenerationMark, GenerationStatus, JobIdentification, JobProgress } from '../components/GenerationStatus'
import { StopJobsDialog } from '../components/StopJobs'
import { useGenerationPlan, VideoPlanDetails } from '../components/VideoPreflight'
import { ProviderModelFields } from '../components/ProviderModelFields'
import { VideoAudioOption } from '../components/VideoAudioOption'
import { failedVideoAttempt, generationLabel, hasQueueVideo, isActiveJob, isExportJob, jobErrorMessage, jobTitle, projectGenerationJobs } from '../generationActivity'
import { navigate } from '../navigation'
import { downloadExport, trackExportDownloads } from '../projectExports'
import { DialoguePreview } from './SceneScript'
import { sceneAudioUrl } from './Playback'
import { FilmMusicMixer, SceneAudioMixer } from './AudioMix'
import { speechStatus } from '../dialogue'
import { assignedReferences } from '../projectFrames'
import {
  acceptsTimedReferences,
  chooseVideoModel,
  modelsForInput,
  frameContract,
  suggestedSeconds,
  videoInputLabels,
  type VideoChoices,
} from '../videoGeneration'

export function Generation() {
  const {
    p,
    s,
    w,
    videoSettings,
    editVideoSettings,
    changeScene,
    generateVideo,
    isSubmitting,
    open,
    generationJobs,
    videoAttempts,
    catalog,
  } = useStudio()
  const [submitError, setSubmitError] = useState('')
  const [uploadingReference, setUploadingReference] = useState(false)
  const setup = s && videoSettings(s)
  const previewBody = JSON.stringify(setup && s ? {
    projectId: p.id, sceneIds: [s.id], revision: s.revision, operation: 'single', kind: 'video',
    model: setup.model?.id, inputMode: setup.mode, resolution: setup.spec.resolution,
    seconds: setup.automaticSeconds ? undefined : setup.spec.seconds, audio: setup.spec.audio,
    motionReference: setup.spec.motionReference, saveProjectResolution: true, useAudioReference: setup.spec.useAudioReference,
    continuityMotion: setup.spec.continuityMotion,
  } : {})
  const videoBlocker = s && generationJobs.get(s.id)?.video
  const revision = JSON.stringify([p.workMode, p.reshoot, p.intent, s?.direction, p.style, p.customStyles, p.audioMuted, s?.audioLanes, s?.mix, s?.voiceover, s?.takeId, s?.source, s?.videoReference, s?.motionSource, s?.motionGuide?.clay.url, p.visuals,
    videoBlocker?.id, videoBlocker?.status, s?.keys.first, s?.bindings,
    w.jobs.filter((j) => j.projectId === p.id && j.sceneId === s?.id && j.kind === 'image')
      .map((j) => [j.id, j.status, j.blocksGeneration]),
    w.jobs.filter((j) => j.projectId === p.id && j.sceneId === s?.id && j.kind === 'voiceover')
      .map((j) => [j.id, j.status, j.blocksGeneration])])
  const preview = useGenerationPlan(previewBody, !!setup?.model?.configured, revision)
  if (!s || !setup) return <Empty title={tr('Сначала добавьте сцену')} />
  const failure = failedVideoAttempt(videoAttempts, s)
  const { mode, models, model, slots, spec, frames, limit, problem, alternative, endOnly, motionAvailable, usesVoiceDuration, adjustableDuration, reference } = setup
  const row = preview?.plan?.rows[0]
  const audioModels = modelsForInput(catalog.value?.catalog.video || [], 'voice')
  const take = previewTake(s)
  const hasAudio = workHasAudio(p.workMode)
  const hasPrompt = p.workMode !== 'photo-audio'
  const h3Dialogue = /^(?:runpod\/minimax-h3(?:$|\/)|minimax[:/]h3)/.test(model?.templateId || model?.id || '')
  const usingAudio = !!spec.useAudioReference && (mode === 'voice' || mode === 'reference' && hasAudio)
  const voice = s.mix.voice
  const usesVoiceTrack = !!(voice.url && !voice.muted && voice.gain)
  const hasVideoReference = !!p.workMode?.includes('video')
  const h3Edit = hasVideoReference && model?.referenceFields?.[1] === 'ref_videos'
  const previous = p.scenes[p.scenes.findIndex((scene) => scene.id === s.id) - 1]
  const continuation = mode === 'frames' && previous && spec.start && spec.start === selectedKeyImage(previous, 'last')
  const motionModel = models.find((m) => m.configured && m.motionReference)
  const busy = isSubmitting(s.id, 'video')
  const error = submitError || catalog.error || systemMessage(preview?.error || (row?.job ? '' : row?.reason)) || (catalog.value && problem)
  const edit = (patch: VideoChoices) => {
    setSubmitError('')
    editVideoSettings(s, patch)
  }
  function selectInput(inputMode: VideoInput) {
    const choices = modelsForInput(catalog.value?.catalog.video || [], inputMode)
    const next = chooseVideoModel(choices, undefined, catalog.value?.defaults.videoModel || w.prefs.model, model?.provider)
    if (next) edit({ inputMode, model: next.id, provider: next.provider, seconds: undefined })
  }
  return (
    <>
      <div className="generation-toolbar">
        <span className="info-line">
          <Glyph icon={Video} />
          {p.reshoot ? tr('Пересъёмка по кадрам') : p.workMode ? workModeLabels[p.workMode] : tr('Генерация через API')}
        </span>
        <Button
          primary
          icon={Sparkles}
          disabled={busy || uploadingReference || !catalog.value || !!problem || !preview?.plan?.count}
          onClick={async () => setSubmitError((await generateVideo(s, true, preview?.plan?.token)) || '')}
        >
          {busy ? tr('Добавляем…') : tr('Сгенерировать видео')}
        </Button>
      </div>
      {row && <VideoPlanDetails row={row} />}
      {setup.sourceMotionAvailable && <label className="checkline">
        <input type="checkbox" checked={spec.continuityMotion} disabled={busy}
          onChange={(event) => edit({ continuityMotion: event.target.checked })} />
        {tr('Повторять движение исходного видео')}
      </label>}
      {row?.speechDelivery === 'recording' && !row.reason &&
        p.visuals.filter((v) => v.kind === 'Персонаж' && s.bindings[v.id]).length > 1 &&
        <p className="note">{tr('На весь кадр передаётся одна дорожка речи. Для реплики в крупном плане выбирайте начальный кадр с лицом говорящего.')}</p>}
      {!p.workMode && row?.speechDelivery && row.speechDelivery !== 'recording' && !row.reason && <div className="row-tools">
        {audioModels.some((m) => m.configured) &&
          <Button icon={Mic} onClick={() => selectInput('voice')}>{tr('Передать озвучку в видеомодель')}</Button>}
        {take && (row.speechDelivery === 'duration' || hasOnCameraSpeech(s)) && take.syncedVoice !== s.mix.voice.url &&
          <Button icon={Film} onClick={() => open({ kind: 'ready', jobId: take.id })}>{tr('Синхронизация готового дубля')}</Button>}
      </div>}
      {row?.job ? <GenerationStatus job={row.job} /> : failure && (
        <section className="generation-status unresolved" aria-label={tr('Последняя попытка генерации')}>
          <div className="generation-summary" role="status">
            <GenerationMark job={failure} />
            <strong>{jobErrorMessage(failure) || generationLabel(failure)}</strong>
          </div>
          <Button icon={ListVideo} onClick={() => open({ kind: 'queue', jobId: failure.id })}>
            {tr('Открыть задание')}
          </Button>
        </section>
      )}
      {error && (
        <p className="error" role="status">
          {error}
        </p>
      )}
      {row?.needsVisualKeyframe && <Button onClick={() => open({ kind: 'frame', slot: 'first' })}>
        {row.characterOpening === 'missing' ? tr('Подготовить начальный кадр') : tr('Подготовить кадр с референсами')}
      </Button>}
      {setup.showsAudioReference && <label className="checkline">
        <input type="checkbox" checked={!!spec.useAudioReference} disabled={setup.audioReferenceMuted || busy}
          onChange={(e) => edit({ useAudioReference: e.target.checked })} />
        {mode === 'audio' ? tr('Передать исходный звук') : tr('Передать дорожку «Речь»')}
        {setup.audioReferenceMuted && <span className="note">{tr('Дорожка выключена в монтаже.')}</span>}
      </label>}
      {(usingAudio || row?.audioRequired && hasAudio) && <div className="row-tools">
        <Button icon={Mic} onClick={() => open({ kind: 'audio', audioLane: 'voice' })}>{tr('Речь')}</Button>
        {usingAudio && <span className="note">{usesVoiceTrack ? tr('Речь из монтажа') :
          !p.workMode && originSound(s) && !p.audioMuted?.source && !s.mix.origin.muted && s.mix.origin.gain
            ? tr('Исходная дорожка сцены') : row?.audioRequired ? tr('Добавьте запись на дорожку «Речь»') : tr('Видео без аудиореференса')}</span>}
      </div>}
      {hasVideoReference && <section className="panel-section" aria-label={tr('Видео-референс')}>
        {s.motionGuide && <MotionSourceSelect scene={s}/>}
        {h3Edit && (!s.motionSource || s.motionSource==='original') && <p className="note">{tr('H3 получает изображение и движение исходного клипа. Для полной смены облика выберите «Пересъёмка по кадрам» на таймлайне.')}</p>}
        <div className="row-tools">
          <h3>{tr('Видео-референс')}</h3>
          <FilePick accept=".mp4,.mov,.mkv,.webm" disabled={uploadingReference} onPick={async (file) => {
            setUploadingReference(true)
            setSubmitError('')
            try {
              const media = await uploadMedia(file, p.id)
              if (!media.hasVideo || !media.durationMs) throw Error(tr('Выберите файл с видеодорожкой.'))
              await changeScene(s.id, {
                videoReference: { url: media.url, poster: '', start: 0, duration: media.durationMs / 1000 },
                ...(s.motionGuide && { motionSource: 'original' as const }),
              }, 'Добавлен видео-референс')
            } catch (error) {
              setSubmitError((error as Error).message)
            } finally {
              setUploadingReference(false)
            }
          }}><Glyph icon={Upload} size={14} />{uploadingReference ? tr('Загружаем…') : reference ? tr('Заменить файлом') : tr('Загрузить видео')}</FilePick>
          {s.videoReference && <Button disabled={uploadingReference} onClick={async () => {
            try { await changeScene(s.id, { videoReference: undefined }, 'Убран видео-референс') }
            catch (error) { setSubmitError((error as Error).message) }
          }}>{tr('Убрать файл')}</Button>}
        </div>
        <p className="note">{reference ? (s.motionSource && s.motionSource!=='original' ? tr('Схема движения · ')+motionViews[s.motionSource] : s.videoReference ? tr('Загруженный файл') : s.source ? tr('Исходный отрывок сцены') : tr('Дубль в монтаже')) +
          ' · ' + secondsText(reference.duration) : tr('Загрузите файл или поставьте готовый дубль в монтаж.')}</p>
        {h3Edit && <div className="row-tools">
          <p className="note">{tr('Отрывок задаёт движение и длительность. Портрет назначьте референсом персонажа.')}</p>
          <Button onClick={() => open({ kind: 'visuals', scope: 'scene' })}>{tr('Референсы сцены')}</Button>
        </div>}
      </section>}
      {!p.workMode && (s.source || audioModels.length > 0) && (
        <Field label={tr('Вход модели')}>
          <select
            value={mode}
            onChange={(e) => selectInput(e.target.value as VideoInput)}
          >
            {Object.entries(videoInputLabels).filter(([id]) => id === 'frames' || id === 'voice' || s.source).map(([id, name]) => (
              <option key={id} value={id}>
                {name}
              </option>
            ))}
          </select>
        </Field>
      )}
      <ProviderModelFields
        models={models}
        model={model}
        preferred={catalog.value?.defaults.videoModel || w.prefs.model}
        onChange={(next) =>
          edit({
            model: next.id,
            provider: next.provider,
            seconds: suggestedSeconds(next, s.seconds),
          })
        }
      />
      {catalog.value && !model && (
        <Button onClick={() => open({ kind: 'settings' })}>{tr('Настроить подключение')}</Button>
      )}
      {alternative && <Button onClick={() => edit({ model: alternative.id, provider: alternative.provider, seconds: suggestedSeconds(alternative, s.seconds) })}>
        {tr('Использовать ')}{modelLabel(alternative.label)}
      </Button>}
      <div className="fields-2">
        <Field label={tr('Разрешение')}>
          <select
            value={spec.resolution}
            onChange={(e) => edit({ resolution: e.target.value as Resolution })}
          >
            {(model?.resolutions || [spec.resolution]).map((r) => (
              <option key={r}>{r}</option>
            ))}
          </select>
        </Field>
        <Field label={tr('Длительность, с')}>
          {adjustableDuration && !usesVoiceDuration && model?.durations ? (
            <select value={setup.automaticSeconds ? row?.seconds ?? spec.seconds : spec.seconds} onChange={(e) => edit({ seconds: +e.target.value })}>
              {model.durations.map((value) => (
                <option key={value}>{value}</option>
              ))}
            </select>
          ) : (
            <input
              type="number"
              min={model?.minSeconds || 1}
              max={model?.maxSeconds || 600}
              step={model?.integerSeconds ? 1 : 'any'}
              value={setup.automaticSeconds ? (row?.reason ? '' : row?.seconds ?? '') : spec.seconds || ''}
              disabled={!adjustableDuration || usesVoiceDuration}
              onChange={(e) => edit({ seconds: +e.target.value })}
            />
          )}
        </Field>
      </div>
      {setup.showsModelAudio && (
        <VideoAudioOption checked={!!spec.audio} onChange={(audio) => edit({ audio })}
          outputOnly={model?.modelAudio?.outputOnly || model?.referenceFields?.[2] === 'sounds' && usingAudio && usesVoiceTrack} />
      )}
      {model?.sizing === 'ltx-aspect' && (
        <p className="note">{tr('LTX подбирает размер по пропорциям первого кадра с шагом 64 пикселя.')}</p>
      )}
      {(s.source || s.frames.length > 0 || s.sketch) && limit > 0 && <div className="row-tools">
        <strong>{tr('Кадры для видео · ')}{frames.length}{tr(' из ')}{limit}</strong>
        <Button onClick={() => open({ kind: 'sources' })}>{tr('Выбрать кадры')}</Button>
      </div>}
      {spec.frameImages && frames.length > 0 && <div className="picked-strip" aria-label={tr('Кадры для отправки')}>
        {frames.map((image, i) => <button type="button" key={i} onClick={() => open({ kind: 'sources' })} aria-label={tr('Изменить кадр ') + (i + 1)}>
          <Picture asset={image} /><span>{i + 1}</span></button>)}
      </div>}
      {!spec.frameImages && slots.length > 0 && (
        <div className="gen-keys">
          {slots.map((k) => {
            const job = generationJobs.get(s.id)?.[k]
            return (
              <button
                key={k}
                title={job && generationLabel(job)}
                onClick={() => open({ kind: 'frame', slot: k, jobId: job?.id })}
              >
                <Picture
                  asset={mode === 'frames' ? selectedKeyImage(s, k) : k === 'last' ? spec.end : spec.start}
                />
                {job && <GenerationMark job={job} />}
                <span>
                  {model?.referenceOnly
                    ? tr('Образец стиля')
                    : model?.referenceFrames
                      ? k === 'last'
                        ? tr('Референс конца · @') + (spec.start ? 2 : 1)
                        : tr('Референс начала · @1')
                      : k === 'last'
                        ? tr('Конечный кадр')
                        : tr('Начальный кадр')}
                </span>
              </button>
            )
          })}
        </div>
      )}
      {(mode === 'frames' || model?.fixedReferenceAudio || acceptsTimedReferences(model)) && model && <p className="note">{endOnly && model.endOnlyMode === 'reference'
        ? tr('Модель использует финальный кадр как референс. Монтаж плавно доводит последние кадры до выбранного изображения.')
        : frameContract(model, endOnly ? 0 : frames.length, !!p.workMode)}</p>}
      {mode === 'audio' && (
        <p className="note">
          {tr('Модель получит кадры и звук выбранного отрывка. Длительность берётся из исходника.')}
        </p>
      )}
      {mode === 'voice' && !row?.voiceSeconds && <p className="note">{tr('Длительность дубля определяется записью на дорожке «Речь».')}</p>}
      {mode === 'video' && !slots.length && (
        <p className="note">{tr('Модель получит исходный отрывок и сценарий правок.')}</p>
      )}
      {assignedReferences(s).some((r) => r.target !== 'scene') && (
        <p className="note">{acceptsTimedReferences(model)
          ? tr('MiniMax H3 получит референсы отдельных кадров с указанием их времени в сцене.')
          : tr('Референс отдельного кадра применяется при генерации этого ключевого кадра.')}</p>
      )}
      {model?.id === 'vidu-s2-editing' || model?.id === 'local/animatic' ? (
        <p className="note">
          {model.id === 'vidu-s2-editing'
            ? tr('Vidu S2 переносит стиль выбранного изображения на исходный отрывок. Движение берётся из исходного видео.')
            : tr('Локальный аниматик показывает монтаж по кадрам. Для генерации артикуляции выберите видеомодель.')}
        </p>
      ) : usingAudio && usesVoiceTrack && row?.voiceSeconds && s.voiceover?.track === voice.url ? (
        <section className="panel-section">
          <div className="row-tools">
            <h3>{tr('Готовая озвучка')}</h3>
            <Button icon={Mic} onClick={() => open({ kind: 'audio' })}>{tr('Прослушать')}</Button>
          </div>
          {s.voiceover.lines.map((line, index) => <p key={index} className="note">
            {secondsText(line.start)}–{secondsText(line.end)} · {line.text}
          </p>)}
        </section>
      ) : usingAudio && usesVoiceTrack && h3Dialogue ? (
        <p className="note">{tr('Модель следует словам и паузам в записи на дорожке «Речь».')}</p>
      ) : (
        hasPrompt && (hasAudio || h3Dialogue) &&
          <DialoguePreview scene={s} seconds={row?.seconds ?? spec.seconds} />
      )}
      {spec.audio && model?.id.startsWith('viduq3-') && (
        <p className="note">{tr('Vidu Q3 заявляет английский, японский и китайский для встроенной речи.')}</p>
      )}
      {hasPrompt && <section className="panel-section">
        <div className="row-tools">
          <h3>{tr('Описание сцены')}</h3>
          <Button onClick={() => open({ kind: 'script' })}>{tr('Изменить описание')}</Button>
        </div>
        {continuation && <p className="note">{tr('Продолжение сцены «')}{previous.name}{tr('». Модель получит предыдущую позу и описание действия. В сценарии можно уточнить, как каждый персонаж движется дальше.')}</p>}
        {motionAvailable && motionModel && (model?.motionReference ?
          <label className="checkline"><input type="checkbox" checked={!!spec.motionReference}
            onChange={(e) => edit({ motionReference: e.target.checked })} />{tr('Взять движение из видео «')}{previous.name}»</label> :
          <Button onClick={() => edit({ model: motionModel.id, provider: motionModel.provider, motionReference: true,
            seconds: suggestedSeconds(motionModel, s.seconds) })}>{tr('Взять движение из видео · ')}{modelLabel(motionModel.label)}</Button>)}
        {spec.motionReference && <p className="note">{tr('В модель пойдут последние 3 секунды выбранного дубля без звука. Стоимость с видеореференсом рассчитает провайдер.')}</p>}
        {s.script.trim() && <p className="prompt">{s.script}</p>}
      </section>}
    </>
  )
}
const statusText: Record<Job['status'], string> = localized({
  queued: 'В очереди',
  running: 'В работе',
  done: 'Готово',
  stale: 'Входы изменились',
  error: 'Ошибка',
  cancelled: 'Остановлено',
})
const providerStopText = localized({
  pending: 'Студия отправляет запрос на отмену провайдеру.',
  confirmed: 'Провайдер подтвердил отмену.',
  requested: 'Запрос на отмену передан провайдеру.',
  unconfirmed: 'Остановлено в студии. Провайдер пока не подтвердил отмену.',
})
const kinds: Record<string, string> = localized({
  analyze: 'Разбор видео',
  transcribe: 'Распознавание речи',
  continuity: 'Маршрут и персонажи',
  export: 'Экспорт',
  video: 'Видео',
  image: 'Кадр',
  audio: 'Аудио',
})
function QueueVideo({ job, at, close, download }: {
  job: Job; at: number; close: () => void; download: () => void
}) {
  const src = useMedia(job.output)
  const [failed, setFailed] = useState(false)
  const [portrait, setPortrait] = useState(false)
  return (
    <Dialog title={jobTitle(job)} close={close} wide className={'queue-video' + (portrait ? ' portrait' : '')}
      footer={<Button icon={Download} onClick={download}>{tr('Скачать видео')}</Button>}>
      {failed ? (
        <p className="error" role="alert">{tr('Не удалось воспроизвести видео. Попробуйте скачать файл.')}</p>
      ) : src ? (
        <video controls autoPlay playsInline src={src} aria-label={jobTitle(job)}
          onLoadedMetadata={({ currentTarget }) => {
            setPortrait(currentTarget.videoHeight > currentTarget.videoWidth)
            if (at > 0) currentTarget.currentTime = Math.min(at, currentTarget.duration)
          }}
          onError={() => setFailed(true)} />
      ) : <p className="note" role="status">{tr('Загружаем видео…')}</p>}
    </Dialog>
  )
}

function QueueItem({ job, focused, project }: { job: Job; focused: boolean; project?: Project }) {
  const { w, p, changeProject, toast, manualOnly, videoImport, generationJobs, jump, open, stopJobs, stoppingJobs } = useStudio()
  const [videoAt, setVideoAt] = useState<number | null>(null)
  const [view, setView] = useState(false),
    url = useMedia(view ? job.output : ''),
    [remote, setRemote] = useState('')
  const [reconcile, setReconcile] = useState(false)
  const slot = job.spec.slot
  const detailsSpec = job.kind === 'voiceover' && !job.spec.script ? { ...job.spec, script: undefined } : job.spec
  const output = job.output
  const exported = isExportJob(job)
  const playable = hasQueueVideo(job)
  const poster = <Picture asset={job.poster || job.spec.start} />
  function downloadResult() {
    if (!output || (exported && downloadExport(output))) return
    void downloadMedia(output, job.name).catch(() => toast(tr('Не удалось скачать результат')))
  }
  const receivedOpenAIImage = job.kind === 'image' && job.provider === 'openai' && job.submissionState === 'completed'
    && !(job.frameCompositionModel && !job.frameComposition)
  const newAttemptRequired = job.resultRejected || receivedOpenAIImage || job.submissionState === 'rejected' ||
    (job.providerTerminalError && !job.canRecheckSync)
  const providerStopping = job.providerCancel === 'pending'
  const stopNote = job.status === 'cancelled' && job.phase !== 'abandoned' &&
    (job.providerCancel ? providerStopText[job.providerCancel] : job.recovery && providerStopText.unconfirmed)
  const newVideo = newAttemptRequired && job.status === 'error' && job.spec.kind === 'video' && !job.spec.voiceSync &&
    !manualOnly && project?.scenes.some((scene) => scene.id === job.sceneId)
  const videoBlocked = newVideo && (job.projectId === p.id ? generationJobs : projectGenerationJobs(w.jobs, job.projectId))
    .get(job.sceneId)?.video
  const scene =
    job.status === 'stale' && job.spec.kind === 'image' && output && slot
      ? project?.scenes.find((s) => s.id === job.sceneId && keyFor(s, slot))
      : undefined
  const restored = !!scene && !!slot && selectedKeyImage(scene, slot) === output
  async function selectImage() {
    if (!scene || !slot || !output) return
    try {
      await changeProject(
        (project) => {
          const current = project.scenes.find((s) => s.id === scene.id)
          if (!current || current.revision !== scene.revision)
            throw Error(tr('Сцена изменилась. Проверьте выбранный кадр.'))
          return updateScene(project, current.id, replaceKey(current, slot, {
            ...emptyKey(), ...keyFor(current, slot), sourceIndex: undefined, image: output, chosen: true,
            originalImage: job.spec.originalImage || (job.spec.start === keyFor(current, slot)?.image
              ? keyFor(current, slot)?.originalImage : '') || job.spec.start || output,
            sketch: '', appearance: undefined, review: undefined,
          }))
        },
        'Выбран кадр из очереди',
        job.name,
        job.projectId,
      )
      toast(tr('Кадр выбран для сцены'))
    } catch (e) {
      toast((e as Error).message)
    }
  }
  async function resume() {
    try {
      await api(
        'jobs/' + job.id + '/resume',
        remote ? { providerTaskId: remote } : {},
      )
      if (exported) trackExportDownloads([job.id], job.updatedAt ?? job.finishedAt ?? job.time)
      notifyWorkspace()
    } catch (e) {
      toast((e as Error).message)
    }
  }
  return (
    <article
      className={'studio-card queue-item' + (focused ? ' focused-job' : '')}
      id={'job-' + job.id}
      tabIndex={-1}
    >
      <div className="queue-line">
        {playable ? (
          <button type="button" className="queue-play" aria-label={tr('Воспроизвести · ') + jobTitle(job)}
            title={tr('Смотреть видео')} aria-haspopup="dialog" onClick={() => setVideoAt(0)}>
            {poster}
            <Glyph icon={Play} size={15} />
          </button>
        ) : poster}
        <div>
          <strong>{jobTitle(job)}</strong>
          <small>
            {project?.name && project.name + ' · '}
            {job.kind === 'voiceover' ? tr('Озвучка ролика') : job.voiceSampleTarget ? tr('Образец голоса') : job.spec.voiceSync ? tr('Синхронизация губ') : job.spec.lookName ? tr('Образ') : kinds[job.spec.kind]}
            {job.spec.slot ? ' · ' + frameLabel(job.spec.slot) : ''} · {modelLabel(job.spec.model)}
          </small>
        </div>
        <span className={'state ' + (restored ? 'done' : job.status)}>
          {job.phase === 'balance-hold' && job.status === 'queued' ? tr('На паузе') : restored ? tr('В сцене') : job.status !== 'cancelled' && job.recovery ? generationLabel(job) :
            job.spec.voiceSync && job.status === 'done' && !job.output ? tr('Пропущено') : statusText[job.status]}
        </span>
      </div>
      {(job.status === 'running' || job.status === 'queued') && <JobProgress job={job} />}
      {stopNote && <p className="note">{stopNote}</p>}
      {job.finishedAt && ['done', 'stale'].includes(job.status) && <p className="note">
        {tr('Завершено в ')}{new Date(job.finishedAt).toLocaleTimeString(locale)} · {secondsText((job.finishedAt - (job.startedAt || job.time)) / 1000)}
      </p>}
      {job.error && <p className="error">{jobErrorMessage(job)}</p>}
      {job.review && <details className="dir-job-review">
        <summary>{tr('Проверка ')}{exported ? tr('готового MP4') : tr('исходного дубля')}{tr(' · меток ')}{job.review.points.length}{job.review.totalPoints && tr(' из ') + job.review.totalPoints}
          {job.review.lufs != null && ' · ' + job.review.lufs + ' LUFS'}{job.review.partial && tr(' · первые 180 с')}</summary>
        {job.review.points.map((point,index) => <button key={index} className="dir-text" disabled={!playable}
          onClick={() => setVideoAt(Math.max(0, point.at - .5))}>{localClock(point.at)} · {systemMessage(point.label)}</button>)}
        {!exported && project?.scenes.some((item) => item.id === job.sceneId && item.takes.some((t) => t.id === job.id)) &&
          <Button onClick={() => navigate({projectId:job.projectId,sceneId:job.sceneId,detail:{kind:'review',jobId:job.id}})}>{tr('Сравнить в монтаже')}</Button>}
      </details>}
      {job.recovery && <JobIdentification job={job} />}
      {job.status === 'done' && (job.kind === 'voiceover' || (job.spec.voiceSync && !job.output)) &&
        job.progress && <p className="note">{systemMessage(job.progress)}</p>}
      {job.stepRequestId && job.status === 'error' && job.submissionAttempted && <p className="note">{tr('ID отправки · ')}{job.stepRequestId}</p>}
      {job.recovery !== 'review' && job.status === 'error' &&
        job.submissionAttempted &&
        !job.providerTaskId &&
        !newAttemptRequired && (
          <Field label={tr('ID существующей задачи у провайдера')}>
            <input value={remote} onChange={(e) => setRemote(e.target.value)} autoComplete="off" />
          </Field>
        )}
      {job.status === 'stale' && !restored && (
        <p className="note">{job.timelineScenes && job.progress
          ? systemMessage(job.progress)
          : tr('После отправки сцена изменилась. Эта версия доступна отдельно.')}</p>
      )}
      {job.recovery && !manualOnly && !providerStopping && (
        <div className="job-reconcile">
          {reconcile ? <>
            <p className="note">{tr('Закройте отправку после сверки. Следующий запуск будет отдельным платным запросом.')}</p>
            <Button onClick={async () => {
              try {
                await api('jobs/' + job.id + '/release', { confirm: true })
                setReconcile(false)
                notifyWorkspace()
              } catch (error) { toast((error as Error).message) }
            }}>{tr('Закрыть отправку')}</Button>
            <Button onClick={() => setReconcile(false)}>{tr('Назад')}</Button>
          </> : <Button onClick={() => setReconcile(true)}>{tr('Сверил отправку')}</Button>}
        </div>
      )}
      <div className="job-bottom">
        <details>
          <summary>{tr('Подробности задания')}</summary>
          <p className="note">
            {new Date(job.time).toLocaleString(locale)}{tr(' · Ревизия ')}{job.revision}
          </p>
          {job.providerTaskId && <p>{tr('ID модели · ')}{job.providerTaskId}</p>}
          {job.providerGpu && <p>{tr('Видеокарта · ')}{job.providerGpu}</p>}
          {job.analysis && (
            <p>
              {tr('Планов · ')}{job.analysis.planCount}
              {job.analysis.frameCount != null && tr(' · кадров · ') + job.analysis.frameCount}
            </p>
          )}
          {job.analysis?.speech && (
            <p>
              {systemMessage(job.analysis.speech.message) || speechStatus[job.analysis.speech.status]}{tr(' Отрезков голоса · ')}{job.analysis.speech.cues}
            </p>
          )}
          {job.credits != null && <p>{tr('Расход Vidu · ')}{job.credits}{tr(' кредитов')}</p>}
          {job.rawMedia && (
            <Button
              icon={Download}
              onClick={() => void downloadMedia(job.rawMedia!, job.name + tr(' · оригинал провайдера'))}
            >
              {tr('Оригинал провайдера · ')}{secondsText((job.providerDurationMs || 0) / 1000)}
            </Button>
          )}
          {job.speechText ? <>
            <strong>{tr('Текст озвучки')}</strong>
            <p className="job-speech-text">{job.speechText}</p>
          </> : null}
          <pre>{JSON.stringify(detailsSpec, null, 2)}</pre>
        </details>
        <div className="chips">
          {newVideo && (
            <Button icon={Sparkles} disabled={!!videoBlocked} onClick={() => {
              if (job.projectId === p.id) {
                jump(job.sceneId)
                open({ kind: 'generate' })
              } else {
                navigate({ projectId: job.projectId, sceneId: job.sceneId, detail: { kind: 'generate' } })
              }
            }}>
              {tr('Новая генерация')}
            </Button>
          )}
          {scene && slot && (
            <Button disabled={restored} onClick={() => void selectImage()}>
              {restored ? tr('Кадр выбран') : tr('Поставить в сцену')}
            </Button>
          )}
          {job.phase === 'balance-hold' && job.status === 'queued' && !manualOnly && (
            <Button icon={RotateCw} onClick={async () => {
              try {
                const result = await api<{ count: number }>('jobs/' + job.id + '/continue-batch', {})
                notifyWorkspace()
                toast(tr('Продолжена отправка заданий · ') + result.count)
              } catch (error) { toast((error as Error).message) }
            }}>{tr('Баланс пополнен · продолжить пакет')}</Button>
          )}
          {isActiveJob(job) && (
            <Button icon={Square} disabled={stoppingJobs.has(job.id)} onClick={() => void stopJobs([job])}>
              {stoppingJobs.has(job.id) ? tr('Останавливаем…') : tr('Остановить')}
            </Button>
          )}
          {(!manualOnly || exported || (videoImport && job.manualImport)) &&
            job.phase !== 'archived' && job.phase !== 'abandoned' && job.recovery !== 'review' && !newAttemptRequired &&
            !providerStopping && job.providerCancel !== 'confirmed' && (job.status === 'cancelled' || job.status === 'error') && (
            <Button icon={RotateCw} onClick={() => void resume()}>
              {job.canRecheckSync ? tr('Повторить проверку губ') :
                job.recovery === 'resume' && job.submissionState === 'accepted' ? tr('Возобновить получение') : tr('Возобновить')}
            </Button>
          )}
          {job.output && (
            <>
              {playable ? (
                <Button icon={Play} className="queue-watch" aria-haspopup="dialog" onClick={() => setVideoAt(0)}>
                  {tr('Смотреть видео')}
                </Button>
              ) : !exported && (job.spec.kind === 'audio' || job.spec.kind === 'image') && <IconButton
                icon={Eye}
                label={tr('Посмотреть результат')}
                onClick={() => setView((v) => !v)}
              />}
              <IconButton
                icon={Download}
                label={tr('Скачать результат')}
                onClick={downloadResult}
              />
            </>
          )}
        </div>
      </div>
      {playable && videoAt !== null && (
        <QueueVideo key={output} job={job} at={videoAt} close={() => setVideoAt(null)} download={downloadResult} />
      )}
      {view && url && (
        <div className="inline-preview">
          {job.spec.kind === 'audio' ? (
            <audio controls src={url} />
          ) : (
            <img src={url} alt={tr('Собранный кадр')} />
          )}
        </div>
      )}
    </article>
  )
}
export function Queue() {
  const { w, panel, manualOnly } = useStudio()
  const [tab, setTab] = useState(() => panel?.queueTab ??
    (w.jobs.some((job) => job.id === panel?.jobId && isExportJob(job)) ? 'exports' : 'jobs'))
  const [filter, setFilter] = useState('Все')
  const [projectFilter, setProjectFilter] = useState('')
  const [stopOpen, setStopOpen] = useState(false)
  const projects = new Map(w.projects.map((project) => [project.id, project]))
  const selectedProject = projects.get(projectFilter)
  const jobs = w.jobs.filter((job) => (!selectedProject || job.projectId === selectedProject.id) && isExportJob(job) === (tab === 'exports'))
  const active = jobs.filter(isActiveJob)
  const shown = jobs.filter((job) => filter === 'Все' || (filter === 'Активные' ? isActiveJob(job) :
    filter === 'Результаты' ? !!job.output : ['cancelled', 'error'].includes(job.status)))
  if (filter === 'Все') shown.sort((a, b) => Number(isActiveJob(b)) - Number(isActiveJob(a)))
  const focusedId = shown.find((job) => job.id === panel?.jobId)?.id
  useEffect(() => {
    if (focusedId) {
      const item = document.getElementById('job-' + focusedId)
      const frame = requestAnimationFrame(() => {
        item?.focus({ preventScroll: true })
        item?.scrollIntoView({ block: 'nearest' })
      })
      return () => cancelAnimationFrame(frame)
    }
  }, [focusedId])
  return (
    <div className="queue-cards">
      <div className="studio-card queue-filters">
        <div className="tabs" role="group" aria-label={tr('Разделы очереди')}>
          {([['jobs', manualOnly ? tr('Задания монтажа') : tr('Генерации')], ['exports', tr('Экспорт данных')]] as const).map(([id, label]) => (
            <button key={id} className={tab === id ? 'chosen' : ''} aria-pressed={tab === id} onClick={() => {
              if (id !== tab) setFilter('Все')
              setTab(id)
            }}>{label}</button>
          ))}
        </div>
        <div className="tabs" role="group" aria-label={tr('Статус задания')}>
        {['Все', 'Активные', 'Результаты', 'Остановленные'].map((x) => (
          <button key={x} className={filter === x ? 'chosen' : ''} aria-pressed={filter === x} onClick={() => setFilter(x)}>
            {tr(x)}
          </button>
        ))}
        </div>
        <div className="queue-filter-actions">
          <Field label={tr('Проект')}>
            <select value={selectedProject?.id || ''} onChange={(event) => setProjectFilter(event.target.value)}>
              <option value="">{tr('Все проекты')}</option>
              {w.projects.map((project) => <option key={project.id} value={project.id}>{project.name}</option>)}
            </select>
          </Field>
          <p className="note">{tr('Заданий · ')}{shown.length}</p>
          <Button icon={Square} className="danger" disabled={!active.length} aria-haspopup="dialog" onClick={() => setStopOpen(true)}>
            {tr('Остановить все задания')}
          </Button>
        </div>
      </div>
      {shown.length ? (
        shown.map((j) => <QueueItem key={j.id} job={j} focused={j.id === panel?.jobId}
          project={projects.get(j.projectId)} />)
      ) : (
        <div className="studio-card">
          <Empty icon={ListVideo} title={tr('В этой очереди пока нет заданий')}>
            <p>{tab === 'exports' ? tr('Здесь появятся фильмы, аниматики и пакеты проектов.') : tr('Запустите обработку сцены, чтобы увидеть её ход.')}</p>
          </Empty>
        </div>
      )}
      {stopOpen && <StopJobsDialog jobs={active} scopeName={selectedProject?.name || tr('Все проекты')} close={() => setStopOpen(false)} />}
    </div>
  )
}
const audioIcons = { origin: Film, voice: Mic, ambience: Wind, music: Music2 }
function AudioRow({ track }: { track: Track }) {
  const { p, s, changeProject, toast } = useStudio(),
    layer = s!.mix[track]
  const [draft, setDraft] = useState<number | null>(null)
  const volume = draft ?? Math.round(layer.gain * 100)
  const dragging = useRef(false),
    pending = useRef<number | null>(null)
  const writes = useRef(Promise.resolve()),
    serial = useRef(0)
  const player = useRef<HTMLAudioElement>(null)
  const material = layer.url || (track === 'origin' ? s!.source?.url : '')
  const voiceTake = track === 'voice' && s ? previewTake(s) : undefined
  const syncedVoice = s ? voiceSoundTake(s, voiceTake) : undefined
  useEffect(() => {
    if (player.current) player.current.volume = layer.muted ? 0 : volume / 100
  }, [volume, layer.muted, material])
  async function patch(fields: Partial<typeof layer>) {
    const id = s!.id
    const reset = s!.audioReset
    await changeProject((pr) => ({
      ...pr,
      scenes: pr.scenes.map((sc) =>
        sc.id === id && sc.audioReset === reset
          ? { ...sc, mix: { ...sc.mix, [track]: { ...sc.mix[track], ...fields } } }
          : sc,
      ),
    }))
  }
  function saveVolume() {
    const value = pending.current
    if (value === null) return
    pending.current = null
    const ticket = ++serial.current
    writes.current = writes.current.then(async () => {
      if (ticket !== serial.current) return
      try {
        await patch({ gain: value / 100 })
      } catch (e) {
        toast((e as Error).message)
      } finally {
        if (ticket === serial.current && pending.current === null) setDraft(null)
      }
    })
  }
  function finishDrag() {
    dragging.current = false
    saveVolume()
  }
  return (
    <section className="mixer-channel" aria-label={trackNames[track]}>
      <div className="mixer-channel-name">
        <h3>
          <Glyph icon={audioIcons[track]} />
          {trackNames[track]}
        </h3>
        <small title={layer.name}>{layer.name || (track === 'origin' && s?.source ? tr('Из исходного видео') : tr('Дорожка пуста'))}</small>
      </div>
      <div className="audio-controls">
        <IconButton
          icon={layer.muted ? VolumeX : Volume2}
          active={layer.muted}
          label={(layer.muted ? tr('Включить ') : tr('Заглушить ')) + trackNames[track]}
          onClick={() => void patch({ muted: !layer.muted }).catch((e) => toast(e.message))}
        />
        <input
          type="range"
          min={0}
          max={100}
          value={volume}
          aria-label={tr('Громкость · ') + trackNames[track]}
          onPointerDown={(e) => {
            dragging.current = true
            e.currentTarget.setPointerCapture(e.pointerId)
          }}
          onChange={(e) => {
            pending.current = e.currentTarget.valueAsNumber
            setDraft(pending.current)
            if (!dragging.current) saveVolume()
          }}
          onPointerUp={finishDrag}
          onLostPointerCapture={finishDrag}
          onBlur={finishDrag}
        />
        <b>{volume}%</b>
        <FilePick
          accept="audio/*"
          onPick={async (f) => {
            try {
              await patch({ url: await storeBlob(f, p.id), name: f.name, muted: false, offset: 0, approvedInput: undefined })
              toast(tr('Аудиофайл добавлен'))
            } catch {
              toast(tr('Не удалось сохранить аудио'))
            }
          }}
        >
          <Glyph icon={Upload} size={14} />
          {tr('Файл')}
        </FilePick>
      </div>
      {material && (
        <div className="mixer-listen">
        <audio
          key={(syncedVoice?.url || material) + (syncedVoice?.start ?? layer.offset ?? 0)}
          ref={player}
          aria-label={tr('Прослушать · ') + trackNames[track]}
          controls
          preload="none"
          src={sceneAudioUrl(p.id, s!.id, track === 'voice' && (s?.voiceover || syncedVoice) ? 'result' : 'source', track)}
          onPlay={(e) => {
            const el = e.currentTarget
            el.volume = layer.muted ? 0 : volume / 100
            el.closest('.dialog-body')
              ?.querySelectorAll('audio')
              .forEach((other) => {
                if (other !== el) other.pause()
              })
          }}
        /></div>
      )}
    </section>
  )
}
export function ResetSceneSound() {
  const { s, changeProject, toast } = useStudio()
  const [busy, setBusy] = useState(false)
  if (!s) return null
  const scene = s
  async function reset() {
    setBusy(true)
    try {
      await changeProject((project) => {
        const current = project.scenes.find((shot) => shot.id === scene.id)
        if (!current) throw Error(tr('Сцена уже удалена.'))
        return updateScene(project, current.id, resetSceneSound(current), false)
      }, 'Восстановлен штатный звук', scene.name)
      toast(tr('Микшер сцены сброшен'))
    } catch (error) {
      toast((error as Error).message)
    } finally {
      setBusy(false)
    }
  }
  return <Button icon={RotateCcw} title={tr('Вернуть штатный звук сцены')} disabled={busy} onClick={() => void reset()}>
    {tr('Сбросить')}
  </Button>
}

export function TrackMixer({ lane }: { lane?: AudioLane }) {
  const { p, s, open, changeProject, toast, manualOnly } = useStudio()
  if (!s) return null
  const take = previewTake(s)
  const soundTake = nativeSoundTake(s, take)
  const voice = !lane || lane === 'voice'
  const effects = !lane || lane === 'effects'
  return (
    <>
      {!manualOnly && !lane && <div className="row-tools">
        <Button icon={Mic} onClick={() => open({ kind: 'audio', audioLane: 'voice' })}>{tr('К озвучке сцены')}</Button>
      </div>}
      {voice && <div className="mixer-channels">
        <SceneAudioMixer scene={s} lane="voice" />
        <AudioRow key={'voice:' + (s.audioReset ?? 0)} track="voice" />
        {take?.syncedVoice && !soundTake && <p className="note">{take.syncedVoice === s.mix.voice.url
          ? tr('Голос синхронизированного дубля управляется дорожкой «Речь».')
          : tr('Артикуляция в этом дубле соответствует предыдущей записи речи.')}</p>}
      </div>}
      {effects && <section className="mixer-channels" aria-label={tr('Эффекты')}>
        <SceneAudioMixer scene={s} lane="effects" />
        {audioLaneMuted(p.audioMuted, 'effects') && <p className="note">{tr('Эффекты выключены в общем миксе.')}</p>}
        {originSound(s) && p.audioMuted?.source && <Button onClick={() => void changeProject((project) => ({
          ...project, audioMuted: { ...project.audioMuted, source: false },
        }), tr('Включена исходная дорожка')).catch((error) => toast(error.message))}>{tr('Включить исходную дорожку проекта')}</Button>}
        {(['origin', 'ambience', 'music'] as const).map((t) => (
          <AudioRow key={t + ':' + (s.audioReset ?? 0)} track={t} />
        ))}
      </section>}
      {(!lane || lane === 'model') && <SceneAudioMixer scene={s} lane="model" />}
      {(!lane || lane === 'music') && <>
        <FilmMusicMixer />
        <SceneAudioMixer scene={s} lane="music" />
      </>}
    </>
  )
}
