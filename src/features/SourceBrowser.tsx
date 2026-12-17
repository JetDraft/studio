import { tr } from '../i18n.ts'
import { useState } from 'react'
import { Check, ChevronLeft, ChevronRight, FileImage, Minus, Plus, X } from 'lucide-react'
import { Button, Empty, Glyph, IconButton, Picture } from '../components/UI'
import {
  frameLabel,
  keyFor,
  middleTarget,
  pickedKeys,
  replaceKey,
  setPickedKeys,
  timecode,
  updateScene,
  type FrameTarget,
  type Scene,
  type TimedKey,
} from '../model'
import { type SceneFrame } from '../sourceFrames'
import { useStudio } from '../session'
import { storeBlob } from '../storage'
import { FramePicture, useSceneFrames } from './SceneFrames'

const pageSize = 24
function matches(key: TimedKey, frame: SceneFrame) {
  if (key.sourceIndex !== undefined && frame.raw !== undefined) return key.sourceIndex === frame.raw
  return !!frame.image && key.image === frame.image && Math.abs(key.at - frame.at) < 0.001
}
export function SourceBrowser({ scene }: { scene: Scene }) {
  const { p, panel, point, jump, changeProject, toast, open, videoSettings } = useStudio()
  const { all: book, url, loading, error, retry } = useSceneFrames(scene)
  const { model, limit: modelLimit, minimum, slots } = videoSettings(scene)
  const [focus, setFocus] = useState<number | null>(null)
  const [busy, setBusy] = useState(false),
    [message, fail] = useState('')
  const selected = pickedKeys(scene)
  const pending = (scene.middleKeys || []).filter((frame) => !frame.image)
  const limit = Math.min(modelLimit, 8 - pending.length)
  const chosen = !slots.length
    ? []
    : scene.middleKeys !== undefined || slots.length > 1
      ? selected
      : selected.filter((k) => slots.length && k.image === scene.keys.first.image).slice(0, 1)
  const index = Math.min(
    Math.max(0, book.count - 1),
    focus ??
      book.fromTime(
        panel?.slot === 'last'
          ? scene.seconds
          : point.id === scene.id
            ? scene.seconds * point.fraction
            : 0,
      ),
  )
  const active = book.count ? book.get(index) : undefined
  const page = Math.floor(index / pageSize)
  function preview(i: number) {
    setFocus(i)
    jump(scene.id, Math.min(0.999999, book.get(i).at / scene.seconds))
  }
  async function materialize(frame: SceneFrame): Promise<TimedKey> {
    let image = frame.image
    if (!image) {
      const result = await fetch(url + '/frames/' + frame.raw)
      if (!result.ok) throw Error(tr('Не удалось извлечь кадр из видео.'))
      image = await storeBlob(await result.blob(), p.id)
    }
    return {
      image,
      originalImage: image,
      sketch: frame.kind === 'sketch' ? image : '',
      chosen: true,
      at: frame.at,
      sourceIndex: frame.raw,
    }
  }
  async function change(make: () => Promise<Partial<Scene>>, event: string) {
    if (busy) return
    setBusy(true)
    fail('')
    try {
      const patch = await make()
      await changeProject(
        (project) => {
          const current = project.scenes.find((s) => s.id === scene.id)
          if (!current || current.revision !== scene.revision)
            throw Error(tr('Сцена изменилась. Повторите выбор.'))
          return updateScene(project, scene.id, patch)
        },
        event,
        scene.name,
      )
    } catch (e) {
      fail((e as Error).message)
      return false
    } finally {
      setBusy(false)
    }
    return true
  }
  function remove(i: number) {
    return change(
      async () => setPickedKeys(chosen.filter((_, n) => n !== i), pending),
      'Изменены кадры для видео',
    )
  }
  function toggle(frame: SceneFrame) {
    const i = chosen.findIndex((k) => matches(k, frame))
    if (i >= 0) return remove(i)
    if (chosen.length >= limit) return
    return change(
      async () => setPickedKeys([...chosen, await materialize(frame)], pending),
      'Отмечен кадр для видео',
    )
  }
  async function assign(slot: FrameTarget) {
    if (!active) return
    const ok = await change(
      async () =>
        replaceKey(scene, slot, {
          ...(await materialize(active)),
          prompt: keyFor(scene, slot)?.prompt,
          id: keyFor(scene, slot)?.id,
          references: keyFor(scene, slot)?.references,
        }),
      'Установлен ключевой кадр',
    )
    if (ok) {
      toast(tr('Кадр установлен'))
      open({ kind: 'frame', slot })
    }
  }
  return (
    <section className="source-browser">
      <div className="row-tools frame-selection-info">
        <div>
          <strong>
            {slots.length
              ? tr('Для видео · ') + chosen.length + tr(' из ') + limit
              : tr('Модель использует исходное видео')}
          </strong>
          <small>
            {model?.label || tr('Видеомодель')}
            {limit > 0 && tr(' · минимум ') + minimum}
          </small>
        </div>
        <Button onClick={() => open({ kind: 'generate' })}>{tr('Выбрать модель')}</Button>
      </div>
      {chosen.length > 0 && (
        <div className="picked-strip" aria-label={tr('Отмеченные кадры по порядку')}>
          {chosen.map((key, i) => {
            const target = scene.middleKeys?.includes(key)
              ? middleTarget(key)
              : i === 0 && key.image === scene.keys.first.image
                ? 'first'
                : 'last'
            return (
              <div className="picked-item" key={key.id || i}>
                <button
                  type="button"
                  disabled={busy}
                  title={frameLabel(target) + ' · ' + timecode(key.at)}
                  aria-label={tr('Редактировать кадр ') + (i + 1)}
                  onClick={() => open({ kind: 'frame', slot: target })}
                >
                  <Picture asset={key.image} />
                  <span>{i + 1}</span>
                </button>
                <button
                  type="button"
                  className="unpick"
                  disabled={busy}
                  aria-label={tr('Снять отметку с кадра ') + (i + 1)}
                  onClick={() => void remove(i)}
                >
                  <Glyph icon={X} size={12} />
                </button>
              </div>
            )
          })}
        </div>
      )}
      {chosen.length > limit && <p className="error">{tr('Для этой модели снимите лишние отметки.')}</p>}
      {loading && (
        <p className="note" role="status">
          {tr('Читаем кадры видео…')}
        </p>
      )}
      {error && (
        <p className="error">
          {error} <button onClick={retry}>{tr('Повторить')}</button>
        </p>
      )}
      {active ? (
        <div className="source-layout">
          <div>
            <div className="source-preview">
              <FramePicture frame={active} url={url} alt={tr('Кадр сцены')} />
            </div>
            <div className="source-position">
              <span>
                {tr('Кадр ')}<b>{index + 1}</b>{tr(' из ')}{book.count}
              </span>
              <small>{timecode(active.at)}</small>
              <div className="frame-step">
                <IconButton
                  icon={ChevronLeft}
                  label={tr('Предыдущий кадр')}
                  disabled={!index}
                  onClick={() => preview(index - 1)}
                />
                <IconButton
                  icon={ChevronRight}
                  label={tr('Следующий кадр')}
                  disabled={index + 1 >= book.count}
                  onClick={() => preview(index + 1)}
                />
              </div>
            </div>
            <div className="actions source-pick">
              <Button
                primary
                icon={chosen.some((k) => matches(k, active)) ? Minus : Plus}
                disabled={
                  busy || (!chosen.some((k) => matches(k, active)) && chosen.length >= limit)
                }
                onClick={() => void toggle(active)}
              >
                {chosen.some((k) => matches(k, active)) ? tr('Снять отметку') : tr('Включить в видео')}
              </Button>
              {panel?.slot && (
                <Button disabled={busy} onClick={() => void assign(panel.slot!)}>
                  {panel.slot === 'first'
                    ? tr('В начальный кадр')
                    : panel.slot === 'last'
                      ? tr('В конечный кадр')
                      : tr('Заменить кадр')}
                </Button>
              )}
            </div>
          </div>
          <div>
            <div className="source-grid" aria-label={tr('Кадры внутри сцены')}>
              {Array.from({ length: Math.min(pageSize, book.count - page * pageSize) }, (_, n) => {
                const i = page * pageSize + n,
                  frame = book.get(i),
                  mark = chosen.findIndex((k) => matches(k, frame))
                return (
                  <div className={'frame-tile' + (mark >= 0 ? ' in-video' : '')} key={i}>
                    <button
                      aria-label={tr('Просмотреть кадр ') + (i + 1)}
                      aria-pressed={index === i}
                      title={timecode(frame.at)}
                      onClick={() => preview(i)}
                    >
                      <FramePicture frame={frame} url={url} thumb />
                      <small>{i + 1}</small>
                    </button>
                    <button
                      className="frame-check"
                      aria-label={tr('Кадр ') + (i + 1) + tr(' в видео')}
                      aria-pressed={mark >= 0}
                      disabled={busy || (mark < 0 && chosen.length >= limit)}
                      onClick={() => void toggle(frame)}
                    >
                      <Glyph icon={mark < 0 ? Plus : Check} size={13} />
                    </button>
                  </div>
                )
              })}
            </div>
            {book.count > pageSize && (
              <div className="source-pages">
                <Button
                  disabled={!page}
                  onClick={() => preview((page - 1) * pageSize)}
                  icon={ChevronLeft}
                >
                  {tr('Назад')}
                </Button>
                <span>
                  {page * pageSize + 1}–{Math.min(book.count, (page + 1) * pageSize)}{tr(' из')}{' '}
                  {book.count}
                </span>
                <Button
                  disabled={(page + 1) * pageSize >= book.count}
                  onClick={() => preview((page + 1) * pageSize)}
                  icon={ChevronRight}
                >
                  {tr('Дальше')}
                </Button>
              </div>
            )}
          </div>
        </div>
      ) : (
        !loading && <Empty icon={FileImage} title={tr('В сцене пока нет кадров для отбора')} />
      )}
      {message && (
        <p className="error" role="alert">
          {message}
        </p>
      )}
    </section>
  )
}
