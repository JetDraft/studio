import { systemMessage, tr } from '../i18n.ts'
import { useEffect, useState } from 'react'
import { Images, ListVideo, Video } from 'lucide-react'
import { api, type Plan, submitJobs } from '../api'
import { frameLabel, secondsText, originSound, workModeLabels, type VideoInput, type Resolution } from '../model'
import { useStudio } from '../session'
import { Button, Empty, Field, Glyph } from '../components/UI'
import { ProviderModelFields } from '../components/ProviderModelFields'
import { VideoAudioOption } from '../components/VideoAudioOption'
import { ImageModelField } from '../components/ImageModelField'
import { JobIdentification } from '../components/GenerationStatus'
import { PromptPreview, VideoPlanDetails } from '../components/VideoPreflight'
import {
  acceptsAudioReference,
  acceptsContinuityMotion,
  chooseVideoModel,
  defaultVideoInput,
  findVideoModel,
  frameContract,
  isRunpodH3,
  modelsForInput,
  modelsForWorkMode,
  modelAudioChoice,
  workVideoInput,
  modelResolution,
  referenceTrackMuted,
  videoInputLabels,
} from '../videoGeneration'

export function Batch({ kind, continuityOnly = false, openingSceneIds }: {
  kind: 'image' | 'video'
  continuityOnly?: boolean
  openingSceneIds?: string[]
}) {
  const {
    p,
    s,
    w,
    videoPreference,
    rememberVideoPreference,
    open,
    follow,
    generationQueued,
    catalog: { value, error: catalogError },
  } = useStudio()
  const [size, setSize] = useState<Resolution>()
  const [audioChoices, setAudioChoices] = useState<Record<string, boolean>>({})
  const [includeAudio, setIncludeAudio] = useState(true)
  const [sourceMotion, setSourceMotion] = useState(true)
  const [scope, setScope] = useState('all')
  const [frameSelection, setFrameSelection] = useState<'first' | 'last' | 'all'>(continuityOnly ? 'all' : 'first')
  const [linkFirstFrame, setLinkFirstFrame] = useState(false)
  const [preview, setPreview] = useState<{ body: string; revision: string; plan: Plan }>()
  const [error, fail] = useState('')
  const [busy, setBusy] = useState(false)
  const isImage = kind === 'image'
  const videoCatalog = p.reshoot ? (value?.catalog.video || []).filter(isRunpodH3) : value?.catalog.video || []
  const planned = findVideoModel(videoCatalog.filter((model) => model.configured), p.videoModel)
  const hasSource = p.scenes.some((scene) => scene.source)
  const savedInput = planned ? defaultVideoInput(planned) : w.prefs.videoInput
  const targets = scope === 'scene' && s ? [s] : p.scenes
  const showsSourceMotion = !isImage && targets.some((scene) => acceptsContinuityMotion(p, scene))
  const hasVoice = targets.some((scene) => scene.mix.voice.url || originSound(scene))
  const preferredInput = videoPreference?.inputMode || (savedInput === 'voice' && !hasVoice ? 'frames' : savedInput)
  const legacyMode = preferredInput === 'voice' || hasSource && preferredInput !== 'reference' ? preferredInput || 'frames' : 'frames'
  const models = isImage
    ? (value?.catalog.image || []).filter((m) => m.configured)
    : p.workMode ? modelsForWorkMode(videoCatalog, p.workMode) : modelsForInput(videoCatalog, legacyMode)
  const remembered = findVideoModel(models, videoPreference?.model)
  const preferred = isImage ? value?.defaults.imageModel : value?.defaults.videoModel || w.prefs.model
  const selected = isImage ? w.prefs.imageModel : remembered?.id || planned?.id ||
    (!p.workMode && w.prefs.videoInput ? w.prefs.model : undefined)
  const model = chooseVideoModel(models, selected, preferred || '')
  const mode = p.workMode ? workVideoInput(p.workMode, model) : legacyMode
  const showsAudioReference = !isImage && acceptsAudioReference(mode, p.workMode, model)
  const audioReferenceMuted = targets.every((scene) => referenceTrackMuted(p, scene, mode))
  const useAudioReference = showsAudioReference && !audioReferenceMuted && includeAudio
  const audioKey = `${p.workMode || mode}/${model?.id}`
  const allUseVoice = useAudioReference && targets.length > 0 &&
    targets.every((scene) => !!scene.mix.voice.url && !referenceTrackMuted(p, scene, mode))
  const audio = isImage ? undefined : modelAudioChoice(model, p.workMode, audioChoices[audioKey], allUseVoice)
  function selectVideo(model: string, videoInput: VideoInput) {
    rememberVideoPreference({ model, inputMode: videoInput })
  }
  const resolution = modelResolution(model, size || p.resolution)
  const body = JSON.stringify({
    kind,
    model: model?.id,
    projectId: p.id,
    operation: 'batch',
    ...(isImage && {
      slot: frameSelection === 'all' ? undefined : frameSelection,
      linkFirstFrame: frameSelection !== 'first' && linkFirstFrame,
      continuityOnly: continuityOnly || undefined,
    }),
    ...(!isImage && {
      inputMode: mode, resolution, useAudioReference, audio,
      continuityMotion: showsSourceMotion ? sourceMotion : undefined,
    }),
    sceneIds: openingSceneIds ?? (scope === 'scene' && s ? [s.id] : undefined),
  })
  const revision =
    JSON.stringify([p.workMode, p.reshoot, p.intent, p.style, p.customStyles, p.visuals, p.audioMuted, p.scenes.map((v) => [v.id, v.revision, v.keys.first.review, v.direction, v.takeId, v.audioLanes, v.mix, v.voiceover, v.videoReference, v.motionSource, v.motionGuide?.clay.url])]) +
    w.jobs
      .filter((j) => j.projectId === p.id)
      .map((j) => [j.id, j.status, !!j.blocksGeneration].join(':'))
      .join('|')
  const canPlan = !!model?.configured
  const plan =
    canPlan && preview?.body === body && preview.revision === revision ? preview.plan : undefined
  useEffect(() => {
    let alive = true
    fail('')
    if (canPlan)
      api<Plan>('plan', JSON.parse(body))
        .then((v) => {
          if (alive) setPreview({ body, revision, plan: v })
        })
        .catch((e) => {
          if (alive) fail(e.message)
        })
    return () => {
      alive = false
    }
  }, [body, revision, canPlan])
  async function send() {
    if (busy || !plan?.count) return
    setBusy(true)
    fail('')
    const request = { ...JSON.parse(body), planToken: plan.token }
    try {
      const reply = await submitJobs(request)
      await generationQueued(reply)
    } catch (e) {
      fail((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  const rows = plan?.rows || []
  const missing = rows.filter((row) => row.characterOpening === 'missing').map((row) => row.sceneId)
  const totals = rows.filter((v) => !v.reason)
  const seconds = totals.reduce((v, r) => v + r.seconds, 0)
  const cost =
    totals.every((r) => r.quote?.amount != null) && totals.length
      ? totals.reduce((v, r) => v + (r.quote?.amount || 0), 0)
      : null
  return (
    <>
      {!isImage && (
        <div className="info-line">
          <Glyph icon={Video} />
          {p.reshoot ? tr('Пересъёмка по кадрам') : p.workMode ? workModeLabels[p.workMode] : tr('Один клип на каждую выбранную сцену')}
        </div>
      )}
      {showsSourceMotion && <label className="checkline">
        <input type="checkbox" checked={sourceMotion} disabled={busy}
          onChange={(event) => setSourceMotion(event.target.checked)} />
        {tr('Повторять движение исходного видео')}
      </label>}
      {openingSceneIds && <p className="note">{tr('Только недостающие начальные кадры · ')}{openingSceneIds.length}{tr('. После генерации откройте видео и проверьте лица и свет.')}</p>}
      <div className="fields-2">
        {!openingSceneIds && <Field label={tr('Область запуска')}>
          <select value={scope} onChange={(e) => setScope(e.target.value)}>
            <option value="all">{tr('Весь таймлайн · ')}{p.scenes.length}</option>
            {s && <option value="scene">{tr('Текущая сцена · ')}{s.name}</option>}
          </select>
        </Field>}
        {isImage && !continuityOnly && !openingSceneIds && (
          <Field label={tr('Кадры')}>
            <select
              value={frameSelection}
              onChange={(e) => setFrameSelection(e.target.value as typeof frameSelection)}
            >
              <option value="first">{tr('Все начальные кадры')}</option>
              <option value="last">{tr('Все конечные кадры')}</option>
              <option value="all">{tr('Все кадры')}</option>
            </select>
          </Field>
        )}
        {!isImage && !p.workMode && (hasSource || modelsForInput(videoCatalog, 'voice').length > 0) && (
          <Field label={tr('Вход модели')}>
            <select
              value={mode}
              onChange={(e) => {
                const videoInput = e.target.value as VideoInput
                const choices = modelsForInput(videoCatalog, videoInput)
                const next = chooseVideoModel(choices, undefined, preferred || '', model?.provider)
                if (next) selectVideo(next.id, videoInput)
              }}
            >
              {Object.entries(videoInputLabels).filter(([id]) => id === 'frames' || id === 'voice' || hasSource).map(([id, name]) => (
                <option key={id} value={id}>
                  {name}
                </option>
              ))}
            </select>
          </Field>
        )}
        {isImage && <ImageModelField />}
      </div>
      {isImage && !continuityOnly && frameSelection !== 'first' && (
        <label className="checkline">
          <input
            type="checkbox"
            checked={linkFirstFrame}
            onChange={(e) => setLinkFirstFrame(e.target.checked)}
          />
          {tr('Дождаться начального кадра и использовать его для конечного')}
        </label>
      )}
      {!isImage && (
        <>
          <ProviderModelFields
            models={models}
            model={model}
            preferred={preferred || ''}
            onChange={(next) => selectVideo(next.id, p.workMode ? workVideoInput(p.workMode, next) : mode)}
          />
          <Field label={tr('Разрешение')}>
            <select value={resolution} onChange={(e) => setSize(e.target.value as Resolution)}>
              {(model?.resolutions || [resolution]).map((r) => (
                <option key={r}>{r}</option>
              ))}
            </select>
          </Field>
        </>
      )}
      {value && !canPlan && (
        <Empty title={isImage ? tr('Подключите модель изображений') : tr('Подключите видеомодель для этого режима')}>
          <Button onClick={() => open({ kind: 'settings' })}>{tr('Настройки моделей')}</Button>
        </Empty>
      )}
      {showsAudioReference && <label className="checkline">
        <input type="checkbox" checked={useAudioReference} disabled={audioReferenceMuted || busy}
          onChange={(e) => setIncludeAudio(e.target.checked)} />
        {mode === 'audio' ? tr('Передать исходный звук') : tr('Передать дорожку «Речь»')}
        {audioReferenceMuted && <span className="note">{tr('Дорожка выключена в выбранных сценах.')}</span>}
      </label>}
      {audio !== undefined && (
        <VideoAudioOption checked={audio} onChange={(checked) => setAudioChoices((old) => ({ ...old, [audioKey]: checked }))}
          outputOnly={model?.modelAudio?.outputOnly || model?.referenceFields?.[2] === 'sounds' && useAudioReference && hasVoice}
          disabled={busy} />
      )}
      {audio !== undefined && useAudioReference && hasVoice && model?.modelAudio?.withoutReference &&
        <p className="note">{tr('Галочка действует для сцен без переданной записи речи.')}</p>}
      {!isImage && model && (mode === 'frames' || model.fixedReferenceAudio) && <p className="note">{frameContract(model, 0, !!p.workMode)}</p>}
      {!isImage && model?.referenceOnly && (
        <p className="note">
          {tr('Vidu S2 получает исходное видео каждой сцены и одно изображение с целевым стилем.')}
        </p>
      )}
      {plan && (
        <>
          <div className="batch-summary">
            <strong>{plan.count}</strong>
            <span>
              {tr('заданий к запуску')}{!isImage && plan.count > 0 ? ' · ' + secondsText(seconds) : ''}
            </span>
          </div>
          <p className="note">
            {isImage
              ? tr('Студия генерирует до трёх кадров одновременно. Готовые кадры сохраняются.')
              : p.workMode ? tr('Готовые видеодубли сохраняются.')
              : mode === 'frames'
                ? tr('Губы в дублях по кадрам можно синхронизировать с готовой речью отдельно через Sync-3.')
                : mode === 'voice'
                  ? tr('Модель получает начальные кадры и готовую речь каждой сцены.')
                  : tr('Длительность каждой сцены берётся из исходного отрывка.')}{' '}
            {plan.count > 0 &&
              (cost === null
                ? tr('Стоимость рассчитывает провайдер.')
                : tr('Оценка · ') + Number(cost.toFixed(3)) + ' ' + totals[0].quote?.unit + '.')}
          </p>
          {missing.length > 0 && <div className="row-tools">
            <Button icon={Images} onClick={() => open({ kind: 'batchImages', openingSceneIds: missing })}>
              {tr('Подготовить начальные кадры · ')}{missing.length}
            </Button>
          </div>}
          <div className="batch-list">
            {rows.map((row) => (
              <div
                key={row.sceneId + row.slot}
                className={'batch-row ' + (row.reason ? 'skip' : '')}
              >
                <span>
                  {row.name}
                  <small>
                    {row.slot ? frameLabel(row.slot) : tr('Сцена · ') + secondsText(row.sceneSeconds ?? row.seconds)}
                  </small>
                </span>
                <b>
                  {systemMessage(row.reason) ||
                    (row.waitingForFirst
                      ? tr('После начального кадра')
                      : row.waitingForFrames
                        ? tr('После кадров')
                        : tr('К запуску'))}
                </b>
                {row.job && <div className="batch-row-details">
                  <JobIdentification job={row.job} />
                  <Button icon={ListVideo} onClick={() => open({ kind: 'queue', jobId: row.job!.id })}>{tr('Открыть задание')}</Button>
                </div>}
                {row.audioRequired && <div className="batch-row-details">
                  <Button onClick={() => {
                    follow(row.sceneId)
                    open({ kind: 'audio' })
                  }}>{tr('Открыть озвучку')}</Button>
                </div>}
                <div className="batch-row-details">
                  {!isImage && row.needsVisualKeyframe && <Button onClick={() => {
                    follow(row.sceneId)
                    open({ kind: 'frame', slot: 'first' })
                  }}>{tr('Открыть начальный кадр')}</Button>}
                  {isImage ? <PromptPreview row={row} /> : <VideoPlanDetails row={row} />}
                </div>
              </div>
            ))}
          </div>
        </>
      )}
      {(error || catalogError) && (
        <p role="alert" className="error">
          {error || catalogError}
        </p>
      )}
      <div className="actions">
        <Button icon={ListVideo} onClick={() => open({ kind: 'queue' })}>
          {tr('Очередь')}
        </Button>
        <Button
          primary
          icon={isImage ? Images : Video}
          disabled={busy || !plan?.count}
          onClick={() => void send()}
        >
          {busy ? tr('Добавляем…') : tr('Запустить')}
          {plan?.count ? ' · ' + plan.count : ''}
        </Button>
      </div>
    </>
  )
}
