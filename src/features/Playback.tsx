import { tr } from '../i18n.ts'
import { useLayoutEffect, useMemo, useRef, useState, type RefObject } from 'react'
import { Download, Expand, Film, Frame, Maximize2, Minimize2, Pencil, Route, Sparkles } from 'lucide-react'
import {
  previewTake,
  audioLaneMuted,
  audioLanes,
  clipTime,
  currentFrame,
  FPS,
  nativeSoundTake,
  resultFrameAt,
  resultFrames,
  takeVersion,
  timecode,
  usesSceneMix,
  type Basis,
  type AudioLane,
  type Clip,
  type Scene,
  type Track,
  type Span,
} from '../model'
import { downloadMedia, useMedia } from '../storage'
import { useStudio } from '../session'
import { Button, Empty, IconButton, Picture } from '../components/UI'
import { GenerationMark } from '../components/GenerationStatus'
import { generationLabel } from '../generationActivity'
import { sceneEffects, transitionLayers } from '../transitions'

export type MonitorSound = { media: HTMLAudioElement; sceneId: string; start: number }
type SoundClock = RefObject<MonitorSound | null>

function sync(el: HTMLMediaElement, at: number, rate: number, playing: boolean, cut = false, drift = 0.08) {
  const running = playing && rate >= 0.0625 && rate <= 16
  if (!running && !el.paused) el.pause()
  if (el.readyState < 1) return
  const t = Math.max(
    0,
    Math.min(at, Number.isFinite(el.duration) ? Math.max(0, el.duration - 0.0005) : at),
  )
  // The timeline updates in steps while the media clock runs continuously.
  const tolerance = running && !el.paused && !cut ? drift * rate : 0.000001
  if (Math.abs(el.currentTime - t) > tolerance) el.currentTime = t
  if (!running) return
  if (el.playbackRate !== rate) el.playbackRate = rate
  if (el.paused) void el.play().catch(() => {})
}
function VideoView({
  clip,
  sceneId,
  fraction,
  length,
  playing,
  label,
  clock,
}: {
  clip: Pick<Clip, 'url' | 'start' | 'duration'> & { poster?: string }
  sceneId: string
  fraction: number
  length: number
  playing: boolean
  label: string
  clock?: SoundClock
}) {
  const ref = useRef<HTMLVideoElement>(null),
    url = useMedia(clip.url),
    poster = useMedia(clip.poster)
  const lastRange = useRef({ sceneId, start: clip.start, duration: clip.duration })
  function align() {
    const el = ref.current
    if (!el || el.readyState < 1) return
    const { start, duration } = clip
    const previous = lastRange.current
    const changed = previous.sceneId !== sceneId || previous.start !== start
    // Adjacent shots of the same file can play through the cut without a seek.
    const cut = changed && Math.abs(start - (previous.start + previous.duration)) > 0.001
    if (changed || previous.duration !== duration) lastRange.current = { sceneId, start, duration }
    const sound = clock?.current
    const audioTime = playing && sound?.sceneId === sceneId && !sound.media.paused &&
      !sound.media.seeking && sound.media.readyState >= 3 ? sound.media.currentTime - sound.start : undefined
    // Use the audible clock after it has caught up with a seek or a cut.
    if (audioTime !== undefined && Math.abs(audioTime - fraction * length) < 0.2) {
      sync(el, clipTime(clip, audioTime / length), duration / length, playing, cut, 0.5 / FPS)
    } else {
      sync(el, clipTime(clip, fraction), duration / length, playing, cut)
    }
  }
  useLayoutEffect(align, [url, sceneId, clip.start, clip.duration, length, playing, fraction, clock])
  return url ? (
    <video
      ref={ref}
      src={url}
      poster={poster || undefined}
      preload="auto"
      muted
      playsInline
      onLoadedMetadata={align}
      onLoadedData={align}
      aria-label={label}
    />
  ) : (
    <Picture asset={clip.poster} alt={label} />
  )
}
export function sceneAudioUrl(projectId: string, sceneId: string, basis: Basis, solo?: Track, lane?: AudioLane) {
  const params = new URLSearchParams({ basis })
  if (solo) params.set('solo', solo)
  if (lane) params.set('group', lane)
  return (
    '/api/projects/' +
    encodeURIComponent(projectId) +
    '/scenes/' +
    encodeURIComponent(sceneId) +
    '/audio?' +
    params
  )
}

export function soundtrackUrl(project: { id: string; updatedAt?: number }, basis: Basis = 'result', lane?: AudioLane) {
  const params = new URLSearchParams({ basis, v: String(project.updatedAt || 0) })
  if (lane) params.set('group', lane)
  return '/api/projects/' + encodeURIComponent(project.id) + '/audio?' + params
}

function PreviewAudio({ src, at, playing, clock, sceneId, start = 0 }: {
  src: string; at: number; playing: boolean; clock?: SoundClock; sceneId: string; start?: number
}) {
  const ref = useRef<HTMLAudioElement>(null)
  function align() {
    if (ref.current) sync(ref.current, at, 1, playing)
  }
  useLayoutEffect(align, [at, playing, src])
  useLayoutEffect(() => {
    const media = ref.current
    if (!clock || !media) return
    clock.current = { media, sceneId, start }
    return () => { clock.current = null }
  }, [clock, sceneId, start, src])
  useLayoutEffect(() => {
    const el = ref.current
    return () => el?.pause()
  }, [])
  return <audio ref={ref} src={src} preload="auto" onLoadedMetadata={align} onCanPlay={align} />
}

export function SceneSound({
  list,
  index,
  fraction,
  playing,
  basis,
  motion = false,
  clock,
}: {
  list: Span[]
  index: number
  fraction: number
  playing: boolean
  basis: Basis
  motion?: boolean
  clock?: SoundClock
}) {
  const { p, w } = useStudio()
  const sourceMuted = !!p.audioMuted?.source
  const muteState = [sourceMuted, ...audioLanes.map((lane) => audioLaneMuted(p.audioMuted, lane))].map(Number).join('')
  const filmCuts = useMemo(() => {
    const continuous = p.finish?.ambience || p.finish?.normalize || p.musicBed || (list.length > 1 && w.jobs.some(
      (job) => job.projectId === p.id && job.status === 'done' && job.spec.audioRole === 'design',
    ))
    if (!continuous || list.some((cut) => cut.pendingVideoId)) return
    let frames = 0
    return list.map((cut) => {
      const start = frames
      frames += Math.max(1, Math.round(cut.length * 24))
      return { start, frames: frames - start }
    })
  }, [list, p.id, p.finish, p.musicBed, w.jobs])
  // Keep the next cuts buffered, including shots shorter than an audio request.
  const clips = useMemo(
    () =>
      list.slice(index, index + 3).map(({ scene, length, pendingVideoId }) => {
        const take = previewTake(scene)
        const version = JSON.stringify([
          muteState,
          scene.mix,
          scene.folderSounds,
          scene.audioLanes,
          scene.acoustics, scene.effectsShift, scene.voiceShift, p.finish,
          scene.muteTake,
          scene.source,
          take?.url,
          take?.start,
          take?.duration,
          take?.hasAudio,
          take?.syncedVoice,
          scene.voiceover?.track,
          nativeSoundTake(scene, take),
          length,
          basis,
          motion,
          pendingVideoId,
        ])
        return {
          length,
          sceneId: scene.id,
          key: scene.id + version,
          // Give the browser a distinct resource when the saved track mutes change.
          url: sceneAudioUrl(p.id, scene.id, basis) + '&v=' + (p.updatedAt || 0) + '&mute=' + muteState + Number(!!scene.muteTake) +
            (motion ? '&motion=true' : '') +
            (scene.audioReset ? '&reset=' + scene.audioReset : '') +
            (pendingVideoId ? '&pending=' + encodeURIComponent(pendingVideoId) : ''),
        }
      }),
    [list, index, muteState, p.id, p.updatedAt, p.finish, basis, motion],
  )
  if (filmCuts?.[index]) {
    const cut = filmCuts[index]
    const src = soundtrackUrl(p, basis) + (motion ? '&motion=true' : '')
    return <PreviewAudio src={src} at={(cut.start + cut.frames * fraction) / 24} playing={playing}
      clock={clock} sceneId={list[index].scene.id} start={cut.start / 24} />
  }
  return clips.map((clip, i) => (
    <PreviewAudio
      key={clip.key}
      src={clip.url}
      clock={i === 0 ? clock : undefined}
      sceneId={clip.sceneId}
      at={i === 0 ? fraction * clip.length : 0}
      playing={i === 0 && playing}
    />
  ))
}
type MonitorPlayback = { scene?: Scene; fraction: number; length: number; playing: boolean; clock?: SoundClock }

export function OutlineMonitor({ scene, fraction, length, playing, clock, expanded, onExpand }:
  MonitorPlayback & { expanded: boolean; onExpand: () => void }) {
  const { jump, open } = useStudio()
  const clip = scene?.motionGuide?.outline
  const expandLabel = expanded ? tr('Вернуться к трём мониторам') : tr('Развернуть контуры')
  return (
    <section className="monitor outline" aria-label={tr('Монитор «Контуры»')}>
      <div className="monitor-head">
        <i className="indicator" />
        <strong>{tr('Контуры')}</strong>
        <IconButton label={expandLabel} icon={expanded ? Minimize2 : Maximize2} onClick={onExpand} />
      </div>
      <div className="screen">
        {scene && clip?.url ? (
          <button className="screen-image" title={expandLabel} onClick={onExpand}>
            <VideoView clip={clip} sceneId={scene.id} label={tr('Контуры')} {...{ fraction, length, playing, clock }} />
          </button>
        ) : (
          <Empty icon={Route} title={tr('У плана пока нет контуров')}>
            {scene && <Button onClick={() => {
              jump(scene.id, fraction)
              open({ kind: 'motion', scope: 'scene' })
            }}>{tr('Открыть схему')}</Button>}
          </Empty>
        )}
      </div>
    </section>
  )
}

export function Monitor({
  side,
  scene,
  fraction,
  length,
  playing,
  clock,
}: MonitorPlayback & { side: Basis }) {
  const { open, jump, p, generationJobs, manualOnly } = useStudio(),
    result = side === 'result',
    take = scene && previewTake(scene),
    clip = result ? take : scene?.source
  const frames = useMemo(
    () => (result && scene && !clip ? resultFrames(scene) : []),
    [result, scene, clip],
  )
  const still = scene && (result ? resultFrameAt(frames, fraction) : currentFrame(scene, fraction)),
    title = result ? tr('Результат') : tr('Исходник')
  const job = result && scene ? generationJobs.get(scene.id)?.video : undefined
  const ratio = p.aspectRatio === '9:16' ? 9 / 16 : 16 / 9
  const count = Math.max(1, Math.round(length * 24))
  const frame = Math.min(count - 1, Math.floor(fraction * count))
  const index = result && scene ? p.scenes.indexOf(scene) : -1
  const fx = index >= 0 ? sceneEffects(p, index, count) : undefined
  const incoming = fx?.entry && fx.start > 0 && frame < fx.start ?
    transitionLayers(fx.entry.type, frame / fx.start, !!scene?.transitionStart) : undefined
  const outgoing = fx?.exit && fx.end > 0 && frame >= count - 1 - fx.end ?
    transitionLayers(fx.exit.type, (frame - count + 1 + fx.end) / fx.end, !!scene?.transitionEnd) : undefined
  const previous = incoming && !scene?.transitionStart && index > 0 ? p.scenes[index - 1] : undefined
  const lastClip = previous && previewTake(previous)
  const opacity = fx ? Math.min(1, fx.legacyIn && fx.start ? frame / fx.start : 1,
    fx.legacyOut && fx.end ? (count - 1 - frame) / fx.end : 1) : 1
  function showMonitor() {
    if (!scene) return
    jump(scene.id, fraction, side)
    open({ kind: 'monitor', side })
  }
  return (
    <section className={'monitor ' + side} aria-label={tr('Монитор «') + title + '»'}>
      <div className="monitor-head">
        <i className="indicator" />
        <strong>{title}</strong>
        <span className="head-dot">·</span>
        {result && scene && (job || scene.takes.length > 0) ? (
          <button
            className="monitor-info version-link"
            title={job ? tr('Ход генерации видео') : tr('Открыть версии сцены')}
            onClick={() => open({ kind: 'ready', jobId: job?.id })}
          >
            {job
              ? generationLabel(job)
              : take
                ? (take.id === scene.takeId ? tr('Версия ') : tr('Предпросмотр версии ')) + takeVersion(scene, take) +
                  (scene.takeLocked && scene.takeId === take.id ? tr(' · Утверждён') : '')
                : tr('Выбрать версию')}
          </button>
        ) : (
          <span className="monitor-info">
            {result
              ? still
                ? tr('Предпросмотр по кадрам')
                : tr('Нет клипа')
              : p.id === 'last-train'
                ? tr('Аниме')
                : scene?.source
                  ? tr('Видео')
                  : tr('Раскадровка')}
          </span>
        )}
        <IconButton
          label={tr('Развернуть ') + title.toLowerCase()}
          icon={Maximize2}
          disabled={!clip && !still}
          onClick={showMonitor}
        />
      </div>
      <div className={'screen' + (result ? ' result-screen' : '')}>
        <div className={result && (clip || still) ? 'film-aperture' : 'source-aperture'} style={result && (clip || still) ? {
          width: `min(100cqw, ${ratio * 100}cqh)`, aspectRatio: ratio, background: (incoming || outgoing)?.background || 'black',
        } : undefined}>
        {incoming && !scene?.transitionStart && <div className="transition-layer" aria-hidden="true" style={incoming.from}>
          {previous && (lastClip ? <VideoView clip={lastClip} sceneId={previous.id} label={tr('Предыдущая сцена')}
            fraction={Math.max(0, 1 - 1 / (24 * lastClip.duration))} length={lastClip.duration} playing={false} /> :
            <Picture asset={resultFrameAt(resultFrames(previous), 1)} alt="" />)}
        </div>}
        {clip || still ? (
          <button
            className="screen-image"
            style={result ? { opacity, ...(incoming?.to || outgoing?.from) } : undefined}
            onClick={showMonitor}
            title={tr('Открыть для просмотра · ') + title}
          >
            {clip && scene ? (
              <VideoView
                key={clip.url}
                {...{ clip, sceneId: scene.id, fraction, length, playing, clock, label: title }}
              />
            ) : (
              <Picture asset={still} alt={result ? tr('Кадр результата') : tr('Исходный кадр')} />
            )}
          </button>
        ) : job ? (
          <button
            className="monitor-generation"
            onClick={() => open({ kind: 'ready', jobId: job.id })}
          >
            <GenerationMark job={job} /> {generationLabel(job)}
          </button>
        ) : (
          <Empty
            icon={result ? Film : Frame}
            title={result ? tr('Видео ещё не собрано') : tr('Добавьте исходный материал')}
          >
            {scene && (!result || !manualOnly) && (
              <Button
                icon={result ? Sparkles : Pencil}
                onClick={() => {
                  jump(scene.id, fraction, side)
                  open(result ? { kind: 'generate' } : { kind: 'sketch', slot: fraction > 0.5 ? 'last' : 'first' })
                }}
              >
                {result ? tr('Подготовить генерацию') : tr('Нарисовать эскиз')}
              </Button>
            )}
          </Empty>
        )}
        {outgoing && <div aria-hidden="true" className="transition-layer transition-cover"
          style={{ ...outgoing.to, ...(scene?.transitionEnd && { background: outgoing.background }) }} />}
        </div>
      </div>
    </section>
  )
}
export function FullMonitor({ side }: { side: Basis }) {
  const { p, s, point, open } = useStudio(),
    take = s && previewTake(s),
    clip = side === 'source' ? s?.source : take,
    url = useMedia(clip?.url),
    poster = useMedia(clip?.poster)
  const box = useRef<HTMLDivElement>(null),
    video = useRef<HTMLVideoElement>(null)
  const still =
    s && !url
      ? side === 'source'
        ? currentFrame(s, point.fraction)
        : resultFrameAt(resultFrames(s), point.fraction)
      : ''
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const hasEdgeEffect = [s?.transitionStart, s?.transitionEnd].some((effect) => effect && effect.type !== 'cut')
  const movie = side === 'result' && s && (p.finish || p.musicBed || usesSceneMix(s, take) || hasEdgeEffect) &&
    (clip || s.source || still) ? '/api/projects/' + encodeURIComponent(p.id) + '/scenes/' + encodeURIComponent(s.id) +
      '/preview-film?v=' + (p.updatedAt || 0) : undefined
  async function savePhoto() {
    if (!s || !still || saving) return
    setSaving(true)
    setError('')
    try {
      const monitor = side === 'source' ? tr('Исходник') : tr('Результат')
      const at = timecode(point.fraction * s.seconds).replaceAll(':', '-')
      await downloadMedia(still, [s.name, monitor, at].join(' · '))
    } catch {
      setError(tr('Не удалось сохранить фото. Попробуйте ещё раз.'))
    } finally {
      setSaving(false)
    }
  }
  return (
    <>
      <div ref={box} className="full-media">
        {movie ? (
          <video src={movie} poster={poster || undefined} controls playsInline preload="metadata"
            aria-label={tr('Сцена со звуком из монтажа')} onLoadedMetadata={(e) => {
              e.currentTarget.currentTime = point.fraction * e.currentTarget.duration
            }} />
        ) : url && clip ? (
          <video
            ref={video}
            src={url}
            poster={poster || undefined}
            controls
            playsInline
            muted={audioLaneMuted(p.audioMuted, side === 'source' ? 'effects' : 'model') || (side === 'source' && !!p.audioMuted?.source)}
            onLoadedMetadata={(e) => {
              e.currentTarget.currentTime = clipTime(clip, point.fraction)
            }}
            onTimeUpdate={(e) => {
              const v = e.currentTarget
              if (v.currentTime >= clip.start + clip.duration - 0.02 && !v.paused) {
                v.pause()
                v.currentTime = clip.start
              } else if (v.currentTime < clip.start - 0.04) v.currentTime = clip.start
            }}
          />
        ) : (
          <Picture asset={still} alt={tr('Кадр сцены')} />
        )}
      </div>
      <div className="actions">
        {!clip && still && (
          <Button icon={Download} disabled={saving} onClick={savePhoto}>
            {tr('Сохранить фото')}
          </Button>
        )}
        <Button icon={Expand} onClick={() => void box.current?.requestFullscreen?.()}>
          {tr('Полный экран')}
        </Button>
        {side === 'result' && (
          <Button icon={Film} onClick={() => open({ kind: 'ready' })}>
            {tr('Версии сцены')}
          </Button>
        )}
      </div>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
    </>
  )
}
