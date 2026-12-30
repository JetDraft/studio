import { systemMessage, tr } from '../i18n.ts'
import { timelineAudioMuteLabel } from '../audioMuteLabel.ts'
import { memo, useEffect, useLayoutEffect, useMemo, useRef, useState, type MouseEvent, type ReactNode } from 'react'
import {
  AudioLines,
  Camera,
  Captions,
  Clapperboard,
  CornerDownRight,
  FileText,
  Film,
  Focus,
  ScanSearch,
  Frame,
  GripVertical,
  Images,
  Layers3,
  Lock,
  LoaderCircle,
  Mic,
  Music2,
  Palette,
  Plus,
  RotateCw,
  Route,
  ScanLine,
  Slice,
  Blend,
  Sparkles,
  Square,
  Video,
  Volume2,
  VolumeX,
  ZoomIn,
  ZoomOut,
} from 'lucide-react'
import {
  FPS,
  previewTake,
  frameSpec,
  frameLabel,
  timelineKeys,
  number,
  secondsText,
  selectedKeyImage,
  missingFrameInput,
  hasOnCameraSpeech,
  sceneSoundLayers,
  sceneAudioFader,
  audioLaneMuted,
  audioLaneNames,
  workHasAudio,
  type WorkMode,
  shortTime,
  timecode,
  takeVersion,
  splitScene,
  uid,
  type Basis,
  type AudioLane,
  type FrameTarget,
  type Scene,
  type Span,
} from '../model'
import { Overview } from './Overview'
import { usePlayheadDrag } from './usePlayheadDrag'
import { useSceneReorder, type SceneOrderPreview } from './useSceneReorder'
import {
  clamp,
  timeUnit,
  unitTime,
  scaleRange,
  fitAt,
  keyTrackLayout,
  tickStep,
  type TimelineMode,
} from '../timelineScale'
import { referencesTitle, useStudio } from '../session'
import { Button, Glyph, IconButton, Picture } from '../components/UI'
import { WorkModeSelect } from '../components/WorkModeSelect'
import { chooseVideoModel, isRunpodH3, modelsForWorkMode } from '../videoGeneration'
import { GenerationMark, TimelineVideoProgress } from '../components/GenerationStatus'
import { Wave } from '../components/Waveform'
import { StopJobsDialog, TrackStop } from '../components/StopJobs'
import { failedFrameAttempt, failedVideoAttempt, generationLabel, isActiveJob, jobErrorMessage, retryableAudioJobs, sceneAudioJob } from '../generationActivity'
import { styleName, visualStyle } from '../visualStyles'
import { assignedReferences, setProjectFrameReference } from '../projectFrames'
import { TimelineReferencePicker } from './ProjectFrameReferences'
import { TransitionEditor } from './Transitions'
import { sceneTransitions, type SceneEdge, type TransitionTarget } from '../transitions'
import { usePageLayer } from '../navigation'
import { MusicFilePicker, SceneAudioMute } from './AudioMix'

type TrackMutes = {
  pending: Record<AudioLane, boolean | undefined>
  set: (group: AudioLane, mute: boolean) => void
}

function TrackMute({
  title,
  muted,
  saving,
  toggle,
}: {
  title: string
  muted: boolean
  saving: boolean
  toggle: () => void
}) {
  const label = timelineAudioMuteLabel(muted, title)
  return (
    <button
      className="track-mute"
      type="button"
      aria-label={label}
      title={label}
      aria-pressed={muted}
      disabled={saving}
      onClick={toggle}
    >
      <Glyph icon={muted ? VolumeX : Volume2} size={15} />
      {title}
    </button>
  )
}
function QuickGenerate({
  label,
  busy,
  disabled = false,
  run,
}: {
  label: string
  busy: boolean
  disabled?: boolean
  run: () => void
}) {
  return (
    <button
      type="button"
      className="quick-generate"
      disabled={busy || disabled}
      aria-label={label}
      title={disabled ? label : label + tr(' · текущие настройки')}
      onClick={run}
    >
      <Glyph icon={busy ? LoaderCircle : Sparkles} size={12} />
    </button>
  )
}
const Tracks = memo(function Tracks({
  list,
  before,
  after,
  onSelect,
  mode,
  scale,
  trackMutes,
  chooseReferenceKey,
  assigning,
  orderPreview,
  razor,
}: {
  list: Span[]
  mode: TimelineMode
  scale: number
  before: number
  after: number
  onSelect: (id: string, fraction?: number, basis?: Basis) => void
  trackMutes: TrackMutes
  chooseReferenceKey?: (slot: FrameTarget) => void
  assigning: boolean
  orderPreview: SceneOrderPreview | null
  razor: boolean
}) {
  const {
    p,
    s: current,
    open,
    generationJobs,
    frameAttempts,
    videoAttempts,
    audioAttempts,
    queue,
    retryAudio,
    generateVideo,
    videoSettings,
    isSubmitting,
    manualOnly,
    catalog,
    imageGenerationIssue,
    referencePlacement,
  } = useStudio()
  const muted = (lane: AudioLane) => trackMutes.pending[lane] ?? audioLaneMuted(p.audioMuted, lane)
  const projectStyle = visualStyle(p)
  const [transition, setTransition] = usePageLayer<TransitionTarget | null>('transition', null)
  function openTransition(scene: Scene, edge: SceneEdge) {
    onSelect(scene.id, edge === 'end' ? 0.99999 : 0)
    setTransition({ sceneId: scene.id, edge })
  }
  function transitionButton({ scene, index }: Span, edge: SceneEdge) {
    const { entry, exit, inheritStart, inheritEnd } = sceneTransitions(p, index)
    const startActive = entry ? entry.type !== 'cut' : inheritStart
    const endActive = exit ? exit.type !== 'cut' : inheritEnd
    const label = (edge === 'start' ? tr('Переход сцены') : tr('Переход в конце сцены')) + ' · ' + scene.name
    return (
      <button
        type="button"
        className="transition-mark"
        data-active={(endActive || (edge === 'start' && startActive)) || undefined}
        aria-label={label}
        aria-haspopup="dialog"
        title={label}
        onClick={() => openTransition(scene, edge)}
      >
        <Glyph icon={Blend} size={14} />
      </button>
    )
  }
  const canReorder = p.scenes.length > 1 && !referencePlacement && !razor
  const width = (sp: Span) => (mode === 'shots' ? 1 : sp.length) * scale
  const columns = {
    gridTemplateColumns: [before, ...list.map(width), after]
      .filter((x) => x > 0)
      .map((x) => x + 'px')
      .join(' '),
  }
  const row = (title: string, icon: typeof Video, cls: string, render: (s: Span) => ReactNode, lane?: AudioLane) => (
    <div className={'tr ' + cls} data-audio-lane={lane}>
      <div className="track-label">
        {lane ? (<>
          <TrackMute
            title={title}
            muted={muted(lane)}
            saving={trackMutes.pending[lane] !== undefined}
            toggle={() => trackMutes.set(lane, !muted(lane))}
          />
          {lane === 'music' && <>
            {!manualOnly && <button type="button" className="music-generate" title={tr('Сгенерировать музыку фильма')}
              aria-label={tr('Сгенерировать музыку фильма')} onClick={() => open({ kind: 'audio', audioLane: 'music' })}>
              <Sparkles size={14} /></button>}
            <MusicFilePicker compact />
          </>}
        </>
        ) : (
          <>
            <Glyph icon={icon} size={16} />
            {cls === 'motion-row' ? (
              <button onClick={() => open({ kind: 'motion', scope: 'project' })}>{title}</button>
            ) : cls === 'scene-row' ? (
              <>
                <button title={tr('Параметры выбранной сцены')} onClick={() => open({ kind: 'scene' })}>
                  {title}
                </button>
                {list.some((span) => width(span) < 20) && (
                  <button
                    type="button"
                    className="compact-transitions"
                    aria-label={tr('Переход выбранной сцены')}
                    title={tr('Переход выбранной сцены')}
                    aria-haspopup="dialog"
                    onClick={() => openTransition(current || p.scenes[0], 'start')}
                  >
                    <Glyph icon={Blend} size={14} />
                  </button>
                )}
              </>
            ) : (
              <span>{title}</span>
            )}
          </>
        )}
      </div>
      <div className="lanes" style={columns} draggable={(cls === 'scene-row' && canReorder) || undefined}>
        {before > 0 && <span />}
        {list.map((s) => (
          <div
            className={
              'segment ' +
              (width(s) < 20
                ? 'sliver '
                : width(s) < 70
                  ? 'narrow '
                  : width(s) < 132
                    ? 'medium '
                    : '') +
              (s.scene.id === current?.id ? 'selected' : '')
            }
            data-scene={s.scene.id}
            data-dragging={(cls === 'scene-row' && orderPreview?.sourceId === s.scene.id) || undefined}
            data-insert={cls === 'scene-row' && orderPreview?.target?.anchorId === s.scene.id ? orderPreview.target.side : undefined}
            title={title + ' · ' + s.scene.name + ' · ' + secondsText(s.length)}
            key={s.scene.id}
          >
            {width(s) < 20 && cls !== 'key-row' && cls !== 'motion-row' && cls !== 'video-row' && cls !== 'look-row' && cls !== 'sound-row' ? (
              <button
                className="cut-mark"
                aria-label={title + ' · ' + s.scene.name}
                onClick={() => {
                  onSelect(s.scene.id)
                  if (cls !== 'scene-row')
                    open({
                      kind: cls === 'script-row' ? 'script' : 'mixTracks',
                      scope: 'scene',
                    })
                }}
              />
            ) : (
              render(s)
            )}
          </div>
        ))}
        {after > 0 && <span />}
      </div>
    </div>
  )
  function edit(span: Span, kind: 'sources' | 'script' | 'visuals' | 'audio' | 'mixTracks' | 'scene') {
    onSelect(span.scene.id)
    open({ kind, scope: 'scene' })
  }
  function audioRow(lane: AudioLane, icon: typeof AudioLines) {
    const name = audioLaneNames[lane]
    return row(name, icon, 'sound-row', (sp) => {
      const attempts = audioAttempts.get(sp.scene.id)
      const job = lane === 'model' ? undefined : sceneAudioJob(attempts, sp.scene.revision, lane)
      const title = name + ' · ' + sp.scene.name
      const openLane = () => {
        onSelect(sp.scene.id)
        open({ kind: 'audio', scope: 'scene', audioLane: lane })
      }
      if (job) {
        const label = generationLabel(job)
        const reason = job.status === 'error' && !job.blocksGeneration && jobErrorMessage(job)
        const compact = width(sp) < 56
        const active = isActiveJob(job)
        const canRetry = !compact && !active && catalog.value?.canRetryAudio &&
          retryableAudioJobs(attempts, sp.scene.revision, lane).length > 0
        const retryLabel = tr('Повторить задание · ') + title
        const busy = isSubmitting(sp.scene.id, 'audio')
        return (
          <div className="sound-slot">
            <button type="button" className="pending-clip working-clip" data-job-state={job.status}
              aria-label={title + ' · ' + label} title={[title, label, reason || (active && systemMessage(job.progress))].filter(Boolean).join('\n')}
              onClick={openLane}>
              <GenerationMark job={job} />
              <span>{label}</span>
            </button>
            {!compact && active && <TrackStop jobs={[job]} inline label={tr('Остановить задание · ') + title} />}
            {canRetry && (
              <button type="button" className="sound-retry" disabled={busy} aria-busy={busy}
                aria-label={retryLabel} title={retryLabel} onClick={() => void retryAudio(sp.scene, lane)}>
                <Glyph icon={busy ? LoaderCircle : RotateCw} size={12} />
                <span>{tr('Повторить')}</span>
              </button>
            )}
            {width(sp) >= 56 && <SceneAudioMute scene={sp.scene} lane={lane} compact />}
          </div>
        )
      }
      const compact = width(sp) < 20
      const shotMuted = sceneAudioFader(sp.scene, lane).muted
      return <div className="sound-slot" data-scene-muted={shotMuted || undefined}>
        <button type="button" className={compact ? 'cut-mark' : 'audio-clip'} aria-label={title} title={title} onClick={openLane}>
          {!compact && <Wave layers={sceneSoundLayers(sp.scene, sp.length, p.audioMuted?.source, lane, p.musicBed, sp.start)}
            muted={muted(lane) || shotMuted} />}
        </button>
        {width(sp) >= 44 && <SceneAudioMute scene={sp.scene} lane={lane} compact />}
      </div>
    }, lane)
  }
  return (
    <>
      {row(tr('Сцены'), Clapperboard, 'scene-row', (sp) => (
        <div className="scene-strip">
          {transitionButton(sp, 'start')}
          <button
            type="button"
            className="scene-cell"
            aria-label={(razor ? tr('Разрезать ') : tr('Выбрать ')) + sp.scene.name}
            title={razor ? tr('Разрезать сцену в месте щелчка') : sp.scene.name + ' · ' + secondsText(sp.length) + (canReorder ? tr(' · перетащите для перестановки') : '') + tr(' · двойной щелчок для настроек')}
            onClick={() => onSelect(sp.scene.id)}
            onDoubleClick={() => edit(sp, 'scene')}
          >
            {canReorder && <GripVertical className="scene-grip" size={13} aria-hidden="true" />}
            <b>{number(sp.index)}</b>
            <span>{sp.scene.name}</span>
          </button>
          {sp.index === p.scenes.length - 1 && transitionButton(sp, 'end')}
        </div>
      ))}
      {transition && <TransitionEditor key={transition.sceneId + '/' + transition.edge} target={transition} close={() => setTransition(null)} />}
      {p.workMode !== 'photo-audio' && row(tr('Сценарий'), FileText, 'script-row', (sp) => (
        <button className="script-clip" onClick={() => edit(sp, 'script')}>
          <Glyph icon={Captions} size={13} />
          <span>
            {sp.scene.script.replace(
              /^(?:PLAN[^\n]*\n\s*)?(?:1\.\s*)?(?:shot overview and visible event|overview)\s*:\s*/i,
              '',
            ) || tr('Описать сцену')}
          </span>
        </button>
      ))}
      {list.length > 0 && (
        <div className="tr project-style-row">
          <div className="track-label">
            <Glyph icon={Palette} size={16} />
            {tr('Визуальный стиль')}
          </div>
          <button
            className="project-style-band"
            title={tr('Изменить визуальный стиль · ') + styleName(projectStyle)}
            onClick={() => open({ kind: 'styles', scope: 'project' })}
          >
            <span className="project-style-caption">
              {projectStyle.image ? (
                <Picture asset={projectStyle.image} />
              ) : (
                <Glyph icon={Camera} size={14} />
              )}
              <strong>{styleName(projectStyle)}</strong>
              {!projectStyle.id && <small>{tr('По умолчанию')}</small>}
            </span>
          </button>
        </div>
      )}
      {row(tr(referencesTitle), Layers3, 'look-row', (sp) => {
        const local = !!sp.scene.style
        const style = local ? visualStyle(p, sp.scene) : projectStyle
        const bound = p.visuals.flatMap((visual) => {
          const look = visual.looks.find((v) => v.id === sp.scene.bindings[visual.id])
          return look ? [{ visual, look }] : []
        })
        const references = [...new Map(assignedReferences(sp.scene).map((r) => [r.image, r])).values()]
        const names = [local ? styleName(style) : '', ...references.map((r) => r.label), ...bound.map(({ visual }) => visual.name)]
          .filter(Boolean)
          .join(' · ')
        const title = [
          sp.scene.name,
          (local ? tr('Стиль сцены') : tr('Визуальный стиль')) + ' · ' + styleName(style),
          ...references.map((r) => tr('Кадр из проекта · ') + r.label),
          ...bound.map(({ visual, look }) => visual.name + ' · ' + look.name),
        ].join(' — ')
        return (
          <button
            className={'look-clip' + (local ? ' local-style' : !names ? ' inherited' : '')}
            title={title}
            aria-label={title}
            onClick={() => edit(sp, 'visuals')}
          >
            {local &&
              (style.image ? <Picture asset={style.image} /> : <Glyph icon={Palette} size={13} />)}
            {references.slice(0, 2).map((r) => <Picture key={r.image} asset={r.image} loading="lazy" />)}
            {bound.slice(0, Math.max(0, 2 - references.length)).map(({ visual, look }) => (
              <Picture key={visual.id} asset={look.image} />
            ))}
            {!names && <Glyph icon={CornerDownRight} size={12} />}
            <span>{names || tr('Из проекта')}</span>
          </button>
        )
      })}
      {audioRow('voice', Mic)}
      {audioRow('effects', AudioLines)}
      {audioRow('model', Volume2)}
      {audioRow('music', Music2)}
      {row(tr('Ключевые кадры'), Images, 'key-row', (sp) => {
        const keys = timelineKeys(sp.scene)
        const showPicker = !referencePlacement && !!(sp.scene.source || sp.scene.frames.length || sp.scene.sketch)
        const positions = keys.length > 2 ? keyTrackLayout(keys, sp.scene.seconds, Math.max(1, width(sp) - 6), showPicker && width(sp) >= 70) : undefined
        return <div className={'key-pair' + (positions ? ' timed-keys' : '') + (referencePlacement?.sceneId === sp.scene.id ? ' picking-target' : '')}>
          {keys.map(({ slot: k, number: ordinal, label, at, key }) => {
            const job = generationJobs.get(sp.scene.id)?.[k]
            const attempt = job ?? failedFrameAttempt(frameAttempts, sp.scene, k)
            const image = selectedKeyImage(sp.scene, k)
            const issue = imageGenerationIssue || missingFrameInput(sp.scene, k, p)
            const fixedReferences = key.references ?? []
            const title = (referencePlacement ? tr('Назначить референс · ') : '') +
              frameLabel(k) + ' · ' + sp.scene.name + ' · ' + label +
              (attempt ? ' · ' + generationLabel(attempt) : '') +
              (!job && attempt && image ? tr(' · Показан прежний кадр') : '') +
              (fixedReferences.length ? tr(' · Референсы: ') + fixedReferences.map((r) => r.label).join(', ') : '')
            return (
              <div className="key-slot" key={k} data-slot={k} style={positions?.[k]}>
                <button
                  className="key-main"
                  title={title}
                  aria-label={title}
                  data-job-state={attempt?.status}
                  disabled={!!referencePlacement && (assigning || referencePlacement.sceneId !== sp.scene.id)}
                  onClick={() => {
                    if (referencePlacement) return chooseReferenceKey?.(k)
                    onSelect(sp.scene.id, Math.min(0.999999, at / sp.scene.seconds))
                    open({ kind: 'frame', slot: k, jobId: attempt?.id })
                  }}
                >
                  {image ? <Picture asset={image} /> : !attempt && <Glyph icon={Frame} size={14} />}
                  {attempt && (
                    <span className={'key-activity ' + attempt.status} aria-hidden="true">
                      <GenerationMark job={attempt} />
                      <small>
                        {attempt.status === 'running'
                          ? tr('В работе')
                          : attempt.status === 'queued'
                            ? tr('В очереди')
                            : job ? tr('Проверить') : tr('Ошибка')}
                      </small>
                    </span>
                  )}
                  {!!fixedReferences.length && <span className="key-reference-mark"><Glyph icon={Images} size={11} />{fixedReferences.length}</span>}
                  <span className="key-label">{k === 'first' ? tr('Начало') : k === 'last' ? tr('Конец') : ordinal}</span>
                </button>
                {isActiveJob(job) && !referencePlacement && (
                  <TrackStop jobs={[job]} label={tr('Остановить генерацию кадра · ') + label + ' · ' + sp.scene.name} />
                )}
                {!job && !referencePlacement && (
                  <QuickGenerate
                    label={
                      tr('Сгенерировать ') + frameLabel(k).toLowerCase() + ' · ' + sp.scene.name +
                      (issue ? ' · ' + issue : '')
                    }
                    disabled={!!issue}
                    busy={isSubmitting(sp.scene.id, k)}
                    run={() => void queue(frameSpec(p, sp.scene, k), sp.scene)}
                  />
                )}
              </div>
            )
          })}
          {showPicker && (
            <button className="pick-keys" style={positions?.picker} title={tr('Выбрать кадры для видео · ') + sp.scene.name}
              aria-label={tr('Выбрать кадры для видео · ') + sp.scene.name} onClick={() => edit(sp, 'sources')}>
              <Glyph icon={Images} size={13} /><span>{videoSettings(sp.scene).frames.length}</span>
            </button>
          )}
        </div>
      })}
      {row(tr('Схема движения'), Route, 'motion-row', (sp) => (
        <button className="motion-cell" title={tr('Схема движения · ') + sp.scene.name}
          aria-label={tr('Схема движения · ') + sp.scene.name} onClick={() => {
            onSelect(sp.scene.id)
            open({ kind: 'motion', scope: 'scene' })
          }}>
          <Glyph icon={sp.scene.motionGuide ? Route : Plus} size={14} />
          {width(sp) > 65 && <span>{sp.scene.motionGuide ? tr('Смотреть') : tr('Построить')}</span>}
        </button>
      ))}
      {row(tr('Видео'), Video, 'video-row', (sp) => {
        const take = previewTake(sp.scene)
        const mounted = take && take.id === sp.scene.takeId
        const job = generationJobs.get(sp.scene.id)?.video
        const failure = !take && !job ? failedVideoAttempt(videoAttempts, sp.scene) : undefined
        const attempt = job ?? failure
        const { needsProvider, problem, mode } = videoSettings(sp.scene)
        const visibleSpeech = workHasAudio(p.workMode) && hasOnCameraSpeech(sp.scene)
        const chooseSpeechInput = !p.workMode && mode === 'frames' && visibleSpeech
        const settingsRequired = manualOnly || (!!catalog.value && needsProvider)
        const generationIssue = manualOnly
          ? tr('Генерация через API выключена настройкой сервера.')
          : catalog.error || (catalog.value ? problem : tr('Проверяем подключения…'))
        const quickLabel = failure ? tr('Настроить новую генерацию видео')
          : generationIssue || (chooseSpeechInput ? tr('Выбрать способ генерации видео с речью')
            : take ? tr('Сгенерировать ещё одну версию видео') : tr('Сгенерировать видео'))
        const count = [16, 8, 4, 2].find((n) => width(sp) >= n * 60) || 1
        const strip = take && '/api/projects/' + encodeURIComponent(p.id) + '/scenes/' +
          encodeURIComponent(sp.scene.id) + '/takes/' + encodeURIComponent(take.id) +
          '/filmstrip?count=' + count + '&range=' + take.start + '-' + take.duration
        const openVideo = () => {
          if (!job && !take && settingsRequired && (!failure || manualOnly)) {
            open({ kind: 'settings' })
            return
          }
          onSelect(sp.scene.id, 0, mounted ? 'result' : undefined)
          open(job || take ? { kind: 'ready', jobId: job?.id } : { kind: 'generate' })
        }
        if (isActiveJob(job)) {
          return <div className="video-slot">
            <TimelineVideoProgress job={job} name={sp.scene.name} onClick={openVideo} />
            <TrackStop jobs={[job]} label={(job.spec.voiceSync ? tr('Остановить синхронизацию губ') : tr('Остановить генерацию видео')) + ' · ' + sp.scene.name} />
          </div>
        }
        return (
          <div className="video-slot">
            <button
              className={attempt ? 'pending-clip working-clip' : take ? 'video-clip' : 'pending-clip'}
              data-job-state={attempt?.status}
              disabled={!take && !attempt && !manualOnly && !catalog.value && !catalog.error}
              title={
                attempt
                  ? ((failure && jobErrorMessage(failure)) || generationLabel(attempt)) + ' · ' + sp.scene.name
                  : take
                    ? tr('Открыть версии видео · ') + sp.scene.name
                    : (generationIssue || tr('Подготовить генерацию')) + ' · ' + sp.scene.name
              }
              onClick={openVideo}
            >
              {attempt ? (
                <>
                  <GenerationMark job={attempt} />
                  <span>{generationLabel(attempt)}</span>
                </>
              ) : take ? (
                <>
                  <Picture asset={take.poster} className="clip-poster" loading="lazy" />
                  <img className="clip-filmstrip" key={strip} src={strip} loading="lazy" alt=""
                    onError={(e) => { e.currentTarget.hidden = true }} />
                  <span>
                    <Glyph icon={mounted && sp.scene.takeLocked ? Lock : Film} size={12} />
                    {(mounted ? tr('Версия ') : tr('Предпросмотр версии ')) + takeVersion(sp.scene, take)}
                    {mounted && sp.scene.takeLocked && tr(' · Утверждён')}
                    {take.edit && (take.edit.kind === 'insert' ? tr(' · Перебивка') : tr(' · Время движения'))}
                    {take.syncedVoice && !take.audioDriven && (
                      <span className="dubbed-take" title={tr('Видео переозвучено')} role="img" aria-label={tr('Видео переозвучено')}>
                        <Glyph icon={Mic} size={12} />
                      </span>
                    )}
                    {sp.scene.takes.length > 1 && (
                      <b className="video-count" title={tr('Всего версий')}>
                        {sp.scene.takes.length}
                      </b>
                    )}
                  </span>
                  <small>{secondsText(take.duration)}</small>
                </>
              ) : (
                <>
                  <Glyph icon={manualOnly ? Video : Sparkles} size={13} />
                  <span>{generationIssue || tr('Настроить генерацию')}</span>
                </>
              )}
            </button>
            {!job && !manualOnly && (
              <QuickGenerate
                label={quickLabel + ' · ' + sp.scene.name}
                busy={isSubmitting(sp.scene.id, 'video')}
                disabled={!failure && !!generationIssue}
                run={failure ? openVideo : async () => {
                  if (chooseSpeechInput || await generateVideo(sp.scene)) {
                    onSelect(sp.scene.id, 0, mounted ? 'result' : undefined)
                    open({ kind: 'generate' })
                  }
                }}
              />
            )}
          </div>
        )
      })}
    </>
  )
})
export function Timeline({
  list,
  total,
  time,
  playing,
  seek,
  select,
  trackMutes,
  viewControls,
}: {
  list: Span[]
  total: number
  time: number
  playing: boolean
  seek: (time: number, playAfterSeek?: boolean) => void
  select: (id: string, f?: number, b?: Basis) => void
  trackMutes: TrackMutes
  viewControls: ReactNode
}) {
  const { open, p, w, s: current, panel, manualOnly, referencePlacement, changeProject, toast, follow, catalog } = useStudio()
  const activeJobs = useMemo(() => w.jobs.filter((job) => job.projectId === p.id && isActiveJob(job)), [w.jobs, p.id])
  const [stopOpen, setStopOpen] = useState(false)
  const [savingMode, setSavingMode] = useState(false)
  async function switchWorkMode(workMode: WorkMode, reshoot = false) {
    setSavingMode(true)
    try {
      const compatible = modelsForWorkMode(catalog.value?.catalog.video || [], workMode)
      const models = reshoot ? compatible.filter(isRunpodH3) : compatible
      await changeProject((project) => ({
        ...project, workMode, reshoot: reshoot ? {} : undefined,
        videoModel: chooseVideoModel(models, project.videoModel, catalog.value?.defaults.videoModel || w.prefs.model)?.id
          ?? (reshoot ? undefined : project.videoModel),
      }), 'Изменён режим работы')
    } catch (error) {
      toast((error as Error).message)
    } finally {
      setSavingMode(false)
    }
  }
  const placementScene = referencePlacement && p.scenes.find((scene) => scene.id === referencePlacement.sceneId)
  const [assigning, setAssigning] = useState(false)
  const placing = useRef(false), activePlacement = useRef(referencePlacement)
  useLayoutEffect(() => { activePlacement.current = referencePlacement }, [referencePlacement])
  function returnToReferences() {
    if (placementScene) follow(placementScene.id)
    open({ kind: 'visuals', scope: 'scene' })
  }
  async function chooseReferenceKey(slot: FrameTarget) {
    if (!referencePlacement || !placementScene || placing.current) return
    const { frame, previous, revision } = referencePlacement
    placing.current = true
    setAssigning(true)
    try {
      await changeProject((project) =>
        setProjectFrameReference(project, placementScene.id, frame, previous, `key:${slot}`, revision),
        'Назначен референс ключевого кадра', `${placementScene.name} · ${frame.label}`)
      toast(tr('Референс назначен · ') + timelineKeys(placementScene).find((k) => k.slot === slot)?.label)
    } catch (e) {
      toast((e as Error).message)
    } finally {
      placing.current = false
      setAssigning(false)
      if (activePlacement.current === referencePlacement) returnToReferences()
    }
  }
  const section = useRef<HTMLElement>(null),
    scroll = useRef<HTMLDivElement>(null)
  const [razor, setRazor] = useState(false)
  const editInProgress = useRef(false)
  const canEdit = list.length > 0 && !panel && !referencePlacement
  const razorActive = razor && canEdit
  function toggleRazor() {
    setRazor((active) => !active)
    section.current?.focus({ preventScroll: true })
  }
  async function editTimeline(edit: () => Promise<void>) {
    if (editInProgress.current) return
    editInProgress.current = true
    section.current?.focus({ preventScroll: true })
    if (playing) seek(time)
    try {
      await edit()
    } catch (error) {
      toast((error as Error).message)
    } finally {
      editInProgress.current = false
    }
  }
  function cutTarget(event: MouseEvent) {
    return (
      event.target instanceof Element &&
      !event.target.closest('.transition-mark') &&
      event.target.closest<HTMLElement>(':is(.scene-row, .video-row) .segment[data-scene]')
    )
  }
  function cutAtPointer(event: MouseEvent<HTMLDivElement>) {
    if (!razorActive) return
    const cell = cutTarget(event)
    if (!cell) return
    event.preventDefault()
    event.stopPropagation()
    if (event.detail > 1) return
    const span = list.find((item) => item.scene.id === cell.dataset.scene)
    if (!span) return
    const bounds = cell.getBoundingClientRect()
    if (!bounds.width) return
    // A keyboard click cuts at the playhead. Pointer clicks measure the whole scene cell.
    const seconds = event.detail === 0
      ? time - span.start
      : ((event.clientX - bounds.left) / bounds.width) * span.length
    const offset = Math.round(seconds * FPS) / FPS
    if (offset < 1 / FPS || span.length - offset < 1 / FPS - 1e-7) return
    const rightId = uid()
    void editTimeline(async () => {
      await changeProject(
        (project) => splitScene(project, span.scene, (span.scene.seconds * offset) / span.length, rightId),
        'Разделена сцена',
        span.scene.name,
      )
      select(rightId)
      toast(tr('Сцена разделена'))
    })
  }
  function deleteSelected() {
    if (!current) return
    void editTimeline(async () => {
      let neighbor = ''
      await changeProject(
        (project) => {
          const index = project.scenes.findIndex((scene) => scene.id === current.id)
          if (index < 0) throw Error(tr('Сцена уже удалена.'))
          neighbor = (project.scenes[index + 1] || project.scenes[index - 1])?.id || ''
          return { ...project, scenes: project.scenes.toSpliced(index, 1) }
        },
        'Удалена сцена',
        current.name,
      )
      if (neighbor) select(neighbor)
      else {
        seek(0)
        setRazor(false)
      }
      toast(tr('Сцена удалена'))
    })
  }
  const [chosen, setChosen] = useState<TimelineMode | null>(() => {
    try {
      const v = localStorage.getItem('kontrplan.timeline.mode.' + p.id)
      return v === 'shots' || v === 'time' ? v : null
    } catch {
      return null
    }
  })
  const mode = chosen || (list.length >= 8 && list.some((sp) => sp.length < 1) ? 'shots' : 'time')
  const [target, setTarget] = useState<number | 'fit' | null>(null)
  const [size, setSize] = useState({ left: 0, viewport: 0, label: 150 })
  const detachedRef = useRef(false),
    commandedLeft = useRef(0)
  const [detached, setDetached] = useState(false)
  function followPlayback(follow: boolean) {
    detachedRef.current = !follow
    setDetached(!follow)
  }
  const view = Math.max(80, size.viewport - size.label),
    units = mode === 'time' ? total : list.length
  const range = scaleRange(mode, units || 1, view)
  const scale = clamp(target === 'fit' ? range.low : (target ?? range.start), range.low, range.high)
  const reorder = useSceneReorder({ list, total, mode, scale, time, playing, seek })
  const extent = Math.max(view, units * scale)
  const position = timeUnit(list, total, time, mode) * scale
  const pending = useRef<{ time: number; fraction: number } | null>(null)
  const measure = () => {
    const el = scroll.current
    if (!el) return
    const label = el.querySelector<HTMLElement>('.ruler-label')?.offsetWidth || 150
    const next = { left: el.scrollLeft, viewport: el.clientWidth, label }
    setSize((old) =>
      old.left === next.left && old.viewport === next.viewport && old.label === next.label
        ? old
        : next,
    )
  }
  useLayoutEffect(() => {
    const el = scroll.current
    if (!el) return
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(el)
    const label = el.querySelector('.ruler-label')
    if (label) observer.observe(label)
    return () => observer.disconnect()
  }, [])
  function pan(x: number) {
    if (scroll.current) {
      scroll.current.scrollLeft = clamp(x, 0, Math.max(0, extent - view))
      commandedLeft.current = scroll.current.scrollLeft
      measure()
    }
  }
  const scrub = usePlayheadDrag({
    scroll,
    list,
    total,
    mode,
    scale,
    position,
    time,
    playing,
    seek,
    pan,
    disabled: !!panel || total <= 0,
  })
  const headStyle = { left: clamp(position, 0.75, extent - 0.75) }
  function manualPan(x: number) {
    followPlayback(false)
    pan(x)
  }
  function reveal() {
    followPlayback(true)
    pan(position - view * 0.28)
  }
  function anchor() {
    const left = scroll.current?.scrollLeft || 0
    const x = position >= left && position <= left + view ? position - left : view / 2
    return { time: unitTime(list, total, (left + x) / scale, mode), fraction: x / view }
  }
  function zoomTo(n: number, at = anchor()) {
    const next = clamp(n, range.low, range.high)
    if (next === scale) {
      pan(timeUnit(list, total, at.time, mode) * scale - at.fraction * view)
      return
    }
    pending.current = at
    setTarget(next)
  }
  function switchMode(v: TimelineMode) {
    if (v === mode) return
    pending.current = { time, fraction: 0.22 }
    setTarget(null)
    setChosen(v)
    try {
      localStorage.setItem('kontrplan.timeline.mode.' + p.id, v)
    } catch {}
  }
  function fit() {
    pending.current = { time: 0, fraction: 0 }
    setChosen('time')
    setTarget('fit')
    try {
      localStorage.setItem('kontrplan.timeline.mode.' + p.id, 'time')
    } catch {}
    pan(0)
  }
  function focusShot() {
    const sp = list.find((v) => v.scene.id === current?.id) || list[0]
    if (!sp) return
    const bounds = scaleRange('time', total || 1, view)
    const next = clamp((view * 0.8) / sp.length, bounds.low, bounds.high)
    pending.current = { time: sp.start + sp.length / 2, fraction: 0.5 }
    setChosen('time')
    setTarget(next)
    if (mode === 'time' && next === scale) {
      pan(fitAt(sp.start, sp.length, total, view, next))
      pending.current = null
    }
    try {
      localStorage.setItem('kontrplan.timeline.mode.' + p.id, 'time')
    } catch {}
  }
  useLayoutEffect(() => {
    if (pending.current && scroll.current) {
      const at = pending.current
      pending.current = null
      pan(timeUnit(list, total, at.time, mode) * scale - at.fraction * view)
    }
  }, [scale, mode, view, total, list, extent])
  const lastTime = useRef<number | null>(null)
  useLayoutEffect(() => {
    if (playing || scrub.scrubbing) followPlayback(true)
  }, [playing, scrub.scrubbing])
  useLayoutEffect(() => {
    if (!size.viewport || time === lastTime.current || !scroll.current) return
    lastTime.current = time
    if (scrub.drag.current || (playing && detachedRef.current)) return
    const left = scroll.current.scrollLeft
    if (playing && Math.abs(left - commandedLeft.current) > 1) {
      followPlayback(false)
      commandedLeft.current = left
      return
    }
    if (position < left - 0.75 || position > left + view + (playing ? -2 : 0.75))
      pan(position - view * (playing ? 0.12 : 0.28))
  }, [time, playing, position, view, size.viewport])
  const wheelAction = useRef<(e: WheelEvent) => void>(() => {})
  wheelAction.current = (e) => {
    const el = scroll.current
    if (!el || panel || !list.length || e.altKey) return
    const factor = e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? view : 1
    e.preventDefault()
    if (scrub.drag.current) return
    if (e.shiftKey || (!e.ctrlKey && !e.metaKey && Math.abs(e.deltaX) > Math.abs(e.deltaY))) {
      manualPan(el.scrollLeft + (e.deltaX || e.deltaY) * factor)
      return
    }
    if (!e.deltaY) return
    if (playing) followPlayback(false)
    const x = clamp(e.clientX - el.getBoundingClientRect().left - size.label, 0, view)
    zoomTo(scale * Math.exp(clamp(-e.deltaY * factor * 0.003, -1.5, 1.5)), {
      time: unitTime(list, total, (el.scrollLeft + x) / scale, mode),
      fraction: x / view,
    })
  }
  useEffect(() => {
    const el = section.current
    const wheel = (e: WheelEvent) => wheelAction.current(e)
    el?.addEventListener('wheel', wheel, { passive: false })
    return () => el?.removeEventListener('wheel', wheel)
  }, [])
  useEffect(() => {
    if (panel) return
    const keys = (e: KeyboardEvent) => {
      if (
        e.defaultPrevented ||
        e.isComposing ||
        e.ctrlKey ||
        e.metaKey ||
        e.altKey ||
        (e.target instanceof Element &&
          e.target.closest('input,select,textarea,[contenteditable],dialog'))
      )
        return
      if (
        !section.current?.contains(document.activeElement) &&
        document.activeElement !== document.body
      )
        return
      if (canEdit && !e.repeat && !e.shiftKey && e.key === 'Delete') deleteSelected()
      else if (canEdit && !e.repeat && !e.shiftKey && e.code === 'KeyC') toggleRazor()
      else if (razorActive && (e.key === 'Escape' || (!e.shiftKey && e.code === 'KeyV'))) setRazor(false)
      else if (e.key === '+' || e.key === '=') zoomTo(scale * 1.6)
      else if (e.key === '-') zoomTo(scale / 1.6)
      else if ((e.code === 'KeyZ' || e.key.toLowerCase() === 'z') && e.shiftKey) fit()
      else if (e.code === 'KeyF' || e.key.toLowerCase() === 'f') focusShot()
      else return
      e.preventDefault()
    }
    window.addEventListener('keydown', keys)
    return () => {
      window.removeEventListener('keydown', keys)
    }
  })
  const windowed = useMemo(() => {
    if (list.length <= 80) return { list, before: 0, after: 0 }
    const padding = Math.max(600, view),
      lo = Math.max(0, (size.left - padding) / scale),
      hi = (size.left + view + padding) / scale
    const first = clamp(
      Math.floor(timeUnit(list, total, unitTime(list, total, lo, mode), 'shots')),
      0,
      Math.max(0, list.length - 1),
    )
    const last = clamp(
      Math.floor(timeUnit(list, total, unitTime(list, total, hi, mode), 'shots')) + 1,
      first + 1,
      list.length,
    )
    const visible = list.slice(first, last)
    const begin = visible[0],
      end = visible.at(-1)
    return {
      list: visible,
      before: begin ? (mode === 'shots' ? begin.index : begin.start) * scale : 0,
      after: end
        ? Math.max(0, (units - (mode === 'shots' ? end.index + 1 : end.start + end.length)) * scale)
        : 0,
    }
  }, [list, total, size.left, view, scale, mode, units])
  const step =
    mode === 'time'
      ? tickStep(scale, size.viewport < 560 ? 76 : 108)
      : Math.max(1, Math.ceil(76 / scale))
  const firstTick = Math.max(0, Math.floor(size.left / scale / step) - 1)
  const lastTick = Math.min(
    Math.floor(units / step),
    Math.ceil((size.left + view) / scale / step) + 1,
  )
  const ticks = Array.from(
    { length: Math.max(0, lastTick - firstTick + 1) },
    (_, i) => (firstTick + i) * step,
  )
  const legend = (u: number) => {
    const sec = unitTime(list, total, u, mode)
    return mode === 'shots' || step < 1
      ? timecode(sec).slice(total >= 3600 ? 0 : 3)
      : total >= 3600
        ? timecode(sec).slice(0, 8)
        : shortTime(sec)
  }
  const [collapsed, setCollapsed] = useState<string[]>(() => {
    try { return (localStorage.getItem('kontrplan.tracks') ?? '').split(',').filter(Boolean) } catch { return [] }
  })
  const slider =
    range.high > range.low
      ? (100 * Math.log(scale / range.low)) / Math.log(range.high / range.low)
      : 0
  return (
    <section className="timeline" data-folded={referencePlacement ? '' : collapsed.join(' ')} aria-label={tr('Таймлайн монтажа')} tabIndex={-1} ref={section}>
      <header className="timeline-head">
        <select
          className="timeline-view-mode"
          aria-label={tr('Вид таймлайна')}
          title={mode === 'shots' ? tr('Равная ширина карточек, точные таймкоды на линейке') : tr('Ширина клипов пропорциональна длительности')}
          value={mode}
          onChange={(event) => switchMode(event.currentTarget.value as TimelineMode)}
        >
          <option value="shots">{tr('По планам')}</option>
          <option value="time">{tr('По времени')}</option>
        </select>
        {viewControls}
        <div className="track-folds" aria-label={tr('Группы дорожек')}>
          {['Изображение', 'Звук', 'Постановка'].map((label) => <button type="button" key={label}
            title={(collapsed.includes(label) ? tr('Показать ') : tr('Свернуть ')) + tr(label)} aria-pressed={!collapsed.includes(label)}
            onClick={() => {
              const next = collapsed.includes(label) ? collapsed.filter((item) => item !== label) : [...collapsed, label]
              setCollapsed(next)
              try { localStorage.setItem('kontrplan.tracks', next.join(',')) } catch { /* Only this session. */ }
            }}>{tr(label)}</button>)}
        </div>
        {!manualOnly && <WorkModeSelect className="timeline-work-mode" value={p.workMode} disabled={savingMode}
          reshoot={!!p.reshoot} onReshoot={() => void switchWorkMode('photo-prompt', true)}
          onChange={(value) => void switchWorkMode(value)} />}
        <div className="timeline-tools">
          {!manualOnly && <div className="batch-tools">
            {p.mode === 'adapt' && p.reshoot && (
              <Button icon={Route} disabled={!list.some(({ scene }) => scene.source)}
                onClick={() => open({ kind: 'continuity' })} aria-label={tr('Маршрут и персонажи')}
                title={tr('Сохранять маршрут и персонажей при пересъёмке')}>
                <span>{tr('Маршрут и персонажи')}</span>
              </Button>
            )}
            <Button
              icon={Mic}
              disabled={!list.length}
              onClick={() => open({ kind: 'batchVoice' })}
              aria-label={tr('Всё аудио')}
              title={tr('Реплики и атмосфера для таймлайна')}
            >
              <span>{tr('Всё аудио')}</span>
            </Button>
            <Button
              icon={Images}
              disabled={!list.length}
              onClick={() => open({ kind: 'batchImages' })}
              aria-label={tr('Кадры для таймлайна')}
              title={tr('Ключевые кадры для всего таймлайна')}
            >
              <span>{tr('Все кадры')}</span>
            </Button>
            <Button
              icon={Video}
              disabled={!list.length}
              onClick={() => open({ kind: 'batchVideos' })}
              aria-label={tr('Видео для таймлайна')}
              title={tr('Выбрать видеомодель и подготовить сцены таймлайна')}
            >
              <span>{tr('Все видео')}</span>
            </Button>
            <Button icon={Square} className="danger" disabled={!activeJobs.length}
              aria-label={tr('Остановить задания')} aria-haspopup="dialog" onClick={() => setStopOpen(true)}>
              <span>{tr('Остановить')}</span>
            </Button>
          </div>}
          <IconButton
            icon={Slice}
            label={tr('Лезвие (C)')}
            active={razorActive}
            aria-pressed={razorActive}
            aria-keyshortcuts="C"
            disabled={!canEdit}
            onClick={toggleRazor}
          />
          <div className="zoom-control">
            <IconButton
              icon={ZoomOut}
              label={tr('Уменьшить масштаб')}
              disabled={scale <= range.low + 0.001}
              onClick={() => zoomTo(scale / 1.6)}
            />
            <input
              aria-label={tr('Масштаб таймлайна')}
              type="range"
              min={0}
              max={100}
              step={0.25}
              value={slider}
              onChange={(e) =>
                zoomTo(range.low * Math.pow(range.high / range.low, +e.target.value / 100))
              }
            />
            <IconButton
              icon={ZoomIn}
              label={tr('Увеличить масштаб')}
              disabled={scale >= range.high - 0.001}
              onClick={() => zoomTo(scale * 1.6)}
            />
            <IconButton
              icon={ScanSearch}
              label={tr('Приблизить выбранную сцену (F)')}
              disabled={!list.length}
              onClick={focusShot}
            />
            <IconButton
              icon={Focus}
              label={tr('Вписать весь фильм (Shift+Z)')}
              disabled={!list.length}
              onClick={fit}
            />
          </div>
          <Button icon={Plus} onClick={() => open({ kind: 'add' })}>
            {tr('Сцена')}
          </Button>
        </div>
      </header>
      {referencePlacement && <TimelineReferencePicker scene={placementScene || undefined} frame={referencePlacement.frame}
        choose={chooseReferenceKey} cancel={returnToReferences} busy={assigning} />}
      {list.length > 0 && (
        <Overview
          list={list}
          mode={mode}
          total={units}
          viewport={view}
          extent={extent}
          left={size.left}
          active={current?.id}
          progress={position / extent}
          detached={detached}
          reveal={reveal}
          pan={manualPan}
        />
      )}
      <div
        id="montage-scroll"
        ref={scroll}
        className="timeline-scroll"
        onPointerDownCapture={(e) => {
          const el = e.currentTarget
          if (e.clientY >= el.getBoundingClientRect().top + el.clientHeight) followPlayback(false)
        }}
        onScroll={(e) => {
          const left = e.currentTarget.scrollLeft
          if (Math.abs(left - commandedLeft.current) > 1) {
            followPlayback(false)
            commandedLeft.current = left
          }
          measure()
        }}
      >
        <div
          className={'timeline-inner' + (scrub.scrubbing ? ' scrubbing' : '') + (reorder.preview ? ' scene-reordering' : '') + (razorActive ? ' razor-mode' : '')}
          style={{ width: size.label + extent }}
          onClickCapture={cutAtPointer}
          onDoubleClickCapture={(e) => {
            if (razorActive && cutTarget(e)) e.stopPropagation()
          }}
          onPointerDownCapture={razorActive ? undefined : reorder.prepare}
          onDragStart={reorder.start}
          onDragOver={reorder.over}
          onDragLeave={reorder.leave}
          onDrop={reorder.drop}
          onDragEnd={reorder.stop}
        >
          <span className="scene-drag-image" aria-hidden="true" ref={reorder.dragImage} />
          <div className="tr ruler-row">
            <div className="track-label ruler-label">
              <Glyph icon={ScanLine} size={14} />
              {tr('24 кадр/с')}
            </div>
            <div
              ref={scrub.axis}
              className="ruler"
              style={
                total
                  ? {
                      backgroundSize: Math.max(2, (scale * step) / 4) + 'px 5px',
                    }
                  : undefined
              }
              role="slider"
              aria-orientation="horizontal"
              aria-label={tr('Позиция на таймлайне')}
              aria-valuemin={0}
              aria-valuemax={total}
              aria-valuenow={Math.round(time * 100) / 100}
              aria-valuetext={timecode(time)}
              tabIndex={0}
              onPointerDown={scrub.down}
              onPointerMove={scrub.move}
              onPointerUp={scrub.up}
              onPointerCancel={scrub.cancel}
              onLostPointerCapture={scrub.cancel}
              onKeyDown={(e) => {
                if (e.shiftKey || e.altKey || e.ctrlKey || e.metaKey) return
                const keys: Record<string, number> = {
                  ArrowLeft: time - 1 / 24,
                  ArrowRight: time + 1 / 24,
                  Home: 0,
                  End: total,
                }
                if (e.key in keys) {
                  e.preventDefault()
                  e.stopPropagation()
                  seek(keys[e.key])
                }
              }}
            >
              {ticks.map((t) => (
                <span
                  key={t}
                  className={
                    t === 0 || mode === 'shots'
                      ? 'first'
                      : Math.abs(t - units) < 0.001
                        ? 'last'
                        : ''
                  }
                  style={{ left: t * scale }}
                >
                  {legend(t)}
                </span>
              ))}
              {total > 0 && (
                <i
                  className="playhead-grip"
                  data-playhead=""
                  aria-hidden="true"
                  style={headStyle}
                />
              )}
              {scrub.scrubbing && (
                <output
                  className="scrub-time"
                  aria-hidden="true"
                  style={{ left: clamp(position + 12, size.left + 2, size.left + view - 84) }}
                >
                  {timecode(time)}
                </output>
              )}
            </div>
          </div>
          <Tracks
            {...windowed}
            orderPreview={reorder.preview}
            chooseReferenceKey={referencePlacement ? chooseReferenceKey : undefined}
            assigning={assigning}
            razor={razorActive}
            mode={mode}
            scale={scale}
            onSelect={select}
            trackMutes={trackMutes}
          />
          {total > 0 && (
            <div className="playhead-layer" aria-hidden="true">
              <div
                className="playhead"
                data-playhead=""
                style={headStyle}
                onPointerDown={scrub.down}
              />
            </div>
          )}
        </div>
      </div>
      {stopOpen && <StopJobsDialog jobs={activeJobs} chooseGroup close={() => setStopOpen(false)} />}
    </section>
  )
}
