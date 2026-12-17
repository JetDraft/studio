import { systemMessage, tr } from '../i18n.ts'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  ChevronDown,
  Columns3,
  Eye,
  EyeOff,
  FolderPlus,
  Pause,
  Play,
  Repeat2,
  Ratio,
  SkipBack,
  SkipForward,
  StepBack,
  StepForward,
  Volume2,
  VolumeX,
} from 'lucide-react'
import { audioLaneMuted, FPS, locate, number, remap, spans, timecode, type AudioLane, type Basis } from '../model'
import { useStudio } from '../session'
import { Button, Empty, Glyph, IconButton } from '../components/UI'
import { FilmSettings } from '../components/FilmFormat'
import { usePageLayer } from '../navigation'
import { Monitor, OutlineMonitor, SceneSound, type MonitorSound } from './Playback'
import { Timeline } from './Timeline'
import { TimelineDivider } from './TimelineDivider'

type MonitorView = 'triple' | 'dual' | 'outline' | Basis
const monitorPreference = 'kontrplan.monitor-view'

function savedMonitorView(): MonitorView {
  try {
    const value = localStorage.getItem(monitorPreference)
    if (value === 'triple' || value === 'dual' || value === 'source' || value === 'outline' || value === 'result') return value
  } catch { /* Use the default layout if storage is unavailable. */ }
  return 'result'
}

export function Editor() {
  const { p, point, follow, jump, open, panel, w, generationJobs, changeProject, toast, manualOnly, referencePlacement } =
    useStudio()
  const [view, setView] = useState<MonitorView>(savedMonitorView)
  const [comparisonBasis, setBasis] = useState<Basis>(point.basis || 'source')
  const outlineOnly = view === 'outline'
  const showOutline = outlineOnly || view === 'triple'
  const soundClock = useRef<MonitorSound | null>(null)
  const basis = outlineOnly ? 'source' : comparisonBasis
  const [time, setTime] = useState(() => {
    const a = spans(p.scenes, basis, generationJobs).find((t) => t.scene.id === point.id)
    return a ? a.start + a.length * point.fraction : 0
  })
  const [playing, setPlaying] = useState(false),
    [formatOpen, setFormatOpen] = usePageLayer('filmFormat', false),
    [loop, setLoop] = useState(false),
    [muted, setMuted] = useState(false)
  const [pendingTrackMutes, setPendingTrackMutes] = useState<Partial<Record<string, boolean>>>({})
  const voicePending = pendingTrackMutes[p.id + ':voice']
  const effectsPending = pendingTrackMutes[p.id + ':effects']
  const modelPending = pendingTrackMutes[p.id + ':model']
  const musicPending = pendingTrackMutes[p.id + ':music']
  // Stop the old mix even while a track mute is being saved.
  const previewSound =
    !muted &&
    voicePending === undefined &&
    effectsPending === undefined &&
    modelPending === undefined &&
    musicPending === undefined &&
    !(audioLaneMuted(p.audioMuted, 'voice') && audioLaneMuted(p.audioMuted, 'effects') && audioLaneMuted(p.audioMuted, 'model') &&
      (!p.musicBed || audioLaneMuted(p.audioMuted, 'music')))
  const setTrackMute = useCallback(
    async (group: AudioLane, mute: boolean) => {
      const key = p.id + ':' + group
      setPendingTrackMutes((pending) => ({ ...pending, [key]: mute }))
      try {
        await changeProject((project) => ({
          ...project,
          audioMuted: { ...project.audioMuted, [group]: mute },
        }))
      } catch (e) {
        toast((e as Error).message)
      } finally {
        setPendingTrackMutes((pending) => {
          const next = { ...pending }
          delete next[key]
          return next
        })
      }
    },
    [changeProject, p.id, toast],
  )
  const trackMutes = useMemo(
    () => ({ pending: { voice: voicePending, effects: effectsPending, model: modelPending, music: musicPending }, set: setTrackMute }),
    [voicePending, effectsPending, modelPending, musicPending, setTrackMute],
  )
  const list = useMemo(() => spans(p.scenes, basis, generationJobs), [p.scenes, basis, generationJobs]),
    total = list.length ? list.at(-1)!.start + list.at(-1)!.length : 0
  const here = locate(list, time),
    scene = here?.scene,
    fraction = here ? Math.max(0, Math.min(1, (time - here.start) / here.length)) : 0
  const prevSerial = useRef(point.serial),
    playTime = useRef(time)
  playTime.current = time
  const lastCursorSave = useRef(0)
  useEffect(() => {
    if (!scene || (playing && performance.now() - lastCursorSave.current < 3000)) return
    lastCursorSave.current = performance.now()
    try {
      sessionStorage.setItem(
        'kontrplan.cursor.' + p.id,
        JSON.stringify({ id: scene.id, fraction, basis: comparisonBasis }),
      )
    } catch {
      /* The current editing session can continue in memory. */
    }
  }, [p.id, scene?.id, fraction, comparisonBasis, playing])
  const seek = useCallback(
    (t: number, playAfterSeek = false) => {
      const position = Math.max(0, Math.min(total, t))
      const next = playAfterSeek && loop && position === total ? 0 : position
      setTime(next)
      setPlaying(playAfterSeek && next < total)
    },
    [total, loop],
  )
  useEffect(() => {
    if (point.serial === prevSerial.current) return
    prevSerial.current = point.serial
    const timeline = spans(p.scenes, outlineOnly ? 'source' : point.basis || basis, generationJobs),
      a = timeline.find((t) => t.scene.id === point.id)
    if (!a) return
    setPlaying(false)
    if (point.basis) setBasis(point.basis)
    setTime(a.start + a.length * Math.min(0.99999, point.fraction))
  }, [point, basis, outlineOnly, p.scenes, generationJobs])
  useEffect(() => {
    if (time > total) setTime(total)
  }, [time, total])
  useEffect(() => {
    if (scene && !panel) follow(scene.id)
  }, [scene?.id, panel, follow])
  useEffect(() => {
    if (panel) setPlaying(false)
  }, [panel])
  useEffect(() => {
    if (!playing || !total) return
    let frame = 0,
      last = performance.now(),
      value = playTime.current
    const tick = (now: number) => {
      value += (now - last) / 1000
      last = now
      if (value >= total) {
        if (loop) value %= total
        else {
          setTime(total)
          setPlaying(false)
          return
        }
      }
      if (Math.abs(playTime.current - value) >= 1 / FPS) setTime(value)
      frame = requestAnimationFrame(tick)
    }
    frame = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(frame)
  }, [playing, total, loop, basis])
  const toggle = () => {
    if (time >= total - 0.001) setTime(0)
    setPlaying((v) => !v)
  }
  function switchBasis(to: Basis) {
    if (basis === to) return
    const next = spans(p.scenes, to, generationJobs)
    setPlaying(false)
    setTime(remap(here, next, time))
    setBasis(to)
  }
  function changeView(next: MonitorView) {
    const nextBasis = next === 'outline' ? 'source' : comparisonBasis
    if (nextBasis !== basis) setTime(remap(here, spans(p.scenes, nextBasis, generationJobs), time))
    setView(next)
    try { localStorage.setItem(monitorPreference, next) } catch { /* The layout still works in memory. */ }
  }
  function neighbor(d: number) {
    if (!here) return
    const next = list[Math.max(0, Math.min(list.length - 1, here.index + d))]
    seek(next.start)
  }
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement
      if (
        panel || formatOpen || referencePlacement ||
        e.altKey ||
        e.ctrlKey ||
        e.metaKey ||
        target.closest('dialog,input,textarea,select,[contenteditable=true],.quick-generate,[aria-haspopup="dialog"]') ||
        (target.closest('button') && !target.closest('.timeline-inner,.screen'))
      )
        return
      if (e.code === 'Space') {
        e.preventDefault()
        toggle()
      }
      if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') {
        e.preventDefault()
        const d = e.key === 'ArrowRight' ? 1 : -1
        if (e.shiftKey) neighbor(d)
        else seek(time + d / FPS)
      }
      if (e.key === 'Home' || e.key === 'End') {
        e.preventDefault()
        seek(e.key === 'Home' ? 0 : total)
      }
    }
    window.addEventListener('keydown', key)
    return () => window.removeEventListener('keydown', key)
  }, [time, total, here, panel, formatOpen, referencePlacement])
  const ingest = w.jobs.find((j) => j.projectId === p.id && String(j.spec.kind) === 'analyze')
  const monitorProps = { scene, fraction, length: here?.length || 1, playing, clock: showOutline ? soundClock : undefined }
  return (
    <>
      <section className="edit-top">
        {p.scenes.length ? (
          <>
            <div className={'monitors ' + (view === 'triple' || view === 'dual' ? view : 'single')}>
              {(view === 'triple' || view === 'dual' || view === 'source') && <Monitor side="source" {...monitorProps} />}
              {showOutline && <OutlineMonitor {...monitorProps} expanded={outlineOnly}
                onExpand={() => changeView(outlineOnly ? 'triple' : 'outline')} />}
              {(view === 'triple' || view === 'dual' || view === 'result') && <Monitor side="result" {...monitorProps} />}
            </div>
            <div className="transport">
              <div className="time-read">
                <strong>{timecode(time)}</strong>
                <span>/</span>
                <small>{timecode(total)}</small>
              </div>
              <div className="play-tools">
                <IconButton
                  icon={SkipBack}
                  label={tr('Предыдущая сцена')}
                  disabled={!here || here.index === 0}
                  onClick={() => neighbor(-1)}
                />
                <IconButton
                  icon={StepBack}
                  label={tr('На кадр назад')}
                  onClick={() => seek(time - 1 / FPS)}
                />
                <IconButton
                  className="play"
                  icon={playing ? Pause : Play}
                  label={playing ? tr('Пауза') : tr('Воспроизвести')}
                  onClick={toggle}
                />
                <IconButton
                  icon={StepForward}
                  label={tr('На кадр вперёд')}
                  onClick={() => seek(time + 1 / FPS)}
                />
                <IconButton
                  icon={SkipForward}
                  label={tr('Следующая сцена')}
                  disabled={!here || here.index === list.length - 1}
                  onClick={() => neighbor(1)}
                />
              </div>
              <div className="time-options">
                <IconButton
                  icon={Repeat2}
                  label={tr('Повторить монтаж')}
                  active={loop}
                  aria-pressed={loop}
                  onClick={() => setLoop((v) => !v)}
                />
                <IconButton
                  icon={muted ? VolumeX : Volume2}
                  label={muted ? tr('Включить звук') : tr('Выключить звук')}
                  aria-pressed={muted}
                  onClick={() => setMuted((v) => !v)}
                />
                <Button className="outline-toggle" icon={showOutline ? Eye : EyeOff}
                  title={showOutline ? tr('Скрыть контуры') : tr('Показать контуры')} aria-pressed={showOutline}
                  onClick={() => changeView(showOutline ? 'dual' : 'triple')}>{tr('Контуры')}</Button>
                <label className="select-button monitor-view-select">
                  <Glyph icon={Columns3} />
                  <select aria-label={tr('Режим мониторов')} title={tr('Режим мониторов')} value={view}
                    onChange={(e) => changeView(e.target.value as MonitorView)}>
                    <option value="triple">{tr('Три монитора')}</option>
                    <option value="dual">{tr('Два монитора')}</option>
                    <option value="source">{tr('Исходник')}</option>
                    <option value="outline">{tr('Контуры')}</option>
                    <option value="result">{tr('Результат')}</option>
                  </select>
                </label>
                <label className="select-button">
                  <select
                    aria-label={tr('Длительность шкалы')}
                    disabled={outlineOnly}
                    value={outlineOnly ? 'outline' : basis}
                    onChange={(e) => switchBasis(e.target.value as Basis)}
                  >
                    {outlineOnly && <option value="outline">{tr('По схеме движения')}</option>}
                    <option value="source">{tr('По исходнику')}</option>
                    <option value="result">{tr('По результату')}</option>
                  </select>
                  <Glyph icon={ChevronDown} size={12} />
                </label>
              </div>
            </div>
            {here && previewSound && (
              <SceneSound {...{ list, index: here.index, fraction, playing, basis }} motion={outlineOnly} clock={soundClock} />
            )}
          </>
        ) : ingest && ['queued', 'running', 'error'].includes(ingest.status) ? (
          <Empty
            icon={FolderPlus}
            title={
              ingest.status === 'error' ? tr('Разбор остановлен') : tr('Разбираем видео на вашем сервере')
            }
          >
            <p>{systemMessage(ingest.error || ingest.progress) || tr('Подготавливаем исходник…')}</p>
            <Button onClick={() => open({ kind: 'queue' })}>{tr('Открыть очередь')}</Button>
          </Empty>
        ) : (
          <Empty icon={FolderPlus} title={tr('Первая сцена фильма')}>
            <Button primary onClick={() => open({ kind: 'add' })}>
              {tr('Добавить сцену')}
            </Button>
          </Empty>
        )}
      </section>
      {here && <TimelineDivider expanded={outlineOnly} />}
      <Timeline {...{ list, total, time, playing, seek, trackMutes }} select={jump} viewControls={
        <div className="timeline-view-tools">
          <Button icon={Ratio} aria-label={tr('Формат фильма')} title={tr('Формат фильма')} onClick={() => setFormatOpen(true)}>
            {p.aspectRatio || '16:9'}
          </Button>
        </div>
      } />
      {formatOpen && <FilmSettings close={() => setFormatOpen(false)} />}
      <footer className="statusbar">
        <span className="local-dot" />
        {manualOnly ? tr('Монтаж и экспорт') : tr('Монтажная студия')}
        <span className="status-divider" /> {p.resolution}{tr(' · 24 кадр/с')}
        <span className="status-right">
          {w.prefs.showHints && (
            <>
              <kbd>Space</kbd>{tr(' Воспроизведение ')}<kbd>← →</kbd>{tr(' По кадрам ')}<kbd>Delete</kbd>{tr(' Удалить сцену')}
            </>
          )}
          {here && (
            <button title={tr('Параметры выбранной сцены')} onClick={() => open({ kind: 'scene' })}>
              {tr('Сцена ')}{number(here.index)} / {String(list.length).padStart(2, '0')}
            </button>
          )}
        </span>
      </footer>
    </>
  )
}
