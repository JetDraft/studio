import { systemMessage, tr } from '../i18n.ts'
import { useEffect, useRef, useState } from 'react'
import {
  ArrowRight,
  Check,
  ChevronRight,
  Clapperboard,
  Columns2,
  Download,
  Film,
  ListChecks,
  Lock,
  LockOpen,
  Mic,
  Palette,
  Play,
  Sparkles,
  Users,
  WandSparkles,
} from 'lucide-react'
import { api, notifyWorkspace, submitJobs } from '../api'
import { Button, Dialog, Glyph, Picture } from '../components/UI'
import {
  filmStatus,
  filmUrl,
  localClock,
  pilotCandidate,
  reviewPrompt,
  sceneApi,
  sceneFlags,
  thumbnail,
} from '../director'
import {
  activeTake,
  previewTake,
  updateScene,
  type Direction,
  type Finish,
  type Scene,
  type TakeReview,
} from '../model'
import { downloadExport } from '../projectExports'
import { useStudio } from '../session'
import { downloadMedia, useMedia } from '../storage'

const stages = ['Замысел', 'Постановка', 'Проба и монтаж', 'Проверка', 'Выпуск']
const notes = [
  ['visible', 'Кто в кадре, кто за кадром', 'Лена у борта. Игорь за кадром'],
  ['purpose', 'Что почувствует зритель', 'Сначала тревогу, потом облегчение'],
  ['gaze', 'Взгляд и фокус', 'Смотрит на причал справа'],
  ['action', 'Что меняется в кадре', 'Лена оборачивается и улыбается'],
  ['camera', 'Крупность и камера', 'Крупный план, медленный наезд'],
  ['beat', 'Ключевой момент', 'Узнаёт голос и замирает'],
  ['sound', 'Звуковой акцент', 'Мотор затихает'],
  ['cut', 'Где склеить', 'На повороте головы'],
  ['continuity', 'Что сохранить', 'Ветер слева, рука на борту'],
  ['avoid', 'Что исключить из плана', 'Оставить лицо Игоря за кадром'],
] as const

const intentFields = [
  ['story', 'О чём фильм и чем он закончится', 'Две подруги спорят, кто первой решится познакомиться. В финале выясняется, что обе уже знакомы с капитаном.'],
  ['preserve', 'Что сохранить во всех планах', 'Песчаная коса на Волге, лес на дальнем берегу, естественный свет'],
  ['avoid', 'Что исключить из всего фильма', 'Пальмы, морской прибой, видимые логотипы'],
] as const

function FilmIntent() {
  const { p, changeProject, toast } = useStudio()
  return (
    <>
      <h3>{tr('Замысел фильма')}</h3>
      {intentFields.map(([field, label, hint]) => (
        <label key={field}>
          {tr(label)}
          <textarea
            key={p.intent?.[field]}
            aria-label={tr(label)}
            rows={field === 'story' ? 4 : 2}
            maxLength={field === 'story' ? 1800 : 480}
            placeholder={tr(hint)}
            defaultValue={p.intent?.[field]}
            onBlur={(e) => {
              const text = e.target.value.trim()
              if (text === (p.intent?.[field] || '')) return
              void changeProject((project) => ({
                ...project, intent: { ...project.intent, [field]: text },
              }), 'Изменён замысел фильма', label).catch((e) => toast(e.message, true))
            }}
          />
          {field === 'story' && <span className="dir-note">{tr('Помощник читает историю целиком. В запрос отдельного плана она не копируется.')}</span>}
        </label>
      ))}
      <p className="dir-note">{tr('Правила и исключения получат модели кадров и видео с промптом. Текст сохраняется при выходе из поля.')}</p>
    </>
  )
}

function Staging({ scene }: { scene: Scene }) {
  const { p, open, changeProject, askDirector, manualOnly, toast } = useStudio()
  function save(patch: Direction) {
    void changeProject(
      (project) => {
        const current = project.scenes.find((item) => item.id === scene.id)
        if (!current) throw Error(tr('План уже удалён'))
        const direction = { ...current.direction, ...patch }
        if (patch.costumes) {
          direction.costumes = Object.fromEntries(
            Object.entries({ ...current.direction?.costumes, ...patch.costumes }).filter(([, value]) => value),
          )
        }
        return updateScene(project, scene.id, { direction })
      },
      'Изменена постановка',
      scene.name,
    ).catch((e) => toast(e.message, true))
  }
  const plan = scene.direction || {}
  const cast = p.visuals.filter((v) => v.kind === 'Персонаж' && scene.bindings[v.id])
  return (
    <>
      <div className="dir-heading">
        <h3>{tr('Постановка плана')}</h3>
        <Button onClick={() => open({ kind: 'script' })}>{tr('Сценарий')}</Button>
      </div>
      {!manualOnly && (
        <Button icon={Clapperboard} onClick={() => open({ kind: 'generate' })}>
          {tr('Проверить запрос видео')}
        </Button>
      )}
      <div className="dir-fields">
        {notes.map(([field, label, hint]) => (
          <label key={field}>
            {tr(label)}
            <textarea
              key={plan[field]}
              rows={2}
              maxLength={480}
              placeholder={tr(hint)}
              defaultValue={plan[field]}
              onBlur={(e) => {
                if (e.target.value !== (plan[field] || '')) save({ [field]: e.target.value })
              }}
            />
          </label>
        ))}
        <label>
          {tr('Момент события, с')}
          <input
            key={plan.at}
            type="number"
            min="0"
            step="0.01"
            max={scene.seconds}
            placeholder={tr('С начала плана')}
            defaultValue={plan.at}
            onBlur={(e) => {
              const at = e.target.value ? Number(e.target.value) : undefined
              if (at !== plan.at && (at === undefined || at >= 0)) save({ at })
            }}
          />
        </label>
        <Button onClick={() => open({ kind: 'frame', slot: 'first' })}>{tr('Начальный кадр')}</Button>
      </div>
      {plan.at != null && plan.at >= scene.seconds && (plan.beat || plan.sound) && (
        <p role="status" className="dir-note">{tr('Акцент выходит за пределы плана. Укажите время меньше ')}{scene.seconds}{tr(' с.')}</p>
      )}
      {!!cast.length && <>
        <h3>{tr('Одежда в этом плане')}</h3>
        <p className="dir-note">{tr('Если костюм меняется, опишите его здесь. Фотография останется образцом лица и причёски.')}</p>
        {cast.map((actor) => {
          const look = actor.looks.find((item) => item.id === scene.bindings[actor.id])
          const outfit = plan.costumes?.[actor.id] || ''
          return <label key={actor.id}>
            {actor.name}
            <input
              key={outfit}
              maxLength={240}
              defaultValue={outfit}
              placeholder={look?.name ? tr('Как в образе «') + look.name + '»' : tr('Как на фотографии')}
              onBlur={(e) => {
                const value = e.target.value.trim()
                if (value !== outfit) save({ costumes: { [actor.id]: value } })
              }}
            />
          </label>
        })}
      </>}
      <p className="dir-note">
        {tr('Изменения сохраняются при выходе из поля. Заметки войдут в следующие запросы для кадров и видео с промптом.')}
      </p>
      {!manualOnly && (
        <Button
          icon={WandSparkles}
          onClick={() =>
            askDirector(
              'Read the script of the film «' +
                p.name +
                '» (' +
                p.id +
                '). Review intent, script, looks and neighboring shots. Use update_scene to complete only empty direction fields where useful. Preserve author instructions, the language of the script and suspense. Distinguish on-screen characters from off-screen voices. Specify one observable action, gaze, camera, reaction time, transition and sound. Check the cue falls within the duration. Do not start generation.',
            )
          }
        >
          {tr('Предложить постановку фильма')}
        </Button>
      )}
    </>
  )
}

function Mix({ scene }: { scene: Scene }) {
  const { p, changeScene, changeProject, open, toast } = useStudio()
  const [saving, setSaving] = useState<Partial<Finish>>({})
  const [supportsOverlay, setSupportsOverlay] = useState(false)
  useEffect(() => {
    const controller = new AbortController()
    void api<{ burnSubtitles?: boolean }>('health', undefined, 'GET', controller.signal)
      .then((status) => setSupportsOverlay(!!status.burnSubtitles))
      .catch(() => setSupportsOverlay(false))
    return () => controller.abort()
  }, [])
  const options = { ...p.finish, ...saving }
  function set(patch: Partial<Finish>) {
    setSaving((current) => ({ ...current, ...patch }))
    void changeProject(
      (film) => ({ ...film, finish: { ...film.finish, ...patch } }),
      'Настройки выпуска',
      p.name,
    )
      .catch((e) => toast(e.message, true))
      .finally(() => {
        setSaving((current) => {
          const next = { ...current }
          for (const key of Object.keys(patch) as (keyof Finish)[])
            if (next[key] === patch[key]) delete next[key]
          return next
        })
      })
  }
  const patch = (value: Partial<Scene>) =>
    void changeScene(scene.id, value, 'Настройки сцены', false).catch((e) => toast(e.message, true))
  return (
    <>
      <h3>{tr('Звук и титр плана')}</h3>
      <div className="dir-fields">
        <label>
          {tr('Пространство речи')}
          <select
            value={scene.acoustics || 'dry'}
            onChange={(e) => patch({ acoustics: e.target.value as Scene['acoustics'] })}
          >
            <option value="dry">{tr('Без обработки')}</option>
            <option value="auto">{tr('По описанию')}</option>
            <option value="room">{tr('Комната')}</option>
            <option value="street">{tr('Улица')}</option>
            <option value="phone">{tr('Телефон или домофон')}</option>
          </select>
        </label>
        <label>
          {tr('Начальный титр')}
          <input
            key={scene.title}
            defaultValue={scene.title}
            maxLength={180}
            placeholder={tr('Место, время или имя')}
            onBlur={(e) => {
              if (e.target.value !== (scene.title || '')) patch({ title: e.target.value })
            }}
          />
        </label>
        {(['voiceShift', 'effectsShift'] as const).map((field) => (
          <label key={field}>
            {field === 'voiceShift' ? tr('Сдвиг речи, с') : tr('Сдвиг эффектов, с')}
            <input
              type="number"
              min="-10"
              max="10"
              step=".01"
              key={scene[field]}
              defaultValue={scene[field] ?? 0}
              onBlur={(e) => {
                const shift = Math.min(10, Math.max(-10, Number(e.target.value)))
                e.target.value = String(shift)
                if (shift !== (scene[field] ?? 0)) patch({ [field]: shift })
              }}
            />
          </label>
        ))}
      </div>
      <p className="dir-note">
        {tr('Плюс сдвигает звук позже, минус раньше. Края за пределами плана обрезаются.')}
      </p>
      <h3>{tr('Весь фильм')}</h3>
      <div className="dir-fields">
        <label>
          {tr('Цвет')}
          <select
            value={options.grade ?? 'neutral'}
            onChange={(e) => set({ grade: e.target.value as Finish['grade'] })}
          >
            <option value="neutral">{tr('Исходный')}</option>
            <option value="warm">{tr('Теплее')}</option>
            <option value="cool">{tr('Холоднее')}</option>
            <option value="contrast">{tr('Контрастнее')}</option>
          </select>
        </label>
        <label>
          {tr('Сквозная атмосфера')}
          <select
            value={options.ambience ?? ''}
            onChange={(e) => set({ ambience: e.target.value })}
          >
            <option value="">{tr('Только звук сцен')}</option>
            {p.scenes
              .filter((item) => item.mix.ambience.url)
              .map((item) => (
                <option key={item.id} value={item.id}>
                  {tr('Из плана «')}{item.name}»
                </option>
              ))}
          </select>
        </label>
        {options.ambience && (
          <label>
            {tr('Уровень атмосферы, %')}
            <input
              type="number"
              min="0"
              max="100"
              key={options.roomGain}
              defaultValue={Math.round((options.roomGain ?? 0.18) * 100)}
              onBlur={(e) =>
                set({ roomGain: Math.min(1, Math.max(0, Number(e.target.value) / 100)) })
              }
            />
          </label>
        )}
      </div>
      {(
        [
          ['duck', tr('Приглушать фон и музыку под речь')],
          ['normalize', tr('Выровнять громкость фильма до −16 LUFS')],
          ['subtitles', tr('Добавить дорожку субтитров и титры в MP4')],
          ['burnSubtitles', tr('Наложить субтитры на изображение при экспорте')],
        ] as const
      ).filter(([key]) => key !== 'burnSubtitles' || supportsOverlay).map(([key, label]) => (
        <label className="dir-check" key={key}>
          <input
            type="checkbox"
            checked={!!options[key]}
            onChange={(e) => {
              const checked = e.target.checked
              if (checked && key === 'burnSubtitles') set({ burnSubtitles: true, subtitles: false })
              else if (supportsOverlay && checked && key === 'subtitles') set({ subtitles: true, burnSubtitles: false })
              else set({ [key]: checked })
            }}
          />
          {tr(label)}
        </label>
      ))}
      <div className="dir-actions">
        <Button onClick={() => open({ kind: 'script', scriptTab: 'dialogue' })}>
          {tr('Править реплики')}
        </Button>
        {p.scenes.some((s) => s.title || s.dialogue?.cues.length || s.voiceover?.lines.length) && (
          <a
            className="btn"
            href={'/api/projects/' + encodeURIComponent(p.id) + '/subtitles'}
            download={p.name + '.srt'}
          >
            {tr('Скачать SRT')}
          </a>
        )}
        <Button onClick={() => open({ kind: 'mixTracks' })}>{tr('Микшер')}</Button>
      </div>
    </>
  )
}

function FilmCheck() {
  const { p, open, jump, askDirector, manualOnly } = useStudio()
  const [results, setResults] = useState<Record<string, TakeReview | string>>({})
  const [running, setRunning] = useState(false)
  const controller = useRef<AbortController | null>(null)
  useEffect(() => () => controller.current?.abort(), [])
  const status = filmStatus(p)
  async function run() {
    const token = new AbortController()
    controller.current = token
    setResults({})
    setRunning(true)
    for (const s of p.scenes) {
      const take = activeTake(s)
      if (!take) continue
      if (token.signal.aborted) return
      try {
        const review = await api<TakeReview>(
          sceneApi(p, s) + '/review?takeId=' + encodeURIComponent(take.id),
          undefined,
          'GET',
          token.signal,
        )
        if (!token.signal.aborted) setResults((items) => ({ ...items, [s.id]: review }))
      } catch (e) {
        if (token.signal.aborted) return
        setResults((items) => ({ ...items, [s.id]: (e as Error).message }))
      }
    }
    setRunning(false)
  }
  return (
    <>
      <div className="dir-heading">
        <h3>{tr('Проверка фильма')}</h3>
        <Button
          primary
          icon={ListChecks}
          disabled={!status.mounted}
          onClick={() => {
            if (!running) void run()
            else {
              controller.current?.abort()
              setRunning(false)
            }
          }}
        >
          {running ? tr('Остановить') : tr('Проверить все планы')}
        </Button>
      </div>
      <p className="dir-note">
        {tr('Локально, без генераций. Проверены планы ')}{Object.keys(results).length}{tr(' из ')}{status.mounted}{tr('. Метки указывают, где стоит присмотреться или послушать.')}
      </p>
      <div className="dir-report">
        {p.scenes.map((s, i) => {
          const take = activeTake(s)
          const flags = sceneFlags(s)
          const report = results[s.id]
          const review = typeof report === 'object' ? report : undefined
          function view(at = 0) {
            jump(s.id)
            open(
              take
                ? { kind: 'review', jobId: take.id, frameAt: at }
                : { kind: s.takes.length || manualOnly ? 'ready' : 'generate' },
            )
          }
          return (
            <article key={s.id}>
              <button onClick={() => view()}>
                <b>
                  {String(i + 1).padStart(2, '0')} · {s.name}
                </b>
                <Glyph icon={ChevronRight} />
              </button>
              {flags.map((flag) => (
                <small key={flag}>{flag}</small>
              ))}
              {typeof report === 'string' && <small className="error">{report}</small>}
              {review && (
                <span>
                  {review.points.length
                    ? tr('Метки · ') + review.points.length
                    : tr('Без технических замечаний')}
                  {review.lufs != null && ' · ' + review.lufs + ' LUFS'}
                  {review.partial && tr(' · первые 180 с')}
                </span>
              )}
              {review?.points.map((pt, index) => (
                <button key={index} onClick={() => view(pt.at)}>
                  {systemMessage(pt.label)}
                  <time>{localClock(pt.at)}</time>
                </button>
              ))}
              {take && !manualOnly && (
                <button className="dir-text" onClick={() => askDirector(reviewPrompt(p, s, take))}>
                  {tr('Сверить с замыслом у помощника')}
                </button>
              )}
            </article>
          )
        })}
      </div>
    </>
  )
}

export function Director() {
  const { p, s, w, panel, jump, open, toast, changeScene, manualOnly, askDirector } = useStudio()
  const status = filmStatus(p)
  const pilot = pilotCandidate(p)
  const [watch, setWatch] = useState(false)
  const [animaticId, setAnimaticId] = useState<string>()
  const job = animaticId && w.jobs.find((entry) => entry.id === animaticId)
  const draft = useMedia(job && job.status === 'done' ? job.output : '')
  const makingDraft = !!animaticId && (!job || job.status === 'queued' || job.status === 'running')
  const [step, setStep] = useState(
    panel?.stage === 'finish'
      ? 4
      : panel?.stage === 'check'
        ? 3
        : status.mounted
          ? 2
          : p.scenes.length
            ? 1
            : 0,
  )
  const [busy, setBusy] = useState(false)
  const [request, setRequest] = useState('')
  const take = s && (activeTake(s) || previewTake(s))
  const preview = useRef<HTMLVideoElement>(null)
  const current = s ? p.scenes.indexOf(s) : -1
  const next = p.scenes[current + 1]
  useEffect(() => {
    if (panel?.stage === 'finish') setStep(4)
    if (panel?.stage === 'check') setStep(3)
  }, [panel?.stage])
  useEffect(() => {
    const buttons = document.querySelectorAll<HTMLElement>('.dir-list>button[aria-pressed]')
    buttons[current]?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  }, [current])
  const artwork = s && thumbnail(s)
  const poster = useMedia(artwork)
  async function animatic() {
    setBusy(true)
    try {
      const reply = await submitJobs({
        kind: 'export',
        projectId: p.id,
        draft: true,
        animatic: true,
      })
      setAnimaticId(reply.ids[0])
      notifyWorkspace()
      toast(tr('Собираю аниматик. Его можно будет посмотреть здесь.'))
    } catch (e) {
      toast((e as Error).message, true)
    } finally {
      setBusy(false)
    }
  }
  const review = () => {
    preview.current?.pause()
    if (take) open({ kind: 'review', jobId: take.id, frameAt: preview.current?.currentTime || 0 })
  }
  return (
    <div className="director">
      {watch && draft && (
        <Dialog wide title={tr('Аниматик со звуком')} sub={p.name} close={() => setWatch(false)}>
          <video
            className="dir-animatic"
            aria-label={tr('Аниматик фильма')}
            controls
            playsInline
            src={draft}
          />
          {job && job.output && (
            <Button icon={Download} onClick={() => downloadExport(job.output!)}>
              {tr('Скачать аниматик')}
            </Button>
          )}
        </Dialog>
      )}
      <div className="dir-progress">
        <div role="group" aria-label={tr('Этап фильма')}>
          {stages.map((stage, index) => (
            <button
              key={stage}
              aria-label={tr(stage)}
              onClick={() => setStep(index)}
              aria-pressed={step === index}
            >
              <i>{index + 1}</i>
              {tr(stage)}
            </button>
          ))}
        </div>
        <span>
          {localClock(status.seconds).slice(0, -3)}{tr(' · В монтаже ')}{status.mounted}{tr(' из ')}{status.total}{tr(' · Утверждено ')}{status.locked}
        </span>
      </div>
      <div className="dir-grid">
        <aside className="dir-list" aria-label={tr('Планы фильма')}>
          {p.scenes.map((scene, index) => (
            <button key={scene.id} onClick={() => jump(scene.id)} aria-pressed={s?.id === scene.id}>
              <span className="dir-thumb">
                <Picture asset={thumbnail(scene) || ''} loading="lazy" />
                <small>{String(index + 1).padStart(2, '0')}</small>
              </span>
              <span>
                <b>{scene.name}</b>
                <small>
                  {localClock(activeTake(scene)?.duration || scene.seconds)}
                  {scene.takeLocked
                    ? tr(' · Утверждён')
                    : activeTake(scene)
                      ? tr(' · В монтаже')
                      : tr(' · Черновик')}
                </small>
              </span>
            </button>
          ))}
          <Button icon={Clapperboard} onClick={() => open({ kind: 'add' })}>
            {tr('Добавить план')}
          </Button>
        </aside>
        <section className="dir-canvas">
          <div className="dir-heading">
            <h3>{s?.name || p.name}</h3>
            <small>
              {p.aspectRatio || '16:9'} · {p.resolution}
            </small>
          </div>
          <div className="dir-preview">
            {take && s ? (
              <video
                key={s.id + take.id}
                ref={preview}
                src={filmUrl(p, s, take)}
                poster={poster || undefined}
                controls
                playsInline
                preload="metadata"
                aria-label={tr('Монтаж плана')}
                onError={() => toast(tr('Не удалось собрать предпросмотр плана.'), true)}
              />
            ) : artwork ? (
              <Picture asset={artwork} />
            ) : (
              <div className="dir-empty">
                <Glyph icon={Film} size={42} />
                <p>{s ? tr('Добавьте кадр для просмотра') : tr('Начните с истории или первого плана')}</p>
                <Button
                  onClick={() =>
                    open(
                      s
                        ? { kind: 'frame', slot: 'first' }
                        : { kind: manualOnly ? 'add' : 'wizardStart' },
                    )
                  }
                >
                  {s ? tr('Выбрать кадр') : manualOnly ? tr('Добавить план') : tr('Мастер контента')}
                </Button>
              </div>
            )}
          </div>
          {s && (
            <div className="dir-heading dir-controls">
              <div className="dir-actions">
                {take && (
                  <Button icon={Columns2} onClick={review}>
                    {tr('Сравнить и поправить')}
                  </Button>
                )}
                {take && (
                  <Button
                    icon={s.takeLocked ? Lock : LockOpen}
                    onClick={() =>
                      void changeScene(
                        s.id,
                        { takeId: take.id, takeLocked: !s.takeLocked, previewTakeId: undefined },
                        s.takeLocked ? 'Снято утверждение' : 'Утверждён дубль',
                        false,
                      )
                    }
                  >
                    {s.takeLocked ? tr('Снять утверждение') : tr('Утвердить')}
                  </Button>
                )}
              </div>
              {next && (
                <Button aria-label={tr('Следующий план')} icon={ArrowRight} onClick={() => jump(next.id)}>
                  {tr('Следующий')}
                </Button>
              )}
            </div>
          )}
          {s && <p className="dir-script">{s.script || tr('Пока нет описания плана')}</p>}
          {!manualOnly && (
            <form
              className="dir-say"
              onSubmit={(event) => {
                event.preventDefault()
                if (request.trim()) {
                  askDirector(
                    'Film «' +
                      p.name +
                      '» (' +
                      p.id +
                      ')' +
                      (s ? ', shot «' + s.name + '» (' + s.id + ')' : '') +
                      '. ' +
                      request.trim(),
                  )
                  setRequest('')
                }
              }}
            >
              <input
                aria-label={tr('Задача помощнику')}
                placeholder={tr('Например, приглуши музыку на реплике')}
                value={request}
                onChange={(e) => setRequest(e.target.value)}
              />
              <Button type="submit" disabled={!request.trim()} icon={Sparkles}>
                {tr('К помощнику')}
              </Button>
            </form>
          )}
        </section>
        <section className="dir-notes" key={step}>
          {step === 0 ? (
            <>
              <FilmIntent key={p.id} />
              <Button primary icon={ArrowRight} onClick={() => setStep(1)}>
                {tr('К постановке')}
              </Button>
              {!manualOnly && (
                <Button icon={WandSparkles} onClick={() => open({ kind: 'wizardStart' })}>
                  {tr('Новый фильм из идеи')}
                </Button>
              )}
              {s && (
                <Button icon={Clapperboard} onClick={() => open({ kind: 'script' })}>
                  {tr('Сценарий плана')}
                </Button>
              )}
              <Button icon={Palette} onClick={() => open({ kind: 'styles', scope: 'project' })}>
                {tr('Выбрать стиль')}
              </Button>
              <Button icon={Users} onClick={() => open({ kind: 'visuals', scope: 'project' })}>
                {tr('Проверить образы · ')}{p.visuals.length}
              </Button>
            </>
          ) : !s ? (
            <p>{tr('Сначала добавьте хотя бы один план.')}</p>
          ) : step === 1 ? (
            <Staging key={s.id} scene={s} />
          ) : step === 2 ? (
            <>
              <h3>{tr('Сначала посмотрите пробу')}</h3>
              <p className="dir-note">
                {tr('Выберите самый сложный план. Сверьте движение, речь и склейки с соседями, затем утвердите удачный дубль.')}
              </p>
              {!manualOnly && (
                <Button icon={Mic} onClick={() => open({ kind: 'batchVoice' })}>
                  {tr('Подготовить звук фильма')}
                </Button>
              )}
              {makingDraft ? (
                <Button
                  onClick={() => open({ kind: 'queue', queueTab: 'exports', jobId: animaticId })}
                >
                  {systemMessage(job && job.progress) || tr('Сборка аниматика…')}
                </Button>
              ) : (
                <Button icon={Play} disabled={busy} onClick={() => void animatic()}>
                  {busy
                    ? tr('Подготовка…')
                    : draft
                      ? tr('Обновить аниматик')
                      : tr('Собрать аниматик со звуком')}
                </Button>
              )}
              {job && job.status === 'error' && <p className="error">{systemMessage(job.error)}</p>}
              {draft && (
                <Button
                  primary
                  icon={Play}
                  onClick={() => {
                    preview.current?.pause()
                    setWatch(true)
                  }}
                >
                  {tr('Смотреть аниматик')}
                </Button>
              )}
              {pilot && !manualOnly && (
                <button className="dir-text" onClick={() => jump(pilot.scene.id)}>
                  {tr('Для пробы · ')}{pilot.scene.name} ({pilot.reasons.join(', ')})
                </button>
              )}
              {!manualOnly && (
                <Button
                  primary={!take}
                  icon={Clapperboard}
                  onClick={() => open({ kind: 'generate' })}
                >
                  {tr('Проба выбранного плана')}
                </Button>
              )}
              {take && (
                <Button primary icon={Columns2} onClick={review}>
                  {tr('Проверить этот дубль')}
                </Button>
              )}
              {!manualOnly && (
                <div className="dir-actions">
                  <Button onClick={() => open({ kind: 'batchImages' })}>{tr('Все кадры')}</Button>
                  <Button onClick={() => open({ kind: 'batchVideos' })}>{tr('Видео для фильма')}</Button>
                </div>
              )}
              <Button icon={ListChecks} onClick={() => setStep(3)}>
                {tr('Проверить фильм')}
              </Button>
              {s.direction?.purpose && <p className="dir-script">{s.direction.purpose}</p>}
              {s.direction?.beat && (
                <p className="dir-note">
                  {s.direction.at != null && localClock(s.direction.at) + ' · '}
                  {s.direction.beat}
                </p>
              )}
            </>
          ) : step === 3 ? (
            <FilmCheck key={p.updatedAt} />
          ) : (
            <>
              <Mix key={s.id} scene={s} />
              <div className="dir-actions">
                {take?.poster && (
                  <Button
                    icon={Download}
                    onClick={() => void downloadMedia(take.poster, p.name + tr(' · обложка'))}
                  >
                    {tr('Обложка плана')}
                  </Button>
                )}
                {!manualOnly && (
                  <Button onClick={() => open({ kind: 'batchVoice' })}>{tr('Языковые версии')}</Button>
                )}
              </div>
              {!status.ready && (
                <p className="dir-note">
                  {tr('Без выбранного дубля · ')}{status.total - status.mounted}{tr('. Доступна черновая сборка.')}
                </p>
              )}
              <Button primary icon={Download} onClick={() => open({ kind: 'export' })}>
                {tr('Собрать MP4')}
              </Button>
            </>
          )}
          {step === 1 && (
            <Button primary icon={ArrowRight} onClick={() => setStep(2)}>
              {tr('К пробе')}
            </Button>
          )}
          {step === 3 && (
            <Button icon={Check} onClick={() => setStep(4)}>
              {tr('К выпуску')}
            </Button>
          )}
        </section>
      </div>
    </div>
  )
}
