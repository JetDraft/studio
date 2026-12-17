import { byLocale, locale, tr } from '../i18n.ts'
import { api, ApiError, submitJobs, upload } from '../api'
import { currentPage, navigate, openCatalog, openProject, openProjectImport, usePageLayer } from '../navigation'
import { useEffect, useRef, useState } from 'react'
import {
  ArrowDown,
  ArrowRight,
  ArrowUp,
  Check,
  FileText,
  Film,
  FolderInput,
  FolderOpen,
  FolderPlus,
  Import,
  LoaderCircle,
  PencilLine,
  Plus,
  Scissors,
  Search,
  Settings2,
  Sparkles,
  Trash2,
  Upload,
} from 'lucide-react'
import {
  activeTake,
  blankProject,
  projectStyleDefaults,
  blankScene,
  appendLog,
  currentFrame,
  defaultWorkMode,
  modes,
  moveScene,
  number,
  secondsText,
  sliceScene,
  splitScene,
  updateProject,
  type Mode,
  type Project,
  type WorkMode,
  type ProjectFolder,
  uid,
} from '../model'
import { importProject } from '../storage'
import { SpeechLanguage } from '../components/SpeechLanguage'
import { FilmFormat, type FilmRatio } from '../components/FilmFormat'
import { WorkModeSelect } from '../components/WorkModeSelect'
import { ProviderModelFields } from '../components/ProviderModelFields'
import { ProjectFolderGroup } from '../components/ProjectFolderGroup'
import { groupProjects } from '../projectFolders'
import {
  chooseVideoModel,
  durationLimit,
  modelsForWorkMode,
  suggestedSeconds,
} from '../videoGeneration'

import { useStudio } from '../session'
import {
  Button,
  Dialog,
  Empty,
  Field,
  FilePick,
  Glyph,
  IconButton,
  Picture,
} from '../components/UI'

type DeletionPreview = {
  name: string
  files: number
  bytes: number
  shared: number
  jobs: number
  running: number
  token: string
}

function DeleteProject({ id, name, cancel }: { id: string; name: string; cancel: () => void }) {
  const { p, refresh, toast } = useStudio()
  const path = 'projects/' + encodeURIComponent(id)
  const [preview, setPreview] = useState<DeletionPreview>()
  const [error, setError] = useState('')
  const [reload, setReload] = useState(0)
  const [busy, setBusy] = useState(false)
  const sending = useRef(false)
  useEffect(() => {
    let alive = true
    async function read() {
      try {
        const info = await api<DeletionPreview>(path + '/deletion')
        if (!alive) return
        setPreview(info)
      } catch (e) {
        if (alive) setError((e as Error).message)
      }
    }
    void read()
    return () => {
      alive = false
    }
  }, [path, reload])
  const dismiss = () => {
    if (!sending.current) cancel()
  }
  async function remove() {
    if (!preview || sending.current) return
    sending.current = true
    setBusy(true)
    setError('')
    try {
      const result = await api<{ pendingFiles: number }>(path, { token: preview.token }, 'DELETE')
      try {
        sessionStorage.removeItem('kontrplan.cursor.' + id)
        localStorage.removeItem('kontrplan.timeline.mode.' + id)
      } catch {
        /* Browser storage is optional. */
      }
      if (p.id === id) openCatalog()
      await refresh()
      cancel()
      toast(
        result.pendingFiles
          ? tr('Проект удалён. Занятые файлы будут удалены после освобождения.')
          : tr('Проект удалён'),
      )
    } catch (e) {
      setError((e as Error).message)
      if (e instanceof ApiError && e.status === 409) {
        setPreview(undefined)
        setReload((i) => i + 1)
      }
    } finally {
      sending.current = false
      setBusy(false)
    }
  }
  return (
    <Dialog title={tr('Удалить проект?')} close={dismiss}>
      <p className="delete-project-info">
        {tr('Проект «')}{preview?.name || name}{tr('», его сцены, задания и файлы будут удалены из хранилища JetDraft. Восстановить проект можно из заранее скачанного пакета.')}
      </p>
      {preview ? (
        <p className="delete-project-info">
          {tr('Медиафайлов к удалению — ')}{preview.files}
          {preview.bytes > 0 &&
            ' (' +
              (preview.bytes / 1048576).toLocaleString(locale, { maximumFractionDigits: 1 }) +
              tr(' МБ)')}
          {tr('. Заданий — ')}{preview.jobs}.
          {preview.shared > 0 &&
            tr(' Общие файлы останутся в других проектах (') + preview.shared + ').'}
        </p>
      ) : (
        !error && <p role="status">{tr('Проверяем файлы проекта…')}</p>
      )}
      {!!preview?.running && (
        <p role="status" className="note">
          {tr('Выполняющиеся задания будут остановлены в студии. Их файлы удалятся после остановки.')}
        </p>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <div className="actions">
        <Button autoFocus disabled={busy} onClick={dismiss}>
          {tr('Отмена')}
        </Button>
        {!preview && error && (
          <Button
            onClick={() => {
              setError('')
              setReload((i) => i + 1)
            }}
          >
            {tr('Обновить')}
          </Button>
        )}
        <Button className="destructive" icon={Trash2} disabled={busy || !preview} onClick={remove}>
          {busy ? tr('Удаляем…') : tr('Удалить проект и файлы')}
        </Button>
      </div>
    </Dialog>
  )
}

export function FolderSelect({ folders, value, change }: {
  folders: ProjectFolder[]; value: string; change: (id: string) => void
}) {
  return <Field label={tr('Папка')}>
    <select value={value} onChange={(e) => change(e.target.value)}>
      <option value="">{tr('Без папки')}</option>
      {folders.map((folder) => <option key={folder.id} value={folder.id}>{folder.name}</option>)}
    </select>
  </Field>
}

function FolderEditor({ folder, close }: { folder?: ProjectFolder; close: () => void }) {
  const { commit, toast } = useStudio()
  const [name, setName] = useState(folder?.name || '')
  const [removing, setRemoving] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function save() {
    if (busy || (!removing && !name.trim())) return
    setBusy(true)
    setError('')
    const id = folder?.id || uid()
    try {
      await commit((workspace) => {
        const folders = workspace.projectFolders || []
        if (folder && !folders.some((item) => item.id === id)) throw Error(tr('Папка уже удалена.'))
        if (removing) return {
          ...workspace,
          projectFolders: folders.filter((item) => item.id !== id),
          projects: workspace.projects.map((project) => project.folderId === id ? { ...project, folderId: undefined } : project),
        }
        const next = { id, name: name.trim() }
        return { ...workspace, projectFolders: folder ? folders.map((item) => item.id === id ? { ...item, ...next } : item) : [...folders, next] }
      })
      toast(removing ? tr('Папка удалена') : folder ? tr('Папка переименована') : tr('Папка создана'))
      close()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  return <Dialog title={removing ? tr('Удалить папку?') : folder ? tr('Переименовать папку') : tr('Новая папка')}
    sub={removing ? folder?.name : undefined} close={() => { if (!busy) close() }}>
    <form onSubmit={(e) => { e.preventDefault(); void save() }}>
      {removing ? <><p>{tr('Проекты из этой папки перейдут в раздел «Без папки» и сохранят связанные материалы.')}</p>
        {folder?.content && <p>{tr('Общая библиотека этой папки будет удалена.')}</p>}</> :
        <Field label={tr('Название папки')}>
          <input autoFocus required maxLength={100} value={name} disabled={busy} onChange={(e) => setName(e.target.value)} />
        </Field>}
      {error && <p className="error" role="alert">{error}</p>}
      <div className="actions">
        {folder && !removing && <Button icon={Trash2} disabled={busy} onClick={() => setRemoving(true)}>{tr('Удалить папку')}</Button>}
        <Button disabled={busy} onClick={() => removing ? setRemoving(false) : close()}>{tr('Отмена')}</Button>
        <Button type="submit" primary={!removing} className={removing ? 'destructive' : ''} disabled={busy || (!removing && !name.trim())}>
          {removing ? tr('Удалить папку') : folder ? tr('Сохранить') : tr('Создать папку')}
        </Button>
      </div>
    </form>
  </Dialog>
}

function MoveProject({ project, close }: { project: Project; close: () => void }) {
  const { w, commit, toast } = useStudio()
  const [folderId, setFolderId] = useState(project.folderId || '')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function move() {
    if (busy) return
    setBusy(true)
    setError('')
    try {
      await commit((workspace) => {
        if (!workspace.projects.some((item) => item.id === project.id)) throw Error(tr('Проект уже удалён.'))
        return updateProject(workspace, project.id, (item) => ({ ...item, folderId: folderId || undefined }))
      })
      toast(tr('Проект перемещён'))
      close()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  return <Dialog title={tr('Переместить проект')} sub={project.name} close={() => { if (!busy) close() }}>
    <form onSubmit={(e) => { e.preventDefault(); void move() }}>
      <fieldset disabled={busy}>
        <FolderSelect folders={w.projectFolders || []} value={folderId} change={setFolderId} />
      </fieldset>
      {error && <p className="error" role="alert">{error}</p>}
      <div className="actions">
        <Button disabled={busy} onClick={close}>{tr('Отмена')}</Button>
        <Button primary type="submit" disabled={busy || folderId === (project.folderId || '')}>{tr('Переместить')}</Button>
      </div>
    </form>
  </Dialog>
}

function ProjectSettings({ project, close }: { project: Project; close: () => void }) {
  const { changeProject, toast } = useStudio()
  const [title, setTitle] = useState(project.name)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const name = title.trim()

  async function save() {
    if (busy || !name || name === project.name) return
    setBusy(true)
    setError('')
    try {
      await changeProject((item) => ({ ...item, name }), 'Изменено название проекта', name, project.id)
      toast(tr('Название проекта сохранено'))
      close()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog title={tr('Настройки проекта')} close={() => { if (!busy) close() }}>
      <form onSubmit={(e) => { e.preventDefault(); void save() }}>
        <Field label={tr('Название проекта')}>
          <input autoFocus required maxLength={160} value={title} disabled={busy}
            onChange={(e) => setTitle(e.target.value)} />
        </Field>
        {project.wizard && (
          <Button icon={FileText} disabled={busy} onClick={() => navigate({ projectId: project.id, section: { kind: 'wizard' } })}>
            {tr('Сценарий и материалы мастера')}
          </Button>
        )}
        {error && <p className="error" role="alert">{error}</p>}
        <div className="actions">
          <Button disabled={busy} onClick={close}>{tr('Отмена')}</Button>
          <Button primary icon={Check} type="submit" disabled={busy || !name || name === project.name}>
            {busy ? tr('Сохраняем…') : tr('Сохранить название')}
          </Button>
        </div>
      </form>
    </Dialog>
  )
}

const projectSortKey = 'kontrplan.project-sort.v1'
type ProjectSort = 'oldest' | 'newest'

function projectCreated(project: Project) {
  return project.created > 0 ? project.created : project.updatedAt || 0
}

export function Projects() {
  const { w, commit, open, toast, manualOnly, openingProject } = useStudio(),
    [q, setQ] = useState(''),
    [sort, setSort] = useState<ProjectSort>(() => {
      try { return localStorage.getItem(projectSortKey) === 'newest' ? 'newest' : 'oldest' }
      catch { return 'oldest' }
    }),
    [removing, setRemoving] = usePageLayer<{ id: string; name: string } | undefined>('deleteProject', undefined),
    [editingFolder, setEditingFolder] = usePageLayer<{ id?: string } | null>('projectFolder', null),
    [editingProject, setEditingProject] = usePageLayer<string | null>('projectSettings', null),
    [moving, setMoving] = usePageLayer<string | null>('moveProject', null),
    [busy, setBusy] = useState(false),
    [error, setError] = useState('')
  const search = q.trim().toLowerCase()
  const direction = sort === 'newest' ? -1 : 1
  const matches = w.projects.filter((v) => v.name.toLowerCase().includes(search))
    .sort((a, b) => direction * (projectCreated(a) - projectCreated(b)))
  const { folders, unfiled } = groupProjects(w.projectFolders || [], matches)
  const folder = w.projectFolders?.find((item) => item.id === editingFolder?.id)
  const projectToMove = w.projects.find((project) => project.id === moving)
  const projectToEdit = w.projects.find((project) => project.id === editingProject)
  async function load(file: File) {
    setBusy(true)
    try {
      const project = await importProject(file, manualOnly)
      await commit((v) =>
        appendLog(
          { ...v, projects: [...v.projects, project], active: project.id },
          project.id,
          'Импортирован пакет проекта',
        ),
      )
      openProject(project.id)
      toast(tr('Проект открыт'))
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  function projectRows(projects: Project[]) {
    return projects.map((v) => (
      <div className="project-row" key={v.id}>
        <button className="project-item" onClick={() => {
          openProject(v.id)
          if (w.active !== v.id) void commit((w) => ({ ...w, active: v.id })).catch(() => {})
        }}>
          <Picture asset={v.scenes[0] && currentFrame(v.scenes[0], 0)} />
          <span>
            <strong>{v.name}</strong>
            <small>
              {v.wizard && !v.wizard.approvedAt ? tr('Черновик мастера') : modes[v.mode]}{tr(' · Сцен ')}{v.scenes.length} ·{' '}
              {secondsText(v.scenes.reduce((total, scene) => total + (activeTake(scene)?.duration ?? scene.seconds), 0))}
            </small>
            <small>{projectDate(v.updatedAt ?? v.created)}</small>
          </span>
          <Glyph icon={v.id === w.active ? Check : ArrowRight} />
        </button>
        {!!folders.length && <IconButton icon={FolderInput} label={tr('Переместить проект «') + v.name + '»'} onClick={() => setMoving(v.id)} />}
        <IconButton icon={Settings2} label={tr('Настройки проекта «') + v.name + '»'} onClick={() => setEditingProject(v.id)} />
        <IconButton icon={Trash2} className="remove-project" label={tr('Удалить проект «') + v.name + '»'}
          onClick={() => setRemoving({ id: v.id, name: v.name })} />
      </div>
    ))
  }
  return (
    <>
      <div className="projects-toolbar">
        <div className="chips">
          <Button primary icon={Plus} onClick={() => open({ kind: 'new' })}>{tr('Новый проект')}</Button>
          {!manualOnly && <Button icon={Film} onClick={() => open({kind:'wizardStart'})}>{tr('Фильм из идеи')}</Button>}
          <Button icon={FolderPlus} onClick={() => setEditingFolder({})}>{tr('Новая папка')}</Button>
        </div>
        <div className="project-filters">
          <select
            aria-label={tr('Сортировка проектов по дате создания')}
            title={tr('По дате создания')}
            value={sort}
            onChange={(e) => {
              const order = e.target.value as ProjectSort
              setSort(order)
              try { localStorage.setItem(projectSortKey, order) } catch {}
            }}
          >
            <option value="oldest">{tr('Сначала старые')}</option>
            <option value="newest">{tr('Сначала новые')}</option>
          </select>
          <label className="search">
            <Glyph icon={Search} />
            <input
              aria-label={tr('Поиск проектов')}
              placeholder={tr('Найти проект')}
              value={q}
              onChange={(e) => setQ(e.target.value)}
            />
          </label>
        </div>
      </div>
      {openingProject && <div className="project-opening" role="status">
        <span>{tr('Открываем «')}{openingProject}»…</span>
        <progress aria-label={tr('Загрузка проекта')} />
      </div>}
      <div className="project-list">
        {!!folders.length && !!unfiled.length && <h3 className="folder-heading">{tr('Без папки')}</h3>}
        {projectRows(unfiled)}
        {folders.filter((group) => !search || group.projects.length).map((group) => (
          <ProjectFolderGroup key={group.id} name={group.name} rememberId={group.id}>
            {projectRows(group.projects)}
            {!group.projects.length && <p className="note">{tr('В папке пока нет проектов.')}</p>}
            <div className="project-folder-tools">
              {!manualOnly && <Button icon={Plus} onClick={() => open({ kind: 'wizardStart', folderId: group.id })}>{tr('Новая серия')}</Button>}
              {group.projects.some((item) => item.wizard) && <Button icon={FolderOpen} onClick={() => {
                const project = group.projects.find((item) => item.wizard)
                if (project) navigate({ projectId: project.id, section: { kind: 'wizard' } })
              }}>{tr('Библиотека папки')}</Button>}
              <Button icon={PencilLine} onClick={() => setEditingFolder({ id: group.id })}>{tr('Настройки папки')}</Button>
            </div>
          </ProjectFolderGroup>
        ))}
      </div>
      {!matches.length && (
        <Empty title={w.projects.length ? tr('Проекты не найдены') : tr('Пока нет проектов')} />
      )}
      <div className="actions">
        <FilePick accept=".json" disabled={busy} onPick={load}>
          <Glyph icon={Import} /> {busy ? tr('Чтение пакета…') : tr('Импорт проекта')}
        </FilePick>
      </div>
      {error && <p className="error">{error}</p>}
      {removing && <DeleteProject {...removing} cancel={() => setRemoving(undefined)} />}
      {editingFolder && (!editingFolder.id || folder) && <FolderEditor key={folder?.id || 'new'} folder={folder} close={() => setEditingFolder(null)} />}
      {projectToMove && <MoveProject key={projectToMove.id} project={projectToMove} close={() => setMoving(null)} />}
      {projectToEdit && <ProjectSettings key={projectToEdit.id} project={projectToEdit} close={() => setEditingProject(null)} />}
    </>
  )
}
const dateFormat = byLocale(() => new Intl.DateTimeFormat(locale, { dateStyle: 'short', timeStyle: 'short' }))
function projectDate(time: number | undefined) {
  return time && Number.isFinite(new Date(time).getTime())
    ? tr('Изменён ') + dateFormat().format(time)
    : tr('Дата изменения неизвестна')
}

export function ProjectCreationMethod({ wizard, disabled }: { wizard?: boolean; disabled?: boolean }) {
  const { open } = useStudio()
  return <div className="tabs project-setup-switch" role="group" aria-label={tr('Способ создания проекта')}>
    <Button icon={PencilLine} className={wizard ? '' : 'chosen'} aria-pressed={!wizard} disabled={disabled}
      onClick={wizard ? () => open({ kind: 'new' }) : undefined}>{tr('Вручную')}</Button>
    <Button icon={Sparkles} className={wizard ? 'chosen' : ''} aria-pressed={!!wizard} disabled={disabled}
      onClick={wizard ? undefined : () => open({ kind: 'wizardStart' })}>{tr('Мастер контента')}</Button>
  </div>
}

export function NewProject({ add = false }: { add?: boolean }) {
  const { p, w, commit, close, toast, jump, changeProject, refresh, open, manualOnly, videoImport, catalog } = useStudio(),
    [mode, setMode] = useState<Mode>('create'),
    [aspectRatio, setAspectRatio] = useState<FilmRatio>('16:9'),
    [name, setName] = useState(''),
    [folderId, setFolderId] = useState(''),
    [files, setFiles] = useState<File[]>([]),
    [duration, setDuration] = useState<number>(),
    [videoModel, setVideoModel] = useState<string>(),
    [workMode, setWorkMode] = useState<WorkMode>(defaultWorkMode),
    [detect, setDetect] = useState(true),
    [speechChoices, setSpeechChoices] = useState<Partial<Record<Mode, boolean>>>({}),
    [speechLanguage, setSpeechLanguage] = useState('auto'),
    [busy, setBusy] = useState(''),
    [error, setError] = useState('')
  const controller = useRef<AbortController | null>(null),
    input = useRef<HTMLInputElement>(null),
    draftId = useRef(''),
    uploaded = useRef(new Map<File, string>())
  useEffect(() => () => controller.current?.abort(), [])
  const needsFile = mode !== 'create'
  const chooseModel = !add && !manualOnly
  const videoCatalog = catalog.value?.catalog.video || []
  const generationModels = modelsForWorkMode(videoCatalog, workMode)
  const preferredVideoModel = catalog.value?.defaults.videoModel || w.prefs.model
  const model = chooseModel
    ? chooseVideoModel(generationModels, videoModel, preferredVideoModel)
    : undefined
  const firstSeconds = duration ?? suggestedSeconds(model, 6)
  const maxSeconds = model ? Math.min(86400, durationLimit(model)) : 86400
  const exceedsLimit = !needsFile && firstSeconds > maxSeconds
  const loadingModels = chooseModel && !catalog.value && !catalog.error
  const multiple = mode === 'edit'
  const clips = multiple ? files : files.slice(0, 1)
  const firstClip = clips[0]
  const severalClips = clips.length > 1
  const canSplit = !manualOnly && !!catalog.value?.analysis.configured
  const canDescribe = canSplit && !!catalog.value?.analysis.vision
  const split = mode === 'adapt' && detect && canSplit
  const canTranscribe = !manualOnly && !!catalog.value?.analysis.speech
  const speech = canTranscribe && (speechChoices[mode] ?? (mode === 'adapt'))
  function pickFiles(list: FileList) {
    if (controller.current || !list.length) return
    const selected = multiple ? Array.from(list) : [list[0]]
    const unsupported = selected.find((file) => !/\.(mp4|webm|mov|mkv)$/i.test(file.name))
    uploaded.current.clear()
    setFiles(unsupported ? [] : selected)
    setError(unsupported ? tr('«{0}». Выберите видео MP4, WebM, MOV или MKV.', unsupported.name) : '')
  }
  async function save(e: React.FormEvent) {
    e.preventDefault()
    if (controller.current || exceedsLimit || loadingModels || (needsFile && !clips.length)) return
    const formPage = JSON.stringify(currentPage())
    const abort = new AbortController()
    controller.current = abort
    setError('')
    setBusy(tr('Подготовка…'))
    try {
      if (needsFile) {
        const projectId = add ? p.id : (draftId.current ||= uid())
        const projectName = name.trim() || firstClip.name.replace(/\.[^.]+$/, '') || tr('Новый фильм')
        const sources: { source: string; name: string }[] = []
        for (const [index, file] of clips.entries()) {
          abort.signal.throwIfAborted()
          setBusy(tr('Загружаем видео {0} из {1}…', index + 1, clips.length))
          let source = uploaded.current.get(file)
          if (!source) {
            try {
              source = await upload(file, projectId, abort.signal)
            } catch (e) {
              throw Error(`«${file.name}». ${(e as Error).message}`)
            }
            uploaded.current.set(file, source)
          }
          sources.push({ source, name: file.name })
        }
        abort.signal.throwIfAborted()
        setBusy(tr('Добавляем видео в очередь…'))
        const receipt = await submitJobs({
          kind: 'analyze',
          ...(sources.length === 1 ? sources[0] : { sources }),
          projectId,
          split,
          newProject: add ? undefined : {
            id: projectId, name: projectName, mode, aspectRatio, folderId: folderId || undefined,
            videoModel: model?.id, workMode: chooseModel ? workMode : undefined,
          },
          describe: split && canDescribe,
          transcribe: speech,
          speechLanguage,
        })
        if (abort.signal.aborted) return
        await refresh()
        if (JSON.stringify(currentPage()) !== formPage) return
        if (add) open({ kind: 'queue' })
        else if (receipt.ids[0]) openProjectImport(projectId, receipt.ids[0])
        else openProject(projectId)
        toast(tr('Импорт видео запущен. Сцены появятся на таймлайне.'))
        return
      }
      const scenes = [blankScene(add ? name.trim() || tr('Новая сцена') : tr('Сцена 1'), firstSeconds)]
      abort.signal.throwIfAborted()
      if (add) {
        if (name.trim() && scenes.length === 1) scenes[0].name = name.trim()
        await changeProject(
          (pr) => ({ ...pr, scenes: [...pr.scenes, ...scenes] }),
          'Добавлены сцены',
          scenes.map((s) => s.name).join(', '),
        )
        jump(scenes[0].id)
        close()
      } else {
        const project = blankProject(name.trim() || tr('Новый фильм'), mode)
        project.scenes = scenes
        project.aspectRatio = aspectRatio
        project.folderId = folderId || undefined
        project.videoModel = model?.id
        if (chooseModel) project.workMode = workMode
        await commit((w) => {
          const created = { ...project, ...projectStyleDefaults(w.prefs.defaultStyle) }
          return appendLog(
            { ...w, projects: [...w.projects, created], active: project.id },
            project.id,
            'Создан проект',
            modes[mode],
          )
        })
        openProject(project.id)
      }
      toast(add ? tr('Сцена добавлена') : tr('Проект создан'))
    } catch (e) {
      if (!abort.signal.aborted) setError((e as Error).message)
    } finally {
      controller.current = null
      if (!abort.signal.aborted) setBusy('')
    }
  }
  const cards = add
    ? ([
        ['create', tr('Пустая сцена'), tr('Сценарий, эскиз и ключевые кадры'), PencilLine],
        ['edit', tr('Из видео'), tr('Каждый ролик станет отдельной сценой'), Film],
        ['adapt', tr('Разбить видео'), tr('Найти смены планов в исходнике'), Scissors],
      ] as const)
    : ([
        ['create', modes.create, tr('Создание по сценарию и эскизам'), PencilLine],
        ['edit', modes.edit, tr('Нарезка и озвучка своих клипов'), Scissors],
        ['adapt', modes.adapt, tr('Исходник и новая постановка'), Film],
      ] as const)
  return (
    <form className={add ? undefined : 'project-setup'} onSubmit={save}>
      {!add && !manualOnly && <ProjectCreationMethod disabled={!!busy} />}
      {videoImport && <div className={add ? undefined : 'studio-card project-setup-card'}>
        {!add && <h2>{tr('Тип проекта')}</h2>}
        <div className="mode-cards">
          {cards.filter(([id]) => !manualOnly || id !== 'adapt').map(([id, n, d, Icon]) => (
            <button
              type="button"
              key={id}
              className={mode === id ? 'chosen' : ''}
              aria-pressed={mode === id}
              disabled={!!busy}
              onClick={() => setMode(id)}
            >
              <Glyph icon={Icon} size={21} />
              <strong>{n}</strong>
              <small>{d}</small>
            </button>
          ))}
        </div>
      </div>}
      <div className={add ? undefined : 'studio-card project-setup-card'}>
        {!add && <h2>{tr('Параметры проекта')}</h2>}
        <fieldset disabled={!!busy}>
          <div className={add ? undefined : 'wizard-fields'}>
            {(!add || !needsFile) && (
              <Field label={add ? tr('Название сцены') : tr('Название проекта')}>
                <input
                  maxLength={100}
                  placeholder={add ? tr('Название плана') : tr('Название фильма')}
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  required={!needsFile}
                />
              </Field>
            )}
            {!add && !!w.projectFolders?.length && <FolderSelect folders={w.projectFolders} value={folderId} change={setFolderId} />}
            {!add && <FilmFormat value={aspectRatio} onChange={setAspectRatio} />}
            {chooseModel && <Field label={tr('Режим работы')}><WorkModeSelect value={workMode} onChange={(next) => {
              setWorkMode(next)
              setVideoModel(undefined)
              setDuration(undefined)
            }} /></Field>}
          </div>
          {chooseModel && (
            <>
              <div className="wizard-fields">
                <ProviderModelFields
                  models={generationModels}
                  model={model}
                  preferred={preferredVideoModel}
                  label={tr('Видеомодель проекта')}
                  onChange={(selected) => setVideoModel(selected.id)}
                />
              </div>
              {model && (
                <p className="note">
                  {tr('Максимум ')}{secondsText(maxSeconds)}{tr(' на клип.')}
                  {model.durations && tr(' Доступны клипы по ') + model.durations.join(', ') + tr(' с.')}
                </p>
              )}
              {catalog.error && <p className="error" role="status">{catalog.error}</p>}
            </>
          )}
          {needsFile ? (
            <>
              <button
                type="button"
                className="dropzone"
                onClick={() => input.current?.click()}
                onDragOver={(e) => e.preventDefault()}
                onDrop={(e) => {
                  e.preventDefault()
                  pickFiles(e.dataTransfer.files)
                }}
              >
                <Glyph icon={Upload} size={24} />
                <b>{severalClips ? tr('Изменить выбор роликов') : firstClip?.name || tr('Выбрать или перетащить видео')}</b>
                <small>
                  {severalClips
                    ? tr('Выбрано роликов · {0}', clips.length)
                    : firstClip
                      ? (firstClip.size / 1024 / 1024).toFixed(1) + tr(' МБ')
                      : tr('MP4, WebM, MOV или MKV')}
                </small>
              </button>
              <input
                ref={input}
                hidden
                type="file"
                aria-label={multiple ? tr('Ролики для монтажа') : tr('Исходное видео')}
                accept=".mp4,.webm,.mov,.mkv"
                multiple={multiple}
                onChange={(e) => {
                  if (e.currentTarget.files) pickFiles(e.currentTarget.files)
                  e.currentTarget.value = ''
                }}
              />
              {severalClips && (
                <ol className="video-import-list" aria-label={tr('Порядок роликов на таймлайне')}>
                  {clips.map((file, index) => (
                    <li key={index} title={file.name}>{file.name}</li>
                  ))}
                </ol>
              )}
              {mode === 'adapt' && canSplit && (
                <label className="checkline">
                  <input
                    type="checkbox"
                    checked={detect}
                    onChange={(e) => setDetect(e.target.checked)}
                  />{' '}
                  {canDescribe ? tr('Найти склейки и описать планы локально') : tr('Найти склейки локально')}
                </label>
              )}
              {canTranscribe && <label className="checkline">
                <input
                  type="checkbox"
                  checked={speech}
                  onChange={(e) => setSpeechChoices({ ...speechChoices, [mode]: e.target.checked })}
                />
                {tr('Распознать реплики и таймкоды локально')}
              </label>}
              {speech && <SpeechLanguage value={speechLanguage} onChange={setSpeechLanguage} />}
              <p className="note">
                {mode === 'adapt'
                  ? split
                    ? tr('PyAV сохраняет исходные кадры. TransNetV2 находит склейки.') + (canDescribe ? tr(' Qwen3-VL описывает планы.') : '')
                    : tr('FFmpeg подготовит исходник одним планом.')
                  : tr('Можно выбрать несколько роликов. Каждый станет отдельной сценой в порядке списка.')}
              </p>
            </>
          ) : (
            <Field label={tr('Длительность первой сцены, с')}>
              <input
                type="number"
                min={0.25}
                max={maxSeconds}
                step="any"
                required
                value={firstSeconds || ''}
                onChange={(e) => setDuration(+e.target.value)}
              />
            </Field>
          )}
        </fieldset>
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        {exceedsLimit && (
          <p className="error" role="status">{tr('Сократите первую сцену до ')}{secondsText(maxSeconds)}{tr(' или выберите другую модель.')}</p>
        )}
        <div className="actions">
          {busy && <span role="status">{busy}</span>}
          <Button onClick={close}>{busy ? tr('Прервать') : tr('Отмена')}</Button>
          <Button
            type="submit"
            primary
            icon={busy ? LoaderCircle : Plus}
            disabled={!!busy || exceedsLimit || loadingModels || (needsFile && !clips.length)}
          >
            {add ? tr('Добавить') : tr('Создать проект')}
          </Button>
        </div>
      </div>
    </form>
  )
}
export function SceneForm() {
  const { p, s, changeProject, changeScene, close, toast, jump } = useStudio()
  const [name, setName] = useState(s?.name || ''),
    [script, setScript] = useState(s?.script || ''),
    [seconds, setSeconds] = useState(s?.seconds || 6),
    [cut, setCut] = useState(Math.round((s?.seconds || 6) * 50) / 100),
    [remove, setRemove] = useState(false)
  const [inPoint, setInPoint] = useState(0),
    [outPoint, setOutPoint] = useState(s?.seconds || 6)
  if (!s) return null
  const scene = s,
    index = p.scenes.indexOf(s)
  async function save(e: React.FormEvent) {
    e.preventDefault()
    await changeScene(scene.id, {
      name: name.trim(), seconds, ...(script !== scene.script && { script, scriptFormat: 'action' }),
    }, 'Изменена сцена')
    close()
    toast(tr('Сцена сохранена'))
  }
  async function move(d: number) {
    await changeProject(
      (pr) => {
        const i = pr.scenes.findIndex((v) => v.id === scene.id)
        const anchor = pr.scenes[i + d]
        return i >= 0 && anchor ? moveScene(pr, scene.id, anchor.id, d < 0 ? 'before' : 'after') : pr
      },
      'Изменён порядок сцен',
      scene.name,
    )
    jump(scene.id)
    toast(tr('Порядок сцен сохранён'))
  }
  async function split() {
    const rightId = uid()
    try {
      await changeProject((pr) => splitScene(pr, scene, cut, rightId), 'Разделена сцена', scene.name)
      jump(rightId)
      close()
      toast(tr('Сцена разделена'))
    } catch (e) {
      toast((e as Error).message)
    }
  }
  async function trim() {
    await changeProject(
      (pr) => ({
        ...pr,
        scenes: pr.scenes.map((v) => (v.id === scene.id ? sliceScene(v, inPoint, outPoint) : v)),
      }),
      'Обрезана сцена',
      name,
    )
    jump(scene.id)
    close()
    toast(tr('Границы сцены изменены'))
  }
  return (
    <>
      <form onSubmit={save}>
        <div className="fields-2">
          <Field label={tr('Название')}>
            <input required maxLength={90} value={name} onChange={(e) => setName(e.target.value)} />
          </Field>
          <Field label={tr('Длительность, с')}>
            <input
              type="number"
              required
              step="any"
              min={0.05}
              max={86400}
              disabled={!!scene.source}
              value={seconds}
              onChange={(e) => setSeconds(+e.target.value)}
            />
          </Field>
        </div>
        <Field label={tr('Действие и движение камеры')}>
          <textarea
            rows={7}
            value={script}
            placeholder={tr('Кто в кадре, что происходит и как заканчивается сцена?')}
            onChange={(e) => setScript(e.target.value)}
          />
        </Field>
        <div className="actions">
          <Button icon={Check} primary type="submit">
            {tr('Сохранить')}
          </Button>
        </div>
      </form>
      <section className="panel-section">
        <h3>{tr('Положение сцены')}</h3>
        <div className="row-tools">
          <Button icon={ArrowUp} disabled={index === 0} onClick={() => void move(-1)}>
            {tr('Раньше')}
          </Button>
          <Button
            icon={ArrowDown}
            disabled={index === p.scenes.length - 1}
            onClick={() => void move(1)}
          >
            {tr('Позже')}
          </Button>
          <span className="muted">
            {number(index)} / {String(p.scenes.length).padStart(2, '0')}
          </span>
        </div>
      </section>
      <section className="panel-section">
        <h3>{tr('Разрезать на два плана')}</h3>
        <div className="row-tools">
          <Field label={tr('Позиция от начала, с')}>
            <input
              type="number"
              min={0.05}
              max={scene.seconds - 0.05}
              step="any"
              value={cut}
              onChange={(e) => setCut(+e.target.value)}
            />
          </Field>
          <Button
            icon={Scissors}
            disabled={cut < 0.05 || cut > scene.seconds - 0.05}
            onClick={() => void split()}
          >
            {tr('Разделить')}
          </Button>
        </div>
      </section>
      {scene.source && (
        <section className="panel-section">
          <h3>{tr('Обрезка исходника')}</h3>
          <div className="fields-2">
            <Field label={tr('Оставить от, с')}>
              <input
                type="number"
                min={0}
                max={outPoint}
                step="any"
                value={inPoint}
                onChange={(e) => setInPoint(+e.target.value)}
              />
            </Field>
            <Field label={tr('Оставить до, с')}>
              <input
                type="number"
                min={inPoint}
                max={scene.seconds}
                step="any"
                value={outPoint}
                onChange={(e) => setOutPoint(+e.target.value)}
              />
            </Field>
          </div>
          <Button
            icon={Scissors}
            disabled={
              inPoint < 0 ||
              outPoint > scene.seconds ||
              outPoint - inPoint < 0.05 ||
              (inPoint === 0 && outPoint === scene.seconds)
            }
            onClick={() => void trim()}
          >
            {tr('Обрезать фрагмент')}
          </Button>
        </section>
      )}
      <div className="actions">
        <Button
          icon={Trash2}
          className="danger"
          onClick={async () => {
            if (!remove) {
              setRemove(true)
              return
            }
            await changeProject(
              (pr) => ({ ...pr, scenes: pr.scenes.filter((v) => v.id !== scene.id) }),
              'Удалена сцена',
              name,
            )
            const next = p.scenes[index + 1] || p.scenes[index - 1]
            if (next) jump(next.id)
            close()
          }}
        >
          {remove ? tr('Подтвердить удаление') : tr('Удалить сцену')}
        </Button>
      </div>
    </>
  )
}
