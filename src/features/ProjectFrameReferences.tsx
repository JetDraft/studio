import { byLocale, locale, localized, tr } from '../i18n.ts'
import { useEffect, useMemo, useRef, useState } from 'react'
import { Check, Images, Trash2, X } from 'lucide-react'
import { Button, Dialog, Field, Glyph, IconButton, Picture } from '../components/UI'
import { usePageLayer } from '../navigation'
import {
  frameLabel,
  frameReferencesFor,
  selectedKeyImage,
  timelineKeys,
  type FrameTarget,
  type Project,
  type Scene,
} from '../model'
import {
  assignedReferences,
  projectFrameOptions,
  setProjectFrameReference,
  type ProjectFrame,
  type ReferenceTarget,
} from '../projectFrames'
import { useStudio } from '../session'

type Choice = ReferenceTarget | 'timeline'
const targets = localized({ scene: 'Вся сцена', first: 'Начальный кадр', last: 'Конечный кадр' })
const date = byLocale(() => new Intl.DateTimeFormat(locale, {
  day: '2-digit',
  month: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  second: '2-digit',
}))

export function TimelineReferencePicker({
  scene,
  frame,
  choose,
  cancel,
  busy,
}: {
  scene?: Scene
  frame: ProjectFrame
  choose: (slot: FrameTarget) => void
  cancel: () => void
  busy: boolean
}) {
  const heading = useRef<HTMLHeadingElement>(null)
  useEffect(() => {
    heading.current?.focus({ preventScroll: true })
    heading.current?.scrollIntoView({ block: 'nearest' })
  }, [])
  useEffect(() => {
    const escape = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !busy) {
        e.preventDefault()
        cancel()
      }
    }
    window.addEventListener('keydown', escape)
    return () => window.removeEventListener('keydown', escape)
  }, [cancel, busy])
  return (
    <section
      className="timeline-reference-picker"
      aria-label={tr('Выбор кадра на таймлайне')}
      aria-busy={busy}
    >
      <div className="reference-pick-head">
        <Picture asset={frame.image} alt={frame.label} />
        <div>
          <h3 tabIndex={-1} ref={heading}>
            {scene ? tr('Выберите кадр сцены «{0}»', scene.name) : tr('Сцена удалена')}
          </h3>
          <small>{tr('Референс · ')}{frame.label}</small>
        </div>
        <Button disabled={busy} onClick={cancel}>
          {tr('Отмена')}
        </Button>
      </div>
      {scene && (
        <div className="reference-pick-keys">
          {timelineKeys(scene).map(({ slot, label, number, clock }) => (
            <button
              type="button"
              key={slot}
              disabled={busy}
              aria-label={tr('Назначить референс · ') + label}
              title={frameLabel(slot) + ' · ' + label}
              onClick={() => choose(slot)}
            >
              <Picture asset={selectedKeyImage(scene, slot)} />
              <span>
                {slot === 'first' ? tr('Начало') : slot === 'last' ? tr('Конец') : tr('Кадр ') + number}
              </span>
              <small title={tr('Таймкод от начала сцены')}>{clock}</small>
            </button>
          ))}
        </div>
      )}
    </section>
  )
}

function TargetSelect({
  value,
  change,
  label,
  currentLabel,
  disabled,
}: {
  value: Choice
  change: (v: Choice) => void
  label: string
  currentLabel?: string
  disabled?: boolean
}) {
  return (
    <select
      value={value}
      aria-label={label}
      disabled={disabled}
      onChange={(e) => change(e.target.value as Choice)}
    >
      {currentLabel && <option value={value}>{currentLabel}</option>}
      {Object.entries(targets).map(([id, name]) => (
        <option key={id} value={id}>
          {name}
        </option>
      ))}
      <option value="timeline">{tr('Выбрать на таймлайне…')}</option>
    </select>
  )
}

export function ProjectFramePicker({
  project,
  scene,
  slot,
  close,
  choose,
}: {
  project?: Project
  scene?: Scene
  slot?: FrameTarget
  close: () => void
  choose: (frame: ProjectFrame, target: Choice) => Promise<void> | void
}) {
  const { p: active, w, isSubmitting } = useStudio()
  const p = project || active
  const frames = useMemo(() => projectFrameOptions(p, w.jobs, isSubmitting), [p, w.jobs, isSubmitting])
  const [query, setQuery] = useState(''),
    [target, setTarget] = useState<Choice>('scene')
  const fixed = scene && slot && timelineKeys(scene).find((key) => key.slot === slot)
  const usedImages =
    slot && scene
      ? frameReferencesFor(scene, slot)
      : target === 'timeline'
        ? []
        : scene?.frameReferences
  const [busy, setBusy] = useState(false),
    [error, setError] = useState('')
  const search = query.trim().toLowerCase()
  const shown = frames.filter((f) => f.label.toLowerCase().includes(search))
  async function select(frame: ProjectFrame) {
    setBusy(true)
    setError('')
    try {
      await choose(frame, slot ? `key:${slot}` : target)
      close()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  function tiles(items: ProjectFrame[]) {
    return (
      <div className="project-frame-grid">
        {items.map((f) => {
          const used = usedImages?.some((r) => r.image === f.image)
          const when = f.time === undefined ? '' : date().format(f.time)
          return (
            <button
              key={f.image}
              type="button"
              className="project-frame-tile"
              disabled={busy || used}
              title={[f.label, when, used ? tr('Уже добавлен') : ''].filter(Boolean).join(' · ')}
              onClick={() => void select(f)}
            >
              <Picture asset={f.image} loading="lazy" />
              <strong>{f.label}</strong>
              {when && <small>{when}</small>}
              {used && (
                <span className="project-frame-added">
                  <Glyph icon={Check} size={13} />{tr(' Добавлен')}
                </span>
              )}
            </button>
          )
        })}
      </div>
    )
  }
  const generated = shown.filter((f) => f.time !== undefined)
  const saved = shown.filter((f) => f.time === undefined)
  return (
    <Dialog
      wide
      title={tr('Кадры из проекта')}
      sub={
        fixed && scene
          ? `${scene.name} · ${fixed.label}`
          : scene
            ? tr('Референс для сцены «{0}»', scene.name)
            : p.name
      }
      close={() => {
        if (!busy) close()
      }}
    >
      {frames.length > 0 && (
        <div className="project-frame-tools">
          <input
            type="search"
            aria-label={tr('Поиск по кадрам')}
            placeholder={tr('Найти сцену или кадр')}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
          {scene && !slot && (
            <label>
              {tr('Где использовать')}{' '}
              <TargetSelect
                label={tr('Где использовать')}
                value={target}
                change={setTarget}
                disabled={busy}
              />
            </label>
          )}
        </div>
      )}
      {generated.length > 0 && tiles(generated)}
      {saved.length > 0 && (
        <details className="project-frame-saved" open={!generated.length}>
          <summary>{tr('Сохранённые ключевые кадры · ')}{saved.length}</summary>
          {tiles(saved)}
        </details>
      )}
      {!shown.length && (
        <p className="note">
          {frames.length ? tr('Подходящих кадров нет.') : tr('В проекте пока нет готовых кадров.')}
        </p>
      )}
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
    </Dialog>
  )
}

type Assignment = ProjectFrame & { target: ReferenceTarget }

function FrameReferenceEditor({
  scene,
  reference,
  close,
}: {
  scene: Scene
  reference: Assignment
  close: () => void
}) {
  const { changeProject, toast } = useStudio()
  const [original] = useState(reference)
  const [revision] = useState(scene.revision)
  const [name, setName] = useState(original.label)
  const [image, setImage] = useState(original.image)
  const [picking, pick] = usePageLayer('replacementFrame', false)
  const [busy, setBusy] = useState(false)
  const [error, fail] = useState('')
  const destination =
    targets[original.target as keyof typeof targets] ||
    timelineKeys(scene).find((k) => 'key:' + k.slot === original.target)?.label
  async function save(remove = false) {
    setBusy(true)
    fail('')
    try {
      await changeProject(
        (project) =>
          setProjectFrameReference(
            project,
            scene.id,
            { image, label: name.trim() },
            original.target,
            remove ? undefined : original.target,
            revision,
            original,
          ),
        remove ? 'Убран кадр-референс' : 'Изменён кадр-референс',
        scene.name,
      )
      close()
      toast(remove ? tr('Кадр-референс убран') : tr('Кадр-референс сохранён'))
    } catch (e) {
      fail((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <Dialog
      wide
      title={tr('Редактировать кадр-референс')}
      sub={[scene.name, destination].filter(Boolean).join(' · ')}
      close={close}
    >
      <form
        onSubmit={(e) => {
          e.preventDefault()
          void save()
        }}
      >
        <div className="full-media reference-preview">
          <Picture asset={image} alt={name} />
        </div>
        <Field label={tr('Название референса')}>
          <input required maxLength={240} value={name} onChange={(e) => setName(e.target.value)} />
        </Field>
        <Button icon={Images} disabled={busy} onClick={() => pick(true)}>
          {tr('Заменить кадром из проекта')}
        </Button>
        {error && (
          <p role="alert" className="error">
            {error}
          </p>
        )}
        <div className="actions">
          <Button icon={Trash2} disabled={busy} onClick={() => void save(true)}>
            {tr('Убрать референс')}
          </Button>
          <Button onClick={close}>{tr('Отмена')}</Button>
          <Button primary type="submit" disabled={busy || !name.trim()}>
            {tr('Сохранить')}
          </Button>
        </div>
      </form>
      {picking && (
        <ProjectFramePicker close={() => pick(false)} choose={(f) => setImage(f.image)} />
      )}
    </Dialog>
  )
}

export function SceneFrameReferences({ scene, slot }: { scene: Scene; slot?: FrameTarget }) {
  const { changeProject, pickReferenceTarget, toast } = useStudio()
  const layer = scene.id + '/' + (slot || 'scene')
  const [picking, setPicking] = usePageLayer('pickFrame/' + layer, false),
    [editing, setEditing] = usePageLayer<Assignment | null>('editFrame/' + layer, null),
    [saving, setSaving] = useState(false)
  const keys = timelineKeys(scene)
  const exact = slot && `key:${slot}`
  const references = assignedReferences(scene).filter(
    (r) => !slot || r.target === 'scene' || r.target === slot || r.target === exact,
  )
  async function save(
    frame: ProjectFrame,
    expected: ReferenceTarget | undefined,
    target: Choice | undefined,
  ) {
    if (target === 'timeline') {
      pickReferenceTarget({
        sceneId: scene.id,
        revision: scene.revision,
        frame,
        previous: expected,
      })
      return
    }
    await changeProject(
      (project) =>
        setProjectFrameReference(project, scene.id, frame, expected, target, scene.revision),
      target ? 'Выбран кадр-референс' : 'Убран кадр-референс',
      `${scene.name} · ${frame.label}`,
    )
  }
  async function update(ref: ProjectFrame & { target: ReferenceTarget }, target?: Choice) {
    setSaving(true)
    try {
      await save(ref, ref.target, target)
    } catch (e) {
      toast((e as Error).message)
    } finally {
      setSaving(false)
    }
  }
  return (
    <section
      className="scene-frame-references"
      aria-label={slot ? tr('Референсы ключевого кадра') : tr('Кадры-референсы сцены')}
    >
      <div className="row-tools">
        <h3>{tr('Кадры-референсы')}</h3>
        <Button icon={Images} disabled={saving} onClick={() => setPicking(true)}>
          {slot ? tr('Выбрать референс из проекта') : tr('Выбрать кадр из проекта')}
        </Button>
      </div>
      {references.map((r) => (
        <div className="scene-frame-reference" key={JSON.stringify([r.image, r.target])}>
          <button
            className="reference-thumbnail"
            aria-label={tr('Редактировать кадр-референс «') + r.label + '»'}
            onClick={() => setEditing(r)}
          >
            <Picture asset={r.image} alt={r.label} />
          </button>
          <span>{r.label}</span>
          {!slot ? (
            <TargetSelect
              label={tr('Применить ') + r.label}
              value={r.target}
              currentLabel={keys.find((k) => `key:${k.slot}` === r.target)?.label}
              change={(v) => void update(r, v)}
              disabled={saving}
            />
          ) : (
            <small>
              {r.target === exact ? tr('Этот кадр') : targets[r.target as keyof typeof targets]}
            </small>
          )}
          {(!slot || r.target === exact) && (
            <IconButton
              icon={X}
              label={tr('Убрать референс ') + r.label}
              disabled={saving}
              onClick={() => void update(r)}
            />
          )}
        </div>
      ))}
      {picking && (
        <ProjectFramePicker
          scene={scene}
          slot={slot}
          close={() => setPicking(false)}
          choose={(f, target) => save(f, undefined, target)}
        />
      )}
      {editing &&
        references.some((r) => r.image === editing.image && r.target === editing.target) && (
          <FrameReferenceEditor
            key={JSON.stringify(editing)}
            scene={scene}
            reference={editing}
            close={() => setEditing(null)}
          />
        )}
    </section>
  )
}
