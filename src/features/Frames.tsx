import { systemMessage, tr } from '../i18n.ts'
import { useState } from 'react'
import { Check, Images, Pencil, RotateCcw, Sparkles, Trash2, Upload } from 'lucide-react'
import {
  emptyKey,
  frameInput,
  frameLabel,
  frameSpec,
  keyFor,
  missingFrameInput,
  replaceKey,
  selectedKeyImage,
  updateScene,
  type Keyframe,
  type FrameTarget,
} from '../model'
import { storeBlob } from '../storage'
import { clipboardFiles, storyboardImage } from '../ingest'
import { useStudio } from '../session'
import { Button, Dialog, Empty, Field, FilePick, Glyph, Picture } from '../components/UI'
import { GenerationStatus, SendingProgress } from '../components/GenerationStatus'
import { usePageLayer } from '../navigation'
import { ImageModelField } from '../components/ImageModelField'
import { PromptPreview, useGenerationPlan } from '../components/VideoPreflight'
import { SketchPad } from '../components/SketchPad'
import { failedFrameAttempt } from '../generationActivity'
import { ProjectFramePicker, SceneFrameReferences } from './ProjectFrameReferences'
import { useFrameDepth } from './useFrameDepth'

export function FramePanel({
  slot,
  title,
  sub,
  startDrawing = false,
}: {
  slot: FrameTarget
  title: string
  sub?: string
  startDrawing?: boolean
}) {
  const {
    p,
    s,
    changeProject,
    toast,
    queue,
    generationJobs,
    frameAttempts,
    catalog,
    isSubmitting,
    w,
    panel,
    open,
    close,
    manualOnly,
    imageGenerationIssue,
  } = useStudio()
  const [error, fail] = useState('')
  const [drawing, draw] = usePageLayer('frameSketch', startDrawing)
  const [pickingImage, pickImage] = usePageLayer('keyframeProjectImage', false)
  const [draft, setDraft] = useState<string>()
  const [busy, setBusy] = useState(false)
  const [view, setView] = useState<'frame' | 'depth' | 'objects'>('frame')
  const [pendingGeometry, setPendingGeometry] = useState<boolean>()
  const [pendingSmallObjects, setPendingSmallObjects] = useState<boolean>()
  const key = s && keyFor(s, slot)
  const source = key?.originalImage || (s && frameInput(s, slot)) || ''
  const geometry = !manualOnly && (pendingGeometry ?? !!key?.geometryOnly)
  const preserveSmallObjects = pendingSmallObjects ?? key?.preserveSmallObjects ?? true
  const previewObjects = geometry && preserveSmallObjects && view === 'objects'
  const lastReading = geometry && preserveSmallObjects && s
    ? w.jobs.find(j => j.projectId === p.id && j.sceneId === s.id && j.spec.slot === slot && j.spec.start === source && j.frameComposition)
    : undefined
  const composition = lastReading?.frameComposition
  const depth = useFrameDepth(geometry ? source : '', preserveSmallObjects, previewObjects, lastReading?.id)
  const depthError = geometry && !source ? tr('Для карты глубины добавьте исходный кадр.') : depth.error
  const dirty = draft != null && draft !== (key?.prompt || '')
  const job = s && generationJobs.get(s.id)?.[slot]
  const retryJobId = job?.recovery ? job.id : undefined
  const models = catalog.value?.catalog.image.filter((model) => model.configured) || []
  const modelId = (models.find((model) => model.id === w.prefs.imageModel) || models[0])?.id
  const preview = useGenerationPlan(
    JSON.stringify({
      operation: 'single', kind: 'image', projectId: p.id, sceneIds: [s?.id], revision: s?.revision,
      model: modelId, seconds: 1, slot, start: s && key && frameInput(s, slot), retryJobId,
    }),
    !!(s && key && !manualOnly && !dirty && modelId && (!job || retryJobId) && !missingFrameInput(s, slot, p)),
    JSON.stringify([p.intent, p.style, p.customStyles, p.visuals, s?.direction]),
  )
  const row = preview?.plan?.rows[0]
  if (!s) return null
  const scene = s,
    selected = selectedKeyImage(s, slot)
  if (!key)
    return (
      <Dialog wide title={title} sub={sub} close={close}>
        <Empty title={tr('Кадр больше не выбран')} />
      </Dialog>
    )
  const description = draft ?? key.prompt ?? ''
  const editing = { ...s, ...replaceKey(s, slot, { ...key, prompt: description }) }
  const spec = frameSpec(p, editing, slot)
  const issue = imageGenerationIssue || missingFrameInput(editing, slot, p)
  const attempt = job ?? failedFrameAttempt(frameAttempts, s, slot)
  const sending = isSubmitting(s.id, slot)
  const previous = panel?.jobId && w.jobs.find((j) => j.id === panel.jobId)
  const previewDepth = geometry && view === 'depth'
  const shownFrame = selected || (geometry ? source : '')
  const generating = (!!job && !retryJobId) || sending

  async function save(next: Keyframe, event: string) {
    let updated = scene
    await changeProject(
      (project) => {
        const current = project.scenes.find((sc) => sc.id === scene.id)
        if (!current || JSON.stringify(keyFor(current, slot)) !== JSON.stringify(key))
          throw Error(tr('Кадр изменился. Откройте его заново.'))
        const result = updateScene(project, scene.id, replaceKey(current, slot, next))
        updated = result.scenes.find((sc) => sc.id === scene.id)!
        return result
      },
      event,
      scene.name,
    )
    setDraft((current) => current === draft ? undefined : current)
    return updated
  }
  async function action(fn: () => Promise<void>) {
    if (busy) return
    setBusy(true)
    fail('')
    try {
      await fn()
    } catch (e) {
      fail((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  async function useImage(source: Blob | string, event: string, sketch = false) {
    const image = typeof source === 'string' ? source : await storeBlob(source, p.id)
    await save(
      {
        at: key?.at,
        id: key?.id,
        references: key?.references,
        prompt: description,
        image,
        originalImage: image,
        geometryOnly: key?.geometryOnly,
        preserveSmallObjects: key?.preserveSmallObjects,
        sketch: sketch ? image : '',
        chosen: true,
      },
      event,
    )
    if (sketch) draw(false)
    fail('')
    toast(sketch ? tr('Эскиз установлен в ключевой кадр') : tr('Кадр сохранён'))
  }
  const editor = (
    <Dialog
      wide
      className="keyframe-dialog"
      title={title}
      sub={sub}
      close={close}
      onPaste={(e) => {
        const image = clipboardFiles(e.clipboardData).find((file) => file.type.startsWith('image/'))
        if (!image) return
        e.preventDefault()
        void action(async () => useImage(await storyboardImage(image), tr('Вставлен ключевой кадр')))
      }}
      footer={
        <>
          <Button
            icon={RotateCcw}
            disabled={busy || generating || !key.originalImage || selected === key.originalImage}
            onClick={() =>
              void action(async () => {
                if (!key.originalImage) return
                await save({
                  ...key, image: key.originalImage, sketch: '', chosen: true, prompt: description,
                  geometryOnly: false, appearance: undefined, review: undefined, sourceIndex: undefined,
                }, 'Восстановлен оригинал кадра')
                setView('frame')
                toast(tr('Оригинал восстановлен'))
              })
            }
          >
            {tr('Вернуть к оригиналу')}
          </Button>
          {!manualOnly && (
            <Button
              primary
              icon={Sparkles}
              disabled={busy || generating || !!issue || (geometry && !depth.url && !depth.empty)}
              title={issue || undefined}
              onClick={() =>
                void action(async () => {
                  const latest = dirty
                    ? await save({ ...key, prompt: description }, 'Сохранено описание кадра')
                    : scene
                  const message = await queue(frameSpec(p, latest, slot), latest, { retryJobId, planToken: preview?.plan?.token })
                  if (message) fail(message)
                  else setView('frame')
                })
              }
            >
              {sending ? tr('Добавляем…') : retryJobId ? tr('Сгенерировать заново') : tr('Сгенерировать')}
            </Button>
          )}
          <Button
            icon={Check}
            primary={manualOnly}
            disabled={busy || (!selected && !dirty)}
            onClick={() =>
              void action(async () => {
                if (dirty) await save({ ...key, prompt: description }, tr('Сохранено описание кадра'))
                toast(selected ? tr('Кадр сохранён') : tr('Описание кадра сохранено'))
              })
            }
          >
            {tr('Сохранить')}
          </Button>
        </>
      }
    >
      {attempt && <GenerationStatus compact job={attempt} previousFrame={!!selected && attempt.status === 'error'} />}
      {sending && !job && <SendingProgress name={frameLabel(slot)} />}
      {previewObjects ? (
        <div className="full-media keyframe-preview depth-preview" aria-busy={!depth.url && !depth.empty && !depthError}>
          {depth.url ? <img src={depth.url} alt={composition ? tr('Расположение фигур и предметов в исходнике') : tr('Схема сцены и увеличенные детали объектов')} /> :
            <span role="status">{depth.empty ? tr('В кадре не удалось выделить детали для референса.') :
              depthError ? tr('Референс объектов недоступен') : tr('Готовим схему сцены и детали…')}</span>}
        </div>
      ) : previewDepth ? (
        <div className="full-media keyframe-preview depth-preview" aria-busy={!depth.url && !depthError}>
          {depth.url ? <img src={depth.url} alt={preserveSmallObjects ? tr('Карта глубины с силуэтами мелких объектов') : tr('Карта глубины исходного кадра')} /> :
            <span role="status">{depthError ? tr('Карта глубины недоступна') : tr('Строим карту глубины…')}</span>}
        </div>
      ) : shownFrame ? (
        <div className="full-media keyframe-preview">
          <Picture asset={shownFrame} alt={frameLabel(slot)} />
        </div>
      ) : (
        !job && <Empty title={tr('Ключевой кадр пока пуст')} />
      )}
      {!attempt && previous && previous.error && <p className="error">{systemMessage(previous.error)}</p>}
      {spec.start && spec.start !== selected && !geometry && (
        <div className="keyframe-reference">
          <Picture asset={spec.start} alt={tr('Референс для генерации')} />
          <span>{tr('Референс для генерации')}</span>
        </div>
      )}
      {!manualOnly && (
        <div className="frame-geometry">
          <label>
            <input type="checkbox" checked={geometry} disabled={busy || generating || (!source && !geometry)}
              onChange={(event) => {
                const enabled = event.currentTarget.checked
                void action(async () => {
                  setPendingGeometry(enabled)
                  setView(enabled ? 'depth' : 'frame')
                  try {
                    await save({ ...key, geometryOnly: enabled, prompt: description },
                      enabled ? tr('Включена карта глубины кадра') : tr('Выключена карта глубины кадра'))
                  } finally {
                    setPendingGeometry(undefined)
                  }
                })
              }} />
            {tr('Сохранить только геометрию')}
          </label>
          {geometry && (
            <label>
              <input type="checkbox" checked={preserveSmallObjects} disabled={busy || generating}
                onChange={(event) => {
                  const enabled = event.currentTarget.checked
                  void action(async () => {
                    setPendingSmallObjects(enabled)
                    setView('depth')
                    try {
                      await save({ ...key, preserveSmallObjects: enabled, prompt: description },
                        enabled ? tr('Включено сохранение мелких объектов') : tr('Выключено сохранение мелких объектов'))
                    } finally {
                      setPendingSmallObjects(undefined)
                    }
                  })
                }} />
              {tr('Сохранять мелкие объекты')}
            </label>
          )}
          {geometry && (
            <div className="frame-preview-tabs" role="group" aria-label={tr('Предпросмотр кадра')}>
              <button type="button" aria-pressed={!previewDepth && !previewObjects} onClick={() => setView('frame')}>{tr('Кадр')}</button>
              <button type="button" aria-pressed={previewDepth} onClick={() => setView('depth')}>{tr('Карта глубины')}</button>
              {preserveSmallObjects && <button type="button" aria-pressed={previewObjects}
                onClick={() => setView('objects')}>{tr('Объекты')}</button>}
            </div>
          )}
        </div>
      )}
      {geometry && depthError && <div className="frame-depth-error" role="alert">
        {depthError} {source && <Button onClick={depth.retry}>{tr('Повторить')}</Button>}
      </div>}
      <div className="actions key-edit-actions">
        <Button icon={Images} disabled={busy} onClick={() => pickImage(true)}>
          {tr('Выбрать кадр из проекта')}
        </Button>
        <FilePick
          accept="image/*"
          disabled={busy}
          onPick={(file) =>
            void action(async () => useImage(await storyboardImage(file), 'Загружен ключевой кадр'))
          }
        >
          <Glyph icon={Upload} />{tr(' Из файла')}
        </FilePick>
        <Button icon={Pencil} disabled={busy} onClick={() => draw(true)}>
          {tr('Нарисовать эскиз')}
        </Button>
        {(s.source || s.frames.length > 0 || s.sketch) && (
          <Button icon={Images} disabled={busy} onClick={() => open({ kind: 'sources', slot })}>
            {s.source ? tr('Из видео') : tr('Из материалов сцены')}
          </Button>
        )}
        <Button
          icon={Trash2}
          disabled={busy || (!key.image && !key.sketch && !spec.start && !description && !job)}
          onClick={() =>
            void action(async () => {
              await save({ ...emptyKey(), chosen: false }, tr('Очищен ключевой кадр'))
              if (slot !== 'first' && slot !== 'last') open({ kind: 'sources' })
              toast(tr('Кадр очищен'))
            })
          }
        >
          {tr('Очистить кадр')}
        </Button>
      </div>
      <Field label={tr('Описание кадра')}>
        <textarea
          rows={2}
          value={description}
          maxLength={12000}
          onChange={(e) => setDraft(e.target.value)}
          placeholder={tr('Уточните ракурс, позу или действие. Это описание дополняет сценарий сцены.')}
        />
      </Field>
      {geometry && preserveSmallObjects && (composition ? (
        <details className="frame-reading">
          <summary>{tr('Автоописание исходника')}</summary>
          <p>{composition.scene}</p>
          <p>{tr('Людей в сцене — ')}{composition.subjects.filter(item => item.kind === 'person').length}. {lastReading?.frameCompositionModel && tr('Модель анализа — {0}.', lastReading.frameCompositionModel)}</p>
          <ul>
            {composition.subjects.map((item, i) => (
              <li key={i}><b>{item.name}</b> — {item.pose}{tr(' Размер в исходнике ')}{((item.box[2] - item.box[0]) / 10).toFixed(1)}% × {((item.box[3] - item.box[1]) / 10).toFixed(1)}%.</li>
            ))}
          </ul>
        </details>
      ) : <p className="note">{catalog.value?.analysis.frameCompositionModel === null
        ? tr('Для автоописания подключите модель с поддержкой фото в настройках студии. Доступна генерация по карте глубины.')
        : tr('Модель анализа определит по исходнику число, позы и размер фигур. Первичный разбор оплачивается отдельно, сохранённый используется повторно.')}</p>)}
      <SceneFrameReferences scene={scene} slot={slot} />
      {!manualOnly && <ImageModelField />}
      {!manualOnly && dirty && <p className="note">{tr('Сохраните описание, чтобы проверить текст запроса.')}</p>}
      {!issue && row && <PromptPreview row={row} />}
      {!issue && (row?.reason || preview?.error) && <p role="status" className="note">{systemMessage(row?.reason || preview?.error)}</p>}
      {issue && (
        <p className="note" role="status">
          {issue}
        </p>
      )}
      {!manualOnly && retryJobId && (
        <p className="note">{tr('Повтор отправит новый платный запрос выбранной модели.')}</p>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {pickingImage && (
        <ProjectFramePicker
          close={() => pickImage(false)}
          choose={({ image }) => useImage(image, 'Выбран ключевой кадр из проекта')}
        />
      )}
    </Dialog>
  )
  return (
    <>
      {editor}
      {drawing && (
        <SketchPad
          title={tr('Эскиз ключевого кадра')}
          portrait={p.aspectRatio === '9:16'}
          initial={key.sketch}
          base={selected || spec.start}
          cancel={() => draw(false)}
          onSave={(blob) => useImage(blob, 'Сохранён эскиз ключевого кадра', true)}
        />
      )}
    </>
  )
}
