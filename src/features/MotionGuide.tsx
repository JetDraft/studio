import { localized, systemMessage, tr } from '../i18n.ts'
import { useEffect, useRef, useState, type CSSProperties } from 'react'
import { Box, Play, Route } from 'lucide-react'
import { api, submitJobs, type Receipt } from '../api'
import { Button, Empty, Field, Glyph, Picture } from '../components/UI'
import { secondsText, type Project, type Scene } from '../model'
import type { MotionView, StagePlan, StagePlayer } from '../motionTypes'
import { useStudio } from '../session'
import { useMedia } from '../storage'

export const motionViews = localized({ outline: 'Контуры', clay: 'Серые объёмы' })

export function MotionSourceSelect({ scene, disabled }: { scene: Scene; disabled?: boolean }) {
  const { changeScene, toast } = useStudio()
  return (
    <Field label={tr('Источник движения')}>
      <select
        value={scene.motionSource || 'original'}
        disabled={disabled}
        onChange={(e) =>
          void changeScene(
            scene.id,
            { motionSource: e.target.value as Scene['motionSource'] },
            'Выбран источник движения',
          ).catch((err) => toast(String(err), true))
        }
      >
        <option value="original">{tr('Исходный видеореференс сцены')}</option>
        <option value="outline">{tr('Схема движения · контуры')}</option>
        <option value="clay">{tr('Схема движения · серые объёмы')}</option>
      </select>
    </Field>
  )
}

function StageInspection({ plan, aspect }: { plan: StagePlan; aspect: string }) {
  const ref = useRef<HTMLIFrameElement>(null)
  const [time, setTime] = useState(0)
  const [orbit, setOrbit] = useState(false)
  const [ready, setReady] = useState(false)
  const [error, setError] = useState('')
  function player() {
    return (ref.current?.contentWindow as (Window & { kontrplanStage?: StagePlayer }) | null)
      ?.kontrplanStage
  }
  return (
    <>
      <iframe
        ref={ref}
        className="motion-viewport"
        style={
          {
            aspectRatio: aspect.replace(':', '/'),
            '--stage-width': aspect === '9:16' ? '24.75vh' : '78.22vh',
          } as CSSProperties
        }
        src="/motion-stage.html"
        title={tr('Трёхмерная площадка')}
        onLoad={async () => {
          try {
            const engine = player()
            if (!engine) throw Error(tr('Движок 3D не загрузился.'))
            const portrait = aspect === '9:16'
            await engine.load(plan, portrait ? 480 : 854, portrait ? 854 : 480)
            setReady(true)
          } catch (e) {
            setError((e as Error).message)
          }
        }}
      />
      <div className="row-tools">
        <label>
          <input
            type="checkbox"
            checked={orbit}
            disabled={!ready}
            onChange={(e) => {
              player()?.orbit(e.target.checked)
              setOrbit(e.target.checked)
            }}
          />{' '}
          {tr('Осмотреть площадку')}
        </label>
        <input
          type="range"
          aria-label={tr('Позиция камеры в плане')}
          min="0"
          max="1"
          step=".001"
          value={time}
          disabled={!ready}
          onChange={(e) => {
            const t = Number(e.target.value)
            setTime(t)
            player()?.frame(t)
          }}
        />
      </div>
      {error && <p role="alert">{error}</p>}
    </>
  )
}

function ShotPlayer({
  project,
  scene,
  view,
  overlay,
}: {
  project: Project
  scene: Scene
  view: MotionView
  overlay: boolean
}) {
  const video = useRef<HTMLVideoElement>(null)
  const sound = useRef<HTMLAudioElement>(null)
  const [listen, setListen] = useState(true)
  const [audioError, setAudioError] = useState(false)
  const clip = scene.motionGuide?.[view]
  const src = useMedia(clip?.url)
  const start = clip?.start || 0
  const reference = scene.keys.first.image
  const audio =
    '/api/v1/projects/' +
    encodeURIComponent(project.id) +
    '/scenes/' +
    encodeURIComponent(scene.id) +
    '/audio?basis=source&motion=true'
  function sync(play = false) {
    const v = video.current,
      a = sound.current
    if (!v || !a) return
    const t = Math.max(0, v.currentTime - start)
    if (Math.abs(a.currentTime - t) > 0.085) a.currentTime = t
    if (play && listen)
      void a.play().catch((e: DOMException) => {
        if (e.name !== 'AbortError') setAudioError(true)
      })
  }
  return (
    <>
      <div className="motion-monitor">
        <video
          controls
          muted
          playsInline
          preload="metadata"
          ref={video}
          src={src}
          onLoadedMetadata={() => {
            if (video.current) video.current.currentTime = start
          }}
          onPlay={() => {
            const v = video.current
            if (v && clip && (v.currentTime < start || v.currentTime >= start + clip.duration))
              v.currentTime = start
            sync(true)
          }}
          onPlaying={() => sync(true)}
          onSeeked={() => {
            const v = video.current
            if (v && v.currentTime < start) v.currentTime = start
            sync(!v?.paused)
          }}
          onTimeUpdate={() => {
            const v = video.current
            if (v && clip && v.currentTime >= start + clip.duration) v.pause()
            sync()
          }}
          onPause={() => sound.current?.pause()}
          onWaiting={() => sound.current?.pause()}
          onEnded={() => sound.current?.pause()}
        />
        {overlay && reference && (
          <div className="motion-overlay">
            <Picture asset={reference} alt={tr('Начальный ключевой кадр')} />
          </div>
        )}
        <audio ref={sound} src={audio} preload="none" />
      </div>
      <label>
        <input
          type="checkbox"
          checked={listen}
          onChange={(event) => {
            setListen(event.target.checked)
            setAudioError(false)
            if (!event.target.checked) sound.current?.pause()
            else if (!video.current?.paused)
              void sound.current?.play().catch(() => setAudioError(true))
          }}
        />{' '}
        {tr('Слушать фонограмму')}
      </label>
      {audioError && <p role="status">{tr('Не удалось воспроизвести фонограмму плана.')}</p>}
    </>
  )
}

export function MotionGuidePanel({ scope }: { scope: 'project' | 'scene' }) {
  const { p, s, w, manualOnly, open, refresh, changeProject } = useStudio()
  const [selected, setSelected] = useState(s?.id || p.scenes[0]?.id)
  const [view, setView] = useState<MotionView>('outline')
  const [inspect, setInspect] = useState(false)
  const [overlay, setOverlay] = useState(false)
  const [note, setNote] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [movieId, setMovieId] = useState('')
  const [current, setCurrent] = useState<Record<string, boolean>>({})
  const active = w.jobs.find((j) => j.kind === 'motion' && j.projectId === p.id)
  const building = active && ['queued', 'running'].includes(active.status)
  const film = w.jobs.find((j) => j.id === movieId)
  const filmUrl = useMedia(film?.output)
  const filmPlayer = useRef<HTMLVideoElement>(null)
  useEffect(() => {
    if (filmUrl) filmPlayer.current?.scrollIntoView({ block: 'nearest' })
  }, [filmUrl])
  const scene = (scope === 'scene' ? s : p.scenes.find((x) => x.id === selected)) || p.scenes[0]
  const guide = scene?.motionGuide
  const stamp = JSON.stringify(
    p.scenes.map((x) => [x.id, x.revision, x.motionGuide?.sourceKey, x.bindings, x.mix.voice.url]),
  )
  useEffect(() => {
    const abort = new AbortController()
    api<{ scenes: Record<string, boolean> }>(
      'v1/projects/' + p.id + '/motion',
      undefined,
      undefined,
      abort.signal,
    )
      .then((res) => setCurrent(res.scenes))
      .catch((e) => {
        if (!abort.signal.aborted) setError(e.message)
      })
    return () => abort.abort()
  }, [p.id, p.updatedAt, p.aspectRatio, stamp])
  async function run(filmExport = false, all = false) {
    if (!scene) return
    setBusy(true)
    setError('')
    try {
      const body = filmExport
        ? { kind: 'export', projectId: p.id, exportFormat: 'mp4', motionView: view }
        : {
            kind: 'motion',
            projectId: p.id,
            sceneIds: all ? undefined : [scene.id],
            motionNote: note.trim() || undefined,
          }
      const plan = await api<{ token: string }>('v1/jobs/plan', body)
      const receipt: Receipt = await submitJobs({ ...body, planToken: plan.token })
      if (filmExport) setMovieId(receipt.ids[0])
      await refresh()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  if (!scene) return <Empty title={tr('Добавьте план в монтаж')} />
  const source = scene.motionSource || 'original'
  async function applySourceToFilm() {
    setBusy(true)
    setError('')
    try {
      await changeProject((project) => {
        if (
          source !== 'original' &&
          project.scenes.some((shot) => !shot.motionGuide || !current[shot.id])
        )
          throw Error(tr('Для каждого плана нужна актуальная схема движения.'))
        return {
          ...project,
          scenes: project.scenes.map((shot) =>
            (shot.motionSource || 'original') === source
              ? shot
              : { ...shot, motionSource: source, revision: shot.revision + 1 },
          ),
        }
      }, 'Выбран источник движения для всего фильма')
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="motion-panel">
      {scope === 'project' && (
        <Field label={tr('План')}>
          <select
            value={scene.id}
            onChange={(e) => {
              setSelected(e.target.value)
              setInspect(false)
              setOverlay(false)
              setMovieId('')
            }}
          >
            {p.scenes.map((x, i) => (
              <option key={x.id} value={x.id}>
                {i + 1}. {x.name}
              </option>
            ))}
          </select>
        </Field>
      )}
      <div className="row-tools motion-title">
        <strong>{scene.name}</strong>
        <span>{secondsText(scene.seconds)}</span>
      </div>
      {guide && (
        <>
          <div className="row-tools motion-views">
            {(Object.keys(motionViews) as MotionView[]).map((v) => (
              <button
                type="button"
                key={v}
                aria-pressed={!inspect && v === view}
                onClick={() => {
                  setInspect(false)
                  setView(v)
                  setMovieId('')
                }}
              >
                {motionViews[v]}
              </button>
            ))}
            {guide.plan && (
              <button
                type="button"
                aria-pressed={inspect}
                onClick={() => {
                  setInspect(!inspect)
                  setMovieId('')
                }}
              >
                <Glyph icon={Box} size={14} />{tr(' Площадка 3D')}
              </button>
            )}
          </div>
          {inspect && guide.plan ? (
            <StageInspection
              key={guide.sourceKey + guide.clay.url}
              plan={guide.plan}
              aspect={guide.aspect}
            />
          ) : (
            <ShotPlayer
              key={scene.id + guide[view].url}
              project={p}
              scene={scene}
              view={view}
              overlay={overlay}
            />
          )}
          {!inspect && scene.keys.first.image && (
            <label>
              <input
                type="checkbox"
                checked={overlay}
                onChange={(e) => setOverlay(e.target.checked)}
              />{' '}
              {tr('Наложить начальный кадр')}
            </label>
          )}
          {guide.plan && <p>{guide.plan.description}</p>}
          {current[scene.id] === false && (
            <p className="note" role="status">
              {tr('Входы плана изменились. Перестройте схему для генерации.')}
            </p>
          )}
          {p.workMode?.includes('video') && <MotionSourceSelect scene={scene} />}
          {scope === 'project' && p.workMode?.includes('video') && (
            <Button
              disabled={
                busy ||
                p.scenes.every((shot) => (shot.motionSource || 'original') === source) ||
                (source !== 'original' && !p.scenes.every((shot) => current[shot.id]))
              }
              onClick={() => void applySourceToFilm()}
            >
              {tr('Применить этот источник ко всему фильму')}
            </Button>
          )}
          {!p.workMode?.includes('video') && (
            <p className="note">
              {tr('Для передачи схемы в H3 выберите на таймлайне режим с видеореференсом.')}
            </p>
          )}
        </>
      )}
      {!manualOnly && (
        <section className="panel-section">
          <Field label={tr('Указания к постановке')}>
            <textarea
              rows={2}
              maxLength={2400}
              value={note}
              onChange={(e) => setNote(e.target.value)}
              placeholder={tr('Например, начать поворот после третьего стука')}
            />
          </Field>
          <div className="row-tools">
            <Button disabled={busy || !!building} onClick={() => void run()}>
              <Glyph icon={Route} size={15} />
              {guide ? tr('Перестроить план') : tr('Построить план')}
            </Button>
            {scope === 'project' && (
              <Button disabled={busy || !!building} onClick={() => void run(false, true)}>
                {tr('Построить весь фильм')}
              </Button>
            )}
          </div>
        </section>
      )}
      {building && <p role="status">{active.progress || tr('Строится схема движения…')}</p>}
      {active?.status === 'error' && (
        <p role="alert">
          {systemMessage(active.error)}{' '}
          <button onClick={() => open({ kind: 'queue', jobId: active.id })}>{tr('Открыть задание')}</button>
        </p>
      )}
      {scope === 'project' && (
        <section className="panel-section">
          <Button
            disabled={busy || !p.scenes.every((x) => current[x.id])}
            onClick={() => void run(true)}
          >
            <Glyph icon={Play} size={15} />{tr(' Собрать фильм со звуком')}
          </Button>
          {filmUrl ? (
            <video ref={filmPlayer} className="motion-film" src={filmUrl} playsInline controls />
          ) : (
            film && <p role="status">{film.error || film.progress || tr('Собирается фильм…')}</p>
          )}
        </section>
      )}
      {error && <p role="alert">{error}</p>}
    </div>
  )
}
