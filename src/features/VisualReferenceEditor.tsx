import { localized, tr } from '../i18n.ts'
import { useId, useRef, useState, type FormEvent } from 'react'
import { Check, ImagePlus, Pencil, Sparkles, Trash2, ZoomIn } from 'lucide-react'
import { currentFrame, uid, updateScene, type Look, type Project, type Visual } from '../model'
import { useStudio } from '../session'
import { usePageLayer } from '../navigation'
import { submitJobs } from '../api'
import { storeBlob } from '../storage'
import { clipboardFiles, storyboardImage } from '../ingest'
import { editVisual } from '../visualReferences'
import { failedReference, sendingReference } from '../referenceSubmissions'
import { ImageModelField } from '../components/ImageModelField'
import { SketchPad } from '../components/SketchPad'
import { Button, Dialog, Field, FilePick, Glyph, Picture } from '../components/UI'
import { ProjectFramePicker } from './ProjectFrameReferences'

type CreationMethod = 'text' | 'sketch' | 'reference'

const lookGuidance: Record<Visual['kind'], string> = localized({
  Персонаж: 'Анфас, три четверти и профиль. Все три вида в полный рост на одном белом фоне.',
  Фон: 'Пустая локация с её освещением и обстановкой, без людей и посторонних предметов.',
  Реквизит: 'Один предмет целиком на белом фоне.',
})

export function VisualReferenceEditor({
  project: p,
  visual,
  look,
  sceneId,
  entry,
  waiting,
  close,
  remove,
}: {
  project: Project
  visual?: Visual
  look?: Look
  sceneId?: string
  entry: string
  waiting: boolean
  close: () => void
  remove: () => void
}) {
  const {
    p: activeProject,
    s: activeScene,
    w,
    catalog,
    generationQueued,
    manualOnly,
    imageGenerationIssue,
    changeProject,
    toast,
  } = useStudio()
  const s = p.id === activeProject.id ? activeScene : undefined
  // Keep the version the author opened even if another tab edits it during this session.
  const [original] = useState(() =>
    visual && look ? { name: visual.name, kind: visual.kind, look } : undefined,
  )
  const [name, setName] = useState(visual?.name || '')
  const [kind, setKind] = useState<Visual['kind']>(visual?.kind || 'Персонаж')
  const [description, describe] = useState(
    () =>
      look?.description ??
      (look &&
        w.jobs.find((j) => j.projectId === p.id && j.spec.lookName && j.output === look.image)?.spec
          .script) ??
      '',
  )
  const [image, setImage] = useState(look?.image || '')
  const [method, setMethod] = useState<CreationMethod>(look?.image ? 'reference' : 'text')
  const [sketch, setSketch] = useState('')
  const [zoomed, zoom] = usePageLayer('visualImagePreview', false)
  const [picking, pick] = usePageLayer('visualFramePicker', false)
  const [drawing, draw] = usePageLayer('visualSketch', false)
  const [busy, setBusy] = useState(false)
  const [inQueue, queue] = useState(false)
  const [error, fail] = useState('')
  const lock = useRef(false)
  const formId = useId()
  const showImageSource = manualOnly || method === 'reference'
  const previewImage = showImageSource ? image : original?.look.image
  const imageToSave = previewImage || (manualOnly && s ? s.keys.first.image || currentFrame(s, 0) : '')
  const savePhoto = !manualOnly && method === 'reference' && (!original || image !== original.look.image)
  const reference = method === 'sketch' ? sketch : method === 'reference' ? image : ''
  const canGenerate = !imageGenerationIssue && !!(method === 'text' ? description.trim() : reference)
  const title = visual ? tr('Редактировать референс') : tr('Новый референс')

  function choosePhoto(asset: string, suggestedName: string) {
    setImage(asset)
    if (!manualOnly) setMethod('reference')
    if (!visual) setName((current) => current.trim() ? current : suggestedName.trim().slice(0, 160))
  }
  async function upload(file: File) {
    if (lock.current) return
    lock.current = true
    setBusy(true)
    fail('')
    try {
      const asset = await storeBlob(await storyboardImage(file), p.id)
      choosePhoto(asset, file.name.replace(/\.[^.]+$/, ''))
    } catch (e) {
      fail((e as Error).message)
    } finally {
      lock.current = false
      setBusy(false)
    }
  }
  async function save(event: FormEvent) {
    event.preventDefault()
    const generating = !manualOnly && (event.nativeEvent as SubmitEvent).submitter?.getAttribute('value') === 'generate'
    if (busy || lock.current || (generating && !canGenerate)) return
    lock.current = true
    setBusy(true)
    fail('')
    try {
      const objectName = name.trim()
      if (!objectName) throw Error(tr('Укажите название референса.'))
      if (generating) {
        const models = (catalog.value?.catalog.image || []).filter((m) => m.configured)
        const model = models.find((m) => m.id === w.prefs.imageModel) || models[0]
        if (imageGenerationIssue || !model)
          throw Error(imageGenerationIssue || tr('Выберите модель изображений.'))
        queue(true)
        const receipt = await submitJobs(
          {
            operation: 'look',
            kind: 'image',
            model: model.id,
            projectId: p.id,
            sceneId,
            visualId: visual?.id || '',
            replaceLookId: original?.look.id,
            expected: original,
            objectName,
            objectKind: kind,
            lookName: original?.look.name || 'Основной образ',
            description: description.trim(),
            reference,
          },
          (requestId) =>
            sendingReference({ id: entry, projectId: p.id, name: objectName, sceneId, requestId }),
        )
        await generationQueued(receipt)
      } else {
        if (!imageToSave) throw Error(tr('Добавьте изображение для референса.'))
        const id = uid()
        const next = {
          id: original?.look.id || uid(),
          name: original?.look.name || 'Основной образ',
          image: imageToSave,
          description: description.trim(),
        }
        await changeProject(
          (project) => {
            if (visual && original)
              return editVisual(project, visual.id, original, {
                name: objectName,
                kind,
                look: next,
              })
            const updated = {
              ...project,
              visuals: [...project.visuals, { id, name: objectName, kind, looks: [next] }],
            }
            if (!sceneId) return updated
            const scene = project.scenes.find((sc) => sc.id === sceneId)
            if (!scene) throw Error(tr('Сцена уже удалена.'))
            return updateScene(updated, sceneId, { bindings: { ...scene.bindings, [id]: next.id } })
          },
          visual ? 'Изменён референс' : 'Добавлен визуальный объект',
          objectName,
          p.id,
        )
        toast(tr('Референс сохранён'))
      }
      close()
    } catch (e) {
      if (generating) failedReference(entry)
      const message = (e as Error).message
      fail(message)
      toast(message)
    } finally {
      lock.current = false
      setBusy(false)
      queue(false)
    }
  }
  if (inQueue || waiting) return null
  return (
    <Dialog
      wide
      title={title}
      sub={visual ? `${p.name} · ${visual.name}` : p.name}
      close={close}
      onPaste={(e) => {
        const image = clipboardFiles(e.clipboardData).find((file) => file.type.startsWith('image/'))
        if (!image) return
        e.preventDefault()
        void upload(image)
      }}
      footer={
        <>
          {visual && (
            <Button className="danger" icon={Trash2} disabled={busy} onClick={remove}>
              {tr('Удалить референс')}
            </Button>
          )}
          <Button onClick={close}>{tr('Отмена')}</Button>
          {(manualOnly || original || savePhoto) && (
            <Button
              primary={manualOnly || savePhoto}
              form={formId}
              type="submit"
              value="save"
              formNoValidate
              icon={Check}
              disabled={busy || !imageToSave}
            >
              {manualOnly ? tr('Сохранить') : savePhoto ? tr('Сохранить фото') : tr('Сохранить данные')}
            </Button>
          )}
          {!manualOnly && (
            <Button
              primary={!savePhoto}
              form={formId}
              type="submit"
              value="generate"
              icon={Sparkles}
              disabled={busy || !canGenerate}
            >
              {tr('Сгенерировать')}
            </Button>
          )}
        </>
      }
    >
      <form className="visual-reference-form" id={formId} onSubmit={save}>
        {previewImage && (
          <button
            type="button"
            className="full-media reference-preview"
            aria-label={tr('Увеличить изображение')}
            title={tr('Увеличить изображение')}
            onClick={() => zoom(true)}
          >
            <Picture asset={previewImage} alt={name || tr('Референс')} />
            <span className="reference-zoom-icon"><Glyph icon={ZoomIn} /></span>
          </button>
        )}
        <div className="fields-2">
          <Field label={tr('Название референса')}>
            <input
              required
              maxLength={160}
              value={name}
              onChange={(e) => setName(e.target.value)}
            />
          </Field>
          <Field label={tr('Тип')}>
            <select value={kind} onChange={(e) => setKind(e.target.value as Visual['kind'])}>
              {['Персонаж', 'Фон', 'Реквизит'].map((type) => (
                <option key={type} value={type}>{tr(type)}</option>
              ))}
            </select>
          </Field>
        </div>
        <div className="reference-creation">
          {!manualOnly && (
            <Field label={tr('Способ создания')}>
              <select value={method} disabled={busy} onChange={(e) => setMethod(e.target.value as CreationMethod)}>
                <option value="text">{tr('По описанию')}</option>
                <option value="sketch">{tr('По эскизу')}</option>
                <option value="reference">{tr('По референсу')}</option>
              </select>
            </Field>
          )}
          {(manualOnly || method !== 'sketch') && (
            <div className="reference-source">
              <FilePick accept="image/*" disabled={busy} onPick={upload}>
                <Glyph icon={ImagePlus} /> {showImageSource && image ? tr('Заменить изображение') : tr('Загрузить изображение')}
              </FilePick>
              <Button icon={ImagePlus} disabled={busy} onClick={() => pick(true)}>
                {tr('Выбрать кадр из проекта')}
              </Button>
            </div>
          )}
        </div>
        {manualOnly && !image && s && (
          <p className="note">{tr('Можно сохранить текущий кадр сцены как референс.')}</p>
        )}
        {!manualOnly && method === 'sketch' && (
          <div className="look-reference">
            {sketch && <Picture asset={sketch} alt={tr('Эскиз')} />}
            <Button icon={Pencil} onClick={() => draw(true)}>
              {sketch ? tr('Править эскиз') : tr('Нарисовать эскиз')}
            </Button>
          </div>
        )}
        <Field label={tr('Описание референса')}>
          <textarea
            rows={3}
            maxLength={12000}
            value={description}
            required={!manualOnly && method === 'text'}
            placeholder={method === 'reference' ? tr('Уточните, что взять из исходного изображения') : undefined}
            onChange={(e) => describe(e.target.value)}
          />
        </Field>
        {!manualOnly && (
          <>
            <p className="note">{savePhoto && image
              ? kind === 'Фон'
                ? tr('«Сохранить фото» использует снимок как ориентир для планировки и окружения сцены.')
                : tr('«Сохранить фото» добавит исходное изображение как референс без генерации.')
              : lookGuidance[kind]}</p>
            <ImageModelField />
            {imageGenerationIssue && <p className="note">{imageGenerationIssue}</p>}
          </>
        )}
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
      </form>
      {zoomed && previewImage && (
        <Dialog title={tr('Просмотр референса')} close={() => zoom(false)}>
          <Picture asset={previewImage} className="reference-image-viewer" alt={name || tr('Референс')} />
        </Dialog>
      )}
      {picking && (
        <ProjectFramePicker project={p} close={() => pick(false)} choose={(frame) => choosePhoto(frame.image, frame.label)} />
      )}
      {drawing && (
        <SketchPad
          title={tr('Эскиз референса')}
          initial={sketch}
          base={image}
          cancel={() => draw(false)}
          onSave={async (blob) => {
            setSketch(await storeBlob(blob, p.id))
            draw(false)
          }}
        />
      )}
    </Dialog>
  )
}
