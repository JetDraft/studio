import { tr } from '../i18n.ts'
import { useEffect, useRef, useState } from 'react'
import {
  Check,
  Columns2,
  Lock,
  LockOpen,
  Maximize,
  Pause,
  Play,
  Repeat2,
  Scissors,
  Sparkles,
  StepBack,
  StepForward,
  Volume2,
  VolumeX,
} from 'lucide-react'
import { api, notifyWorkspace } from '../api'
import { Button, Glyph, IconButton } from '../components/UI'
import { filmUrl, frameTime, localClock, reviewPrompt, sceneApi } from '../director'
import {
  activeTake,
  previewTake,
  takeVersion,
  type CheckPoint,
  type Scene,
  type Take,
  type TakeReview,
} from '../model'
import { useStudio } from '../session'
import { useMedia } from '../storage'

function CutTools({
  scene,
  take,
  time,
  done,
}: {
  scene: Scene
  take: Take
  time: number
  done: (take: Take) => void
}) {
  const { p, w, refresh } = useStudio()
  const [kind, setKind] = useState<'insert' | 'retime'>('insert')
  const [start, setStart] = useState(Math.min(Math.max(0, frameTime(time)), take.duration - 1 / 24))
  const [end, setEnd] = useState(Math.min(frameTime(take.duration), start + 1.5))
  const [target, setTarget] = useState(start)
  const [offset, setOffset] = useState(0)
  const [projectId, setProjectId] = useState(p.id)
  const [sceneId, setSceneId] = useState('')
  const [takeId, setTakeId] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const projects = w.projects.filter((film) => film.scenes.some((s) => s.source || s.takes.length))
  const project = projects.find((item) => item.id === projectId) || p
  const scenes = project.scenes.filter((s) => s.source || s.takes.length)
  const source =
    scenes.find((s) => s.id === sceneId) || scenes.find((s) => s.id !== scene.id) || scenes[0]
  const original = source?.source && { ...source.source, id: '@source' }
  const clip =
    takeId === '@source'
      ? original
      : source?.takes.find((t) => t.id === takeId) ||
        (source && (activeTake(source) || previewTake(source))) ||
        original
  const src = useMedia(clip?.url)
  const video = useRef<HTMLVideoElement>(null)
  const insert = kind === 'insert'
  async function save() {
    setBusy(true)
    setError('')
    try {
      const result = await api<{ take: Take }>(sceneApi(p, scene) + '/edit-take', {
        kind,
        takeId: take.id,
        revision: scene.revision,
        start,
        end,
        target,
        sourceStart: offset,
        sourceProject: project.id,
        sourceScene: source?.id,
        sourceTake: clip?.id,
      })
      notifyWorkspace()
      await refresh()
      done(result.take)
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  function marker(label: string, value: number, update: (next: number) => void, from = time) {
    return (
      <label>
        {label}
        <span className="cut-marker">
          <input
            type="number"
            min={0}
            step="0.001"
            value={Number(value.toFixed(3))}
            onChange={(e) => update(Number(e.target.value))}
          />
          <button
            type="button"
            onClick={() => update(Math.max(0, frameTime(from)))}
            title={tr('Взять позицию плеера')}
          >
            {tr('Сейчас')}
          </button>
        </span>
      </label>
    )
  }
  return (
    <div className="cut-tool">
      <div className="dir-actions">
        {(['insert', 'retime'] as const).map((mode) => (
          <Button
            key={mode}
            primary={mode === kind}
            disabled={busy}
            onClick={() => {
              setKind(mode)
              setEnd(
                mode === 'retime'
                  ? frameTime(take.duration)
                  : Math.min(start + 1.5, frameTime(take.duration)),
              )
            }}
          >
            {mode === 'insert' ? tr('Перебивка') : tr('Время движения')}
          </Button>
        ))}
      </div>
      <p className="dir-note">
        {insert
          ? tr('Замените только картинку в интервале. Речь и звук продолжатся.')
          : tr('Перенесите жест к звуку. Движение до и после него изменит скорость. Весь звук останется на месте.')}
      </p>
      <div className="dir-fields">
        {marker(insert ? tr('От, с') : tr('Жест сейчас, с'), start, setStart)}
        {insert ? marker(tr('До, с'), end, setEnd) : marker(tr('Перенести на, с'), target, setTarget)}
      </div>
      {!insert && marker(tr('Конец исходного движения, с'), end, setEnd)}
      {insert && (
        <>
          <label>
            {tr('Фильм для перебивки')}
            <select
              value={project.id}
              onChange={(e) => {
                setProjectId(e.target.value)
                setSceneId('')
                setTakeId('')
                setOffset(0)
              }}
            >
              {projects.map((film) => (
                <option key={film.id} value={film.id}>
                  {film.name}
                </option>
              ))}
            </select>
          </label>
          <label>
            {tr('Исходный план')}
            <select
              value={source?.id}
              onChange={(e) => {
                setSceneId(e.target.value)
                setTakeId('')
                setOffset(0)
              }}
            >
              {scenes.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.name}
                </option>
              ))}
            </select>
          </label>
          <label>
            {tr('Дубль для перебивки')}
            <select
              value={clip?.id}
              onChange={(e) => {
                setTakeId(e.target.value)
                setOffset(0)
              }}
            >
              {original && (
                <option value="@source">{tr('Исходник · ')}{localClock(original.duration)}</option>
              )}
              {source?.takes.map((t) => (
                <option key={t.id} value={t.id}>
                  {tr('Версия ')}{takeVersion(source, t)} · {localClock(t.duration)}
                </option>
              ))}
            </select>
          </label>
          {src && clip && (
            <video
              key={clip.id}
              src={src}
              ref={video}
              muted
              playsInline
              controls
              preload="metadata"
              onLoadedMetadata={(e) => {
                e.currentTarget.currentTime = clip.start + offset
              }}
            />
          )}
          <label>
            {tr('Начало в исходнике, с')}
            <span className="cut-marker">
              <input
                type="number"
                min="0"
                step=".001"
                value={Number(offset.toFixed(3))}
                onChange={(e) => {
                  const at = Number(e.target.value)
                  setOffset(at)
                  if (clip && video.current) video.current.currentTime = clip.start + at
                }}
              />
              <button
                onClick={() =>
                  clip &&
                  video.current &&
                  setOffset(Math.max(0, frameTime(video.current.currentTime - clip.start)))
                }
              >
                {tr('Из плеера')}
              </button>
            </span>
          </label>
        </>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <Button
        primary
        icon={Scissors}
        disabled={busy || (insert && !clip)}
        onClick={() => void save()}
      >
        {busy ? tr('Собираю локально…') : tr('Создать новый дубль')}
      </Button>
      <p className="dir-note">{tr('Шаг монтажа 1/24 с. Оригинал останется в проекте.')}</p>
    </div>
  )
}

function AudioWave({
  review,
  before,
  after,
  time,
  duration,
  seek,
}: {
  review?: TakeReview
  before: number
  after: number
  time: number
  duration: number
  seek: (at: number) => void
}) {
  const levels = review?.levels || []
  const stride = Math.max(1, Math.ceil(levels.length / 360))
  const length = before + duration + after
  return (
    <div className="cut-wave">
      <svg viewBox="0 0 1000 48" preserveAspectRatio="none" aria-hidden="true">
        <rect
          x={(before / length) * 1000}
          width={(duration / length) * 1000}
          height="48"
          fill="#293736"
        />
        <path d="M0 24H1000" stroke="#5a716b" />
        {levels.map(
          (v, i) =>
            i % stride === 0 && (
              <line
                key={i}
                x1={((i / 24 + before) / length) * 1000}
                x2={((i / 24 + before) / length) * 1000}
                y1={24 - v * 22}
                y2={24 + v * 22}
                stroke="#84cdb4"
                strokeWidth={Math.min(4, (stride * 26) / length)}
              />
            ),
        )}
      </svg>
      <i style={{ left: Math.max(0, Math.min(100, ((time + before) / length) * 100)) + '%' }} />
      <input
        type="range"
        min={-before}
        max={duration + after}
        step={1 / 24}
        aria-label={tr('Позиция сравнения')}
        value={time}
        onChange={(e) => seek(frameTime(Number(e.target.value)))}
      />
    </div>
  )
}

export function CutReview({ scene }: { scene: Scene }) {
  const { p, panel, askDirector, manualOnly, changeScene, toast, open } = useStudio()
  const initial =
    scene.takes.find((t) => t.id === panel?.jobId) || activeTake(scene) || previewTake(scene)
  const [right, setRight] = useState(initial?.id)
  const [left, setLeft] = useState(() => {
    const mounted = activeTake(scene)
    return mounted && mounted.id !== initial?.id
      ? mounted.id
      : [...scene.takes].reverse().find((t) => t.id !== initial?.id)?.id
  })
  const b = scene.takes.find((t) => t.id === right) || initial
  const a = scene.takes.find((t) => t.id === left)
  const [side, setSide] = useState<'a' | 'b' | 'both'>(
    a && !window.matchMedia('(max-width: 660px)').matches ? 'both' : 'b',
  )
  const [context, setContext] = useState(false)
  const [edit, setEdit] = useState(false)
  const pos = p.scenes.indexOf(scene)
  const prev = pos > 0 && activeTake(p.scenes[pos - 1])
  const next = pos < p.scenes.length - 1 && activeTake(p.scenes[pos + 1])
  const before = context && prev ? Math.min(1.25, frameTime(prev.duration)) : 0
  const after = context && next ? Math.min(1.25, frameTime(next.duration)) : 0
  const duration = frameTime(b?.duration || scene.seconds)
  const [time, setTime] = useState(panel?.frameAt ?? 0)
  const cursor = useRef(time)
  const [playing, setPlaying] = useState(false)
  const [muted, setMuted] = useState(false)
  const [loop, setLoop] = useState(false)
  const [range, setRange] = useState<[number, number]>()
  const [selected, setSelected] = useState<CheckPoint>()
  const [review, setReview] = useState<TakeReview>()
  const [error, setError] = useState('')
  const [reading, setReading] = useState(true)
  const [rate, setRate] = useState(1)
  const playerA = useRef<HTMLVideoElement>(null)
  const playerB = useRef<HTMLVideoElement>(null)
  const path =
    b &&
    sceneApi(p, scene) + '/review?takeId=' + encodeURIComponent(b.id) + '&v=' + (p.updatedAt || 0)
  useEffect(() => {
    if (!path) return
    const controller = new AbortController()
    setReading(true)
    setReview(undefined)
    setError('')
    api<TakeReview>(path, undefined, 'GET', controller.signal)
      .then((result) => {
        if (!controller.signal.aborted) setReview(result)
      })
      .catch((e) => {
        if (!controller.signal.aborted) setError(e.message)
      })
      .finally(() => {
        if (!controller.signal.aborted) setReading(false)
      })
    return () => controller.abort()
  }, [path])
  const endAt = duration + after
  const high = Math.min(endAt, range?.[1] ?? endAt)
  const low = Math.max(-before, range?.[0] ?? -before)
  function seek(at: number) {
    const t = Math.max(-before, Math.min(at, endAt - 1 / 24))
    setTime(t)
    cursor.current = t
    for (const video of [playerA.current, playerB.current]) {
      if (video?.readyState)
        video.currentTime = Math.max(0, Math.min(video.duration - 0.01, t + before))
    }
  }
  function pause() {
    playerA.current?.pause()
    playerB.current?.pause()
    setPlaying(false)
  }
  function play(at?: number) {
    if (at != null) seek(at)
    else if (cursor.current >= high - 0.05 || cursor.current < low) seek(low)
    if (playerA.current && side !== 'b') void playerA.current.play().catch(() => {})
    void playerB.current?.play().catch((e) => {
      if (e.name !== 'AbortError') {
        pause()
        setError(tr('Не удалось воспроизвести видео.'))
      }
    })
  }
  useEffect(() => {
    if (!playing) return
    let id = 0
    function tick() {
      const clock = playerB.current
      if (!clock) return
      const t = clock.currentTime - before
      if (t >= high - 0.009 || clock.ended) {
        if (!loop) {
          pause()
          return
        }
        play(low)
      } else {
        cursor.current = t
        setTime(t)
        const follower = playerA.current
        if (
          side !== 'b' &&
          follower?.readyState &&
          !follower.seeking &&
          clock.currentTime < follower.duration &&
          Math.abs(follower.currentTime - clock.currentTime) > 0.07
        )
          follower.currentTime = clock.currentTime
      }
      id = requestAnimationFrame(tick)
    }
    id = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(id)
  }, [playing, before, high, low, loop, side])
  if (!b) return <p>{tr('Выберите дубль сцены.')}</p>
  function reset() {
    pause()
    setRange(undefined)
    setSelected(undefined)
    setEdit(false)
  }
  function moment(pt: CheckPoint) {
    const from = Math.max(-before, pt.at - 0.85)
    const to = Math.min(endAt, Math.max(pt.at + 1, (pt.end ?? pt.at) + 0.35))
    setSelected(pt)
    setRange([from, to])
    play(from)
  }
  function screen(take: Take, slot: 'a' | 'b') {
    const isB = slot === 'b'
    return (
      <div className={'cut-screen cut-' + slot} key={slot}>
        <label>
          <b>{isB ? tr('Б') : tr('А')}</b>
          <select
            aria-label={isB ? tr('Дубль Б') : tr('Дубль А')}
            value={take.id}
            onChange={(e) => {
              reset()
              if (isB) setRight(e.target.value)
              else setLeft(e.target.value)
            }}
          >
            {scene.takes.map((t) => (
              <option value={t.id} key={t.id}>
                {tr('Версия ')}{takeVersion(scene, t)}
                {t.id === scene.takeId
                  ? tr(' · в монтаже')
                  : t.edit?.kind === 'insert'
                    ? tr(' · перебивка')
                    : t.edit
                      ? tr(' · движение')
                      : ''}
                {' · ' + localClock(t.duration)}
              </option>
            ))}
          </select>
        </label>
        <video
          ref={isB ? playerB : playerA}
          aria-label={isB ? tr('Видео Б') : tr('Видео А')}
          key={take.id + '-' + context}
          src={filmUrl(p, scene, take, context)}
          preload="auto"
          playsInline
          muted={!isB || muted}
          onLoadedMetadata={(e) => {
            const video = e.currentTarget
            video.playbackRate = rate
            video.currentTime = Math.max(
              0,
              Math.min(video.duration - 0.04, cursor.current + before),
            )
            if (isB) {
              cursor.current = video.currentTime - before
              setTime(cursor.current)
            }
          }}
          onPlaying={isB ? () => setPlaying(true) : undefined}
          onEnded={isB ? () => (loop ? play(low) : pause()) : undefined}
          onClick={() => (playing ? pause() : play())}
          onError={() => setError(tr('Проверьте доступность файла дубля.'))}
          onDoubleClick={(e) => void e.currentTarget.requestFullscreen?.()}
        />
      </div>
    )
  }
  const points: CheckPoint[] = [...(review?.points ?? b.review?.points ?? [])]
  if (b.edit)
    points.push({
      at: b.edit.kind === 'retime' ? (b.edit.target ?? b.edit.start) : b.edit.start,
      label: b.edit.kind === 'retime' ? tr('Исправленное движение') : tr('Начало перебивки'),
      kind: 'timing',
      tip: b.edit.sourceName || tr('Проверьте, как жест совпадает со звуком.'),
    })
  if (b.edit?.kind === 'insert')
    points.push({
      at: b.edit.end,
      label: tr('Возврат к плану'),
      kind: 'timing',
      tip: tr('Проверьте непрерывность звука.'),
    })
  if (prev)
    points.push({
      at: 0,
      label: tr('Вход в план'),
      kind: 'timing',
      tip: tr('Сверьте направление движения и свет с предыдущим планом.'),
    })
  if (next)
    points.push({
      at: duration - 1 / 24,
      label: tr('Взгляд и склейка'),
      kind: 'timing',
      tip: scene.direction?.cut || tr('Сверьте направление взгляда с тем, что увидит зритель дальше.'),
    })
  if (!points.length)
    points.push({
      at: duration / 2,
      label: tr('Середина плана'),
      kind: 'picture',
      tip: tr('Сверьте мимику и положение рук.'),
    })
  return (
    <div className="cut-review">
      <div className="cut-main">
        <div className="dir-heading">
          <div className="dir-actions">
            {a && (
              <>
                {(['a', 'both', 'b'] as const).map((mode) => (
                  <button
                    className="cut-choice"
                    key={mode}
                    aria-pressed={side === mode}
                    onClick={() => {
                      pause()
                      seek(time)
                      setSide(mode)
                    }}
                  >
                    {mode === 'both' ? (
                      <>
                        <Glyph icon={Columns2} size={14} />{tr('А / Б')}
                      </>
                    ) : mode === 'a' ? (
                      tr('А')
                    ) : (
                      tr('Б')
                    )}
                  </button>
                ))}
              </>
            )}
          </div>
          <div className="dir-actions">
            {(prev || next) && (
              <label className="dir-check">
                <input
                  type="checkbox"
                  checked={context}
                  onChange={(e) => {
                    reset()
                    setContext(e.target.checked)
                  }}
                />
                {tr('Соседние планы')}
              </label>
            )}
            <IconButton
              label={tr('На весь экран')}
              icon={Maximize}
              onClick={() => {
                const element = playerB.current?.closest('dialog')
                if (document.fullscreenElement) void document.exitFullscreen()
                else if (element?.requestFullscreen)
                  void element
                    .requestFullscreen()
                    .catch(() => toast(tr('Включите полный экран в браузере')))
              }}
            />
          </div>
        </div>
        <div className={'cut-screens show-' + (a ? side : 'b')}>
          {a && screen(a, 'a')}
          {screen(b, 'b')}
        </div>
        <AudioWave
          review={review}
          before={before}
          after={after}
          duration={duration}
          time={time}
          seek={(t) => {
            setRange(undefined)
            setSelected(undefined)
            seek(t)
          }}
        />
        <div className="cut-transport">
          <time>
            {localClock(time)} <small>/ {localClock(duration)}</small>
          </time>
          <div className="dir-actions">
            <IconButton
              label={tr('Кадр назад')}
              icon={StepBack}
              onClick={() => {
                pause()
                seek(frameTime(time) - 1 / 24)
              }}
            />
            <Button
              primary
              aria-label={playing ? tr('Пауза') : tr('Смотреть')}
              icon={playing ? Pause : Play}
              onClick={() => (playing ? pause() : play())}
            />
            <IconButton
              label={tr('Кадр вперёд')}
              icon={StepForward}
              onClick={() => {
                pause()
                seek(frameTime(time) + 1 / 24)
              }}
            />
          </div>
          <div className="dir-actions">
            <select
              aria-label={tr('Скорость просмотра')}
              value={rate}
              onChange={(e) => {
                const speed = Number(e.target.value)
                setRate(speed)
                for (const video of [playerA.current, playerB.current])
                  if (video) video.playbackRate = speed
              }}
            >
              <option value={1}>1×</option>
              <option value={0.5}>0,5×</option>
              <option value={0.25}>0,25×</option>
            </select>
            <IconButton
              label={tr('Повторять фрагмент')}
              icon={Repeat2}
              active={loop}
              aria-pressed={loop}
              onClick={() => setLoop(!loop)}
            />
            <IconButton
              label={muted ? tr('Включить звук') : tr('Выключить звук')}
              icon={muted ? VolumeX : Volume2}
              onClick={() => setMuted(!muted)}
            />
          </div>
        </div>
        <div className="dir-heading">
          <small>{tr('Общий звук · Б ')}{a && a.duration !== b.duration && tr('· длина по Б')}</small>
          {range && (
            <button
              className="dir-text"
              onClick={() => {
                reset()
                seek(-before)
              }}
            >
              {tr('Весь отрезок')}
            </button>
          )}
          <div className="dir-actions">
            {scene.takeLocked ? (
              <Button
                icon={Lock}
                onClick={() =>
                  void changeScene(scene.id, { takeLocked: false }, 'Снято утверждение', false)
                }
              >
                {tr('Снять утверждение')}
              </Button>
            ) : (
              <>
                <Button
                  icon={Check}
                  disabled={b.id === scene.takeId && !scene.previewTakeId}
                  onClick={() =>
                    void changeScene(
                      scene.id,
                      { takeId: b.id, previewTakeId: undefined },
                      tr('В монтаж выбран дубль Б'),
                      false,
                    )
                  }
                >
                  {b.id === scene.takeId ? tr('Б в монтаже') : tr('Б в монтаж')}
                </Button>
                <Button
                  icon={LockOpen}
                  onClick={() =>
                    void changeScene(
                      scene.id,
                      { takeId: b.id, takeLocked: true, previewTakeId: undefined },
                      tr('Утверждён дубль'),
                      false,
                    )
                  }
                >
                  {tr('Утвердить Б')}
                </Button>
              </>
            )}
          </div>
        </div>
        {error && (
          <p role="alert" className="error">
            {error}
          </p>
        )}
      </div>
      <aside className="cut-aside">
        <div className="dir-heading">
          <h3>{edit ? tr('Правка дубля Б') : tr('По моментам')}</h3>
          <Button
            icon={edit ? Columns2 : Scissors}
            onClick={() => {
              pause()
              setEdit(!edit)
            }}
          >
            {edit ? tr('К меткам') : tr('Поправить')}
          </Button>
        </div>
        {edit ? (
          <CutTools
            scene={scene}
            take={b}
            time={time}
            done={(take) => {
              reset()
              setLeft(b.id)
              setRight(take.id)
              setSide('both')
              cursor.current = Math.max(0, (take.edit?.target ?? take.edit?.start ?? 0) - 0.45)
              toast(tr('Готов новый дубль. Сравните результат перед выбором.'))
            }}
          />
        ) : (
          <>
            {reading && (
              <p className="dir-note" role="status">
                {tr('Проверяю видео и звук…')}
              </p>
            )}
            <div className="cut-moments">
              {points
                .sort((x, y) => x.at - y.at)
                .map((pt, i) => (
                  <button
                    key={i}
                    aria-pressed={selected?.at === pt.at && selected?.label === pt.label}
                    onClick={() => moment(pt)}
                  >
                    <Glyph icon={Play} size={14} />
                    <span>{pt.label}</span>
                    <time>{localClock(pt.at)}</time>
                  </button>
                ))}
            </div>
            {selected && (
              <div className="cut-tip">
                <p>{selected.tip}</p>
                <button
                  className="dir-text"
                  onClick={() => {
                    pause()
                    seek(selected.at)
                  }}
                >
                  {tr('К кадру · ')}{localClock(selected.at)}
                </button>
              </div>
            )}
            {(scene.direction?.gaze || scene.direction?.action) && (
              <p className="dir-note">
                {scene.direction.gaze} {scene.direction.action}
              </p>
            )}
            {review && (
              <div className="cut-meters">
                {review.lufs != null && (
                  <span>
                    {tr('Громкость ')}<b>{review.lufs} LUFS</b>
                  </span>
                )}
                {review.peak != null && (
                  <span>
                    {tr('Пик ')}<b>{review.peak}{tr(' дБ')}</b>
                  </span>
                )}
                {review.monoLoss != null && (
                  <span>
                    {tr('Потеря в моно ')}<b>{review.monoLoss}{tr(' дБ')}</b>
                  </span>
                )}
                {!!review.aligned && (
                  <span>
                    {tr('Совпадение речи и губ ')}<b>{review.aligned}{tr(' репл.')}</b>
                  </span>
                )}
                {review.speechUnavailable && <small>{tr('Проверьте синхронность губ вручную.')}</small>}
                {review.partial && <small>{tr('Измерены первые 180 секунд')}</small>}
              </div>
            )}
            {!manualOnly && (
              <Button
                icon={Sparkles}
                onClick={() => askDirector(reviewPrompt(p, scene, b, Math.max(0, time)))}
              >
                {tr('Сверить кадры у помощника')}
              </Button>
            )}
            <Button onClick={() => open({ kind: 'director', stage: 'finish' })}>{tr('Звук и цвет')}</Button>
          </>
        )}
      </aside>
    </div>
  )
}
