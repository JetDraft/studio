import { locale, localized, tr } from '../i18n.ts'
import { useMemo, useState } from 'react'
import {
  Bookmark,
  Camera,
  Check,
  ChevronRight,
  Images,
  Layers3,
  Mic,
  Palette,
  Plus,
  Search,
  Star,
  Trash2,
  Upload,
} from 'lucide-react'
import { appendLog, uid, type Project, type Style, type Visual, type VisualSource } from '../model'
import { allStyles, defaultStyle, styleName, styleSubtitle, visualStyle } from '../visualStyles'
import { useStudio } from '../session'
import { storeBlob } from '../storage'
import { currentPage, usePageLayer } from '../navigation'
import { JobProgress, SendingProgress } from '../components/GenerationStatus'
import { bindVisual, projectVisual, removeSharedVisual, visualSource } from '../visualReferences'
import { groupProjects } from '../projectFolders'
import { ProjectFolderGroup } from '../components/ProjectFolderGroup'
import { VisualReferenceEditor } from './VisualReferenceEditor'
import { VisualVoiceEditor } from './VisualVoiceEditor'
import { useSendingReferences } from '../referenceSubmissions'
import { SceneFrameReferences } from './ProjectFrameReferences'
import { assignedReferences } from '../projectFrames'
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

const groups: Record<string, string> = localized({
  model: 'Без стиля',
  cinema: 'Фото и кино',
  retro: 'Ретро',
  painting: 'Живопись',
  illustration: 'Иллюстрация',
  worlds: 'Миры и пространства',
  material: 'Материалы и объём',
  design: 'Дизайн',
  custom: 'Авторские',
})
export function StyleLibrary() {
  const { p, s, w, commit, changeProject, changeScene, panel, close, toast } = useStudio(),
    scope = panel?.scope || 'project'
  const [q, setQ] = useState(''),
    [cat, setCat] = useState(''),
    [tab, setTab] = useState('Все'),
    [adding, setAdding] = usePageLayer('newStyle', false),
    [title, setTitle] = useState(''),
    [technique, setTechnique] = useState(''),
    [file, setFile] = useState<File>(),
    [error, setError] = useState(''),
    [busy, setBusy] = useState(false)
  const selected = visualStyle(p, scope === 'scene' ? s : undefined),
    styles = useMemo(() => allStyles(p.customStyles), [p.customStyles])
  const shown = useMemo(() => {
    const query = q.trim().toLocaleLowerCase(locale)
    const matches = styles.filter(
      (v) =>
        (!cat || cat === v.category) &&
        (tab === 'Все' ||
          (tab === 'Популярные'
            ? v.rank !== undefined
            : tab === 'Избранные'
              ? w.favorites.includes(v.id)
              : v.category === 'custom')) &&
        [styleName(v), styleSubtitle(v), v.name, v.subtitle, ...(Array.isArray(v.aliases) ? v.aliases : [])]
          .join(' ')
          .toLocaleLowerCase(locale)
          .includes(query),
    )
    return tab === 'Популярные' ? matches.sort((a, b) => a.rank! - b.rank!) : matches
  }, [cat, tab, q, styles, w.favorites, locale])
  async function apply(style: Style) {
    if (scope === 'scene' && s) await changeScene(s.id, { style: style.id }, 'Выбран стиль сцены')
    else
      await changeProject((pr) => ({ ...pr, style: style.id }), 'Выбран стиль проекта', style.name)
    toast(tr('Применён стиль «') + styleName(style) + '»')
    close()
  }
  async function add(e: React.FormEvent) {
    e.preventDefault()
    if (!file || !title.trim() || busy) return
    setBusy(true)
    try {
      const style: Style = {
        id: uid(),
        name: title.trim(),
        category: 'custom',
        subtitle: technique.trim(),
        image: await storeBlob(file, p.id),
      }
      await changeProject(
        (pr) => ({ ...pr, customStyles: [...pr.customStyles, style] }),
        'Добавлен авторский стиль',
        style.name,
      )
      setAdding(false)
      setTitle('')
      setTechnique('')
      setFile(undefined)
      setTab('Мои стили')
      setQ('')
      setCat('')
    } catch {
      setError(tr('Не удалось сохранить изображение.'))
    } finally {
      setBusy(false)
    }
  }
  return (
    <>
      {adding ? (
        <form onSubmit={add}>
          <Field label={tr('Название стиля')}>
            <input
              required
              value={title}
              maxLength={60}
              onChange={(e) => setTitle(e.target.value)}
            />
          </Field>
          <Field label={tr('Описание стиля для генерации')}>
            <textarea
              rows={2}
              maxLength={1500}
              value={technique}
              onChange={(e) => setTechnique(e.target.value)}
              placeholder={tr('Например, холодная акварель, тонкая линия и рассеянный свет')}
            />
          </Field>
          <FilePick accept="image/*" onPick={setFile}>
            <Glyph icon={Upload} />
            {file?.name || tr('Референс из файла')}
          </FilePick>
          <div className="actions">
            <Button onClick={() => setAdding(false)}>{tr('Назад')}</Button>
            <Button primary type="submit" disabled={!file || !title.trim() || busy}>
              {tr('Добавить стиль')}
            </Button>
          </div>
        </form>
      ) : (
        <>
          <div className="row-tools">
            <label className="search">
              <Glyph icon={Search} />
              <input
                aria-label={tr('Найти стиль')}
                value={q}
                onChange={(e) => setQ(e.target.value)}
                placeholder={tr('Поиск по стилям')}
              />
            </label>
            <Button icon={Plus} onClick={() => setAdding(true)}>
              {tr('Свой стиль')}
            </Button>
          </div>
          <div className="library-tools">
            <div className="tabs">
              {['Все', 'Популярные', 'Избранные', 'Мои стили'].map((t) => (
                <button key={t} className={tab === t ? 'chosen' : ''} onClick={() => setTab(t)}>
                  {tr(t)}
                </button>
              ))}
            </div>
            <select
              aria-label={tr('Категория стиля')}
              value={cat}
              onChange={(e) => setCat(e.target.value)}
            >
              <option value="">{tr('Все категории')}</option>
              {Object.entries(groups).map(([id, n]) => (
                <option key={id} value={id}>
                  {n}
                </option>
              ))}
            </select>
          </div>
          <div className="library-count">
            <span>
              {shown.length}{tr(' из ')}{styles.length}
            </span>
            {scope === 'scene' && s?.style ? (
              <button
                className="text-button"
                onClick={async () => {
                  await changeScene(s.id, { style: '' }, 'Восстановлен стиль проекта')
                  close()
                }}
              >
                {tr('Вернуть стиль проекта')}
              </button>
            ) : (
              <span>
                {scope === 'scene' ? tr('Из проекта') : tr('Визуальный стиль')} · {styleName(selected)}
              </span>
            )}
          </div>
          <div className="style-grid">
            {shown.map((style) => (
              <article
                className={'style-item ' + (selected.id === style.id ? 'chosen' : '')}
                key={style.id}
              >
                <button
                  className="style-card"
                  aria-pressed={selected.id === style.id}
                  onClick={() => void apply(style)}
                >
                  {style.image ? (
                    <Picture asset={style.image} alt="" loading="lazy" />
                  ) : (
                    <span className="model-style-preview">
                      <Glyph icon={Palette} size={30} />
                    </span>
                  )}
                  <span>
                    <small>{groups[style.category]}</small>
                    <strong>
                      {styleName(style)}
                      {selected.id === style.id && <Glyph icon={Check} size={15} />}
                    </strong>
                    <em>{styleSubtitle(style)}</em>
                  </span>
                </button>
                <button
                  type="button"
                  className="style-default"
                  title={tr('Использовать для новых проектов · ') + styleName(style)}
                  aria-label={tr('По умолчанию для новых проектов · ') + styleName(style)}
                  aria-pressed={(w.prefs.defaultStyle?.id || defaultStyle.id) === style.id}
                  onClick={async () => {
                    try {
                      await commit((value) => ({
                        ...value,
                        prefs: { ...value.prefs, defaultStyle: style },
                      }))
                      toast(tr('Для новых проектов выбран стиль «') + styleName(style) + '»')
                    } catch (e) {
                      setError((e as Error).message)
                    }
                  }}
                >
                  <Glyph icon={Star} size={13} />{tr(' По умолчанию')}
                </button>
                <IconButton
                  className="favorite"
                  label={
                    (w.favorites.includes(style.id)
                      ? tr('Убрать из избранного · ')
                      : tr('В избранное · ')) + styleName(style)
                  }
                  active={w.favorites.includes(style.id)}
                  icon={Bookmark}
                  onClick={() =>
                    void commit((w) => ({
                      ...w,
                      favorites: w.favorites.includes(style.id)
                        ? w.favorites.filter((id) => id !== style.id)
                        : [...w.favorites, style.id],
                    }))
                  }
                />
              </article>
            ))}
          </div>
          {!shown.length && <Empty icon={Palette} title={tr('Подходящих стилей нет')} />}
        </>
      )}
      {error && <p className="error">{error}</p>}
    </>
  )
}
function ReferenceCard({ visual, boundId, busy, edit, editVoice, unbind, remove }: {
  visual: Visual; boundId?: string; busy: boolean
  edit: (lookId: string) => void; editVoice?: () => void; unbind?: () => void; remove?: () => void
}) {
  const current = visual.looks.find((look) => look.id === boundId) || visual.looks[0]
  if (!current) return null
  return <article className="visual-item">
    <button className="reference-thumbnail" aria-label={tr('Редактировать референс «') + visual.name + '»'}
      onClick={() => edit(current.id)}>
      <Picture asset={current.image} alt={visual.name} loading="lazy" />
    </button>
    <div className="visual-card-details">
      <small>{tr(visual.kind)}</small>
      <h3>{visual.name}</h3>
      {remove && visual.looks.length > 1 && (
        <div className="look-thumbnails">
          {visual.looks.map((look) => <button key={look.id} aria-label={tr('Редактировать ') + look.name} onClick={() => edit(look.id)}>
            <Picture asset={look.image} alt={look.name} loading="lazy" />
          </button>)}
        </div>
      )}
      {editVoice && (
        <Button className="character-voice-button" icon={Mic} disabled={busy} aria-haspopup="dialog"
          aria-label={tr('Голос персонажа «{0}»', visual.name)} onClick={editVoice}>
          {visual.voice?.sample ? tr('Образец голоса') : tr('Голос')}
        </Button>
      )}
      <div className="visual-card-actions">
        {unbind && (
          <Button disabled={busy} aria-label={tr('Убрать из сцены «{0}»', visual.name)} onClick={unbind}>
            {tr('Убрать из сцены')}
          </Button>
        )}
        {remove && (
          <IconButton
            icon={Trash2}
            className="danger"
            label={tr('Удалить референс «{0}»', visual.name)}
            disabled={busy}
            onClick={remove}
          />
        )}
      </div>
    </div>
  </article>
}

function VisualReferencePicker({ sceneName, available, busy, choose, close }: {
  sceneName: string
  available: { project: Project; visuals: Visual[] }[]
  busy: boolean
  choose: (source: VisualSource, lookId: string) => Promise<void>
  close: () => void
}) {
  const [error, setError] = useState('')
  async function add(source: VisualSource, lookId: string) {
    setError('')
    try {
      await choose(source, lookId)
      close()
    } catch (e) {
      setError((e as Error).message)
    }
  }
  return (
    <Dialog wide title={tr('Добавить из библиотеки')} sub={sceneName} close={() => { if (!busy) close() }}>
      {available.map(({ project, visuals }) => (
        <section className="reference-project" key={project.id}>
          <h4>{project.name}</h4>
          <div className="visual-grid">
            {visuals.flatMap((visual) => visual.looks.map((look) => {
              const name = visual.looks.length === 1 ? visual.name : `${visual.name} · ${look.name}`
              return (
                <article className="visual-item" key={JSON.stringify([visual.id, look.id])}>
                  <Picture className="visual-picker-preview" asset={look.image} loading="lazy" />
                  <div className="visual-card-details">
                    <small>{tr(visual.kind)}</small>
                    <h3>{name}</h3>
                    <div className="visual-card-actions">
                      <Button icon={Plus} disabled={busy} aria-label={tr('Добавить в сцену «{0}»', name)}
                        onClick={() => void add(visualSource(project.id, visual), look.id)}>
                        {tr('Добавить')}
                      </Button>
                    </div>
                  </div>
                </article>
              )
            }))}
          </div>
        </section>
      ))}
      {!available.length && <Empty icon={Layers3} title={tr('Нет доступных объектов для добавления')} />}
      {error && <p role="alert" className="error">{error}</p>}
    </Dialog>
  )
}

export function VisualLibrary() {
  const { p, s, w, panel, open, commit, changeProject, toast } = useStudio()
  const projects = useMemo(() => new Map(w.projects.map((project) => [project.id, project])), [w.projects])
  const scope = panel?.scope || 'project'
  const scene = scope === 'scene' ? s : undefined
  const [editor, setEditor] = usePageLayer<{ projectId: string; id: string; lookId?: string; entry: string } | null>(
    'visualEditor',
    null,
  )
  const [removing, setRemoving] = usePageLayer<VisualSource | null>('removeVisual', null)
  const [voiceSource, setVoiceSource] = usePageLayer<VisualSource | null>('visualVoice', null)
  const [picking, setPicking] = usePageLayer('pickSceneVisual', false)
  const [busy, setBusy] = useState(false)
  const editingProject = editor && projects.get(editor.projectId)
  const visual = editingProject?.visuals.find((v) => v.id === editor?.id && !v.sharedFrom)
  const look = visual?.looks.find((l) => l.id === editor?.lookId)
  const voiceProject = voiceSource && projects.get(voiceSource.projectId)
  const voiceActor = voiceProject?.visuals.find((v) => v.id === voiceSource?.visualId && v.kind === 'Персонаж')
  const removal = removing && projects.get(removing.projectId)?.visuals.find((v) => v.id === removing.visualId)
  const boundScenes = removing ? w.projects.flatMap((project) => {
    const linked = projectVisual(project, removing)
    const aliases = removal?.folderVisualId && project.folderId === projects.get(removing.projectId)?.folderId
      ? project.visuals.filter((v) => v.folderVisualId === removal.folderVisualId)
      : linked ? [linked] : []
    return project.scenes.filter((sc) => aliases.some((item) => sc.bindings[item.id])).map((sc) => `«${project.name}» · «${sc.name}»`)
  }) : []
  const style = visualStyle(p, scene)
  const visible = scene ? p.visuals.filter((v) => scene.bindings[v.id]) : []
  const available = scene && picking
    ? w.projects.map((project) => ({
        project,
        visuals: project.visuals.flatMap((visual) => {
          if (visual.sharedFrom) return []
          const linked = projectVisual(p, visualSource(project.id, visual))
          if (linked && scene.bindings[linked.id]) return []
          const looks = visual.looks.filter((look) => look.image)
          return looks.length ? [{ ...visual, looks }] : []
        }),
      })).filter(({ visuals }) => visuals.length > 0)
    : []
  const otherProjects = w.projects.filter((project) => project.id !== p.id)
  const { folders, unfiled } = groupProjects(w.projectFolders || [], otherProjects)
  const referenceFolders = folders.filter((folder) => folder.projects.length || folder.id !== p.folderId)
  const jobs = w.jobs.filter(
    (j) =>
      j.spec.lookName &&
      (!j.lookTarget?.visualId || projects.get(j.projectId)?.visuals.some((v) => v.id === j.lookTarget?.visualId)) &&
      (!scene || j.projectId === p.id && j.lookTarget?.sceneId === scene.id) &&
      ['queued', 'running', 'error', 'stale'].includes(j.status),
  )
  const sending = useSendingReferences(editingProject?.id || p.id, scene?.id, w.jobs)

  async function bind(source: VisualSource, lookId?: string) {
    if (!scene || busy) return
    setBusy(true)
    try {
      await changeProject((project, workspace) =>
        bindVisual(workspace, project.id, scene.id, source, lookId).projects.find((item) => item.id === project.id) || project,
        lookId ? 'Добавлен референс сцены' : 'Референс убран из сцены', scene.name,
      )
    } finally {
      setBusy(false)
    }
  }
  function updateBinding(source: VisualSource, lookId?: string) {
    void bind(source, lookId).catch((e: Error) => toast(e.message))
  }
  async function confirmRemoval() {
    if (!removing || !removal || busy) return
    setBusy(true)
    try {
      await commit((workspace) => appendLog(removeSharedVisual(workspace, removing), removing.projectId,
        'Удалён общий референс', removal.name))
      const page = currentPage()
      if (
        editor?.id === removal.id &&
        editor.projectId === removing.projectId &&
        page.projectId === p.id &&
        JSON.stringify(page.layers?.removeVisual) === JSON.stringify(removing)
      )
        history.go(-2)
      else setRemoving(null)
      toast(tr('Референс удалён из библиотеки'))
    } catch (e) {
      toast((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  function card(project: Project, visual: Visual) {
    const source = visualSource(project.id, visual)
    const linked = projectVisual(p, source)
    return <ReferenceCard key={visual.id} visual={visual} boundId={linked && s?.bindings[linked.id]} busy={busy}
      edit={(lookId) => setEditor({ projectId: source.projectId, id: source.visualId, lookId, entry: uid() })}
      editVoice={visual.kind === 'Персонаж' ? () => setVoiceSource(source) : undefined}
      unbind={scene ? () => updateBinding(source) : undefined}
      remove={scene ? undefined : () => setRemoving(source)} />
  }
  function referenceProject(project: Project, expanded = false) {
    const visuals = project.visuals.filter((v) => !v.sharedFrom)
    return <ProjectFolderGroup key={project.id} name={project.name} icon={Images} defaultOpen={expanded}>
      {visuals.length ? <div className="visual-grid">{visuals.map((v) => card(project, v))}</div> :
        <p className="note">{tr('Референсов пока нет.')}</p>}
    </ProjectFolderGroup>
  }
  return (
    <>
      <div className="row-tools">
        <div className="tabs">
          <button
            className={scope === 'project' ? 'chosen' : ''}
            onClick={() => open({ kind: 'visuals', scope: 'project' })}
          >
            {tr('Все проекты')}
          </button>
          <button
            disabled={!s}
            className={scope === 'scene' ? 'chosen' : ''}
            onClick={() => open({ kind: 'visuals', scope: 'scene' })}
          >
            {tr('В этой сцене')}
          </button>
        </div>
        <div className="library-tools">
          {scene && (
            <Button icon={Layers3} disabled={busy} aria-haspopup="dialog" onClick={() => setPicking(true)}>
              {tr('Добавить из библиотеки')}
            </Button>
          )}
          <Button icon={Plus} disabled={!p.id} onClick={() => setEditor({ projectId: p.id, id: 'new', entry: uid() })}>
            {tr('Добавить референс')}
          </Button>
        </div>
      </div>
      {(sending.length > 0 || jobs.length > 0) && (
        <div className="visual-grid reference-jobs">
          {sending.map((req) => (
            <SendingProgress key={req.id} name={req.name} />
          ))}
          {jobs.map((job) => (
            <article
              key={job.id}
              className="reference-job"
              aria-label={tr('Генерация референса ') + (job.lookTarget?.name || job.name)}
            >
              <h3>{job.lookTarget?.name || job.name}</h3>
              {job.projectId !== p.id && <small>{projects.get(job.projectId)?.name}</small>}
              {job.status === 'queued' || job.status === 'running' ? (
                <JobProgress job={job} showActivity />
              ) : (
                <p role="status">
                  {job.status === 'stale'
                    ? tr('Референс изменился. Результат доступен в очереди.')
                    : job.error || tr('Ошибка генерации')}
                </p>
              )}
              <Button onClick={() => open({ kind: 'queue', jobId: job.id })}>
                {tr('Открыть задание')}
              </Button>
            </article>
          ))}
        </div>
      )}
      <button className="style-summary" onClick={() => open({ kind: 'styles', scope })}>
        {style.image ? (
          <Picture asset={style.image} />
        ) : (
          <span className="no-image">
            <Glyph icon={Camera} />
          </span>
        )}
        <span>
          <small>
            {tr('Визуальный стиль ')}{scene ? tr('сцены') : tr('проекта')}
            {scene && !scene.style ? tr(' · из проекта') : !style.id ? tr(' · по умолчанию') : ''}
          </small>
          <strong>{styleName(style)}</strong>
        </span>
        <Glyph icon={ChevronRight} />
      </button>
      {scene && <SceneFrameReferences key={scene.id} scene={scene} />}
      {scene ? <>
        {visible.length ? <div className="visual-grid">{visible.map((visual) => card(p, visual))}</div> :
          !jobs.length && !sending.length && !assignedReferences(scene).length && <Empty icon={Layers3} title={tr('В сцене пока нет референсов')} />}
      </> : <>
        <h3>{tr('Кадры-референсы')}</h3>
        <div className="reference-projects" key={p.id}>
          {projects.has(p.id) && referenceProject(p, true)}
          {referenceFolders.map((folder) => <ProjectFolderGroup key={'folder-' + folder.id} name={folder.name} defaultOpen={false}>
            {folder.projects.length ? folder.projects.map((project) => referenceProject(project)) : <p className="note">{tr('В папке пока нет проектов.')}</p>}
          </ProjectFolderGroup>)}
          {!!referenceFolders.length && !!unfiled.length && <h4 className="folder-heading">{tr('Без папки')}</h4>}
          {unfiled.map((project) => referenceProject(project))}
        </div>
        {!w.projects.length && !folders.length && <Empty icon={Layers3} title={tr('Здесь пока нет проектов')} />}
      </>}
      {scene && visible.length > 0 && (
        <section className="panel-section">
          <h3>{tr('Образы сцены')}</h3>
          <div className="fields-2">
            {visible.map((v) => (
              <Field key={v.id} label={v.name}>
                <select
                  disabled={busy}
                  value={scene.bindings[v.id]}
                  onChange={(e) => updateBinding(visualSource(p.id, v), e.target.value || undefined)}
                >
                  <option value="">{tr('Не используется')}</option>
                  {v.looks.map((look) => <option key={look.id} value={look.id}>{look.name}</option>)}
                </select>
              </Field>
            ))}
          </div>
        </section>
      )}
      {scene && picking && (
        <VisualReferencePicker key={'visual-picker-' + scene.id} sceneName={scene.name} available={available}
          busy={busy} choose={bind} close={() => setPicking(false)} />
      )}
      {editor && editingProject && (editor.id === 'new' || (visual && look)) && (
        <VisualReferenceEditor
          key={editor.entry}
          project={editingProject}
          visual={visual}
          look={look}
          sceneId={editingProject.id === p.id ? scene?.id : undefined}
          entry={editor.entry}
          waiting={sending.some((r) => r.id === editor.entry)}
          close={() => setEditor(null)}
          remove={() => visual && setRemoving(visualSource(editingProject.id, visual))}
        />
      )}
      {voiceProject && voiceActor && (
        <VisualVoiceEditor key={voiceProject.id + '/' + voiceActor.id} project={voiceProject} visual={voiceActor}
          close={() => setVoiceSource(null)} />
      )}
      {removal && (
        <Dialog
          title={tr('Удалить общий референс?')}
          sub={removal.name}
          close={() => {
            if (!busy) setRemoving(null)
          }}
        >
          <p>
            {boundScenes.length
              ? (boundScenes.length === 1
                  ? tr('Референс также будет убран из сцены ')
                  : tr('Референс также будет убран из сцен ')) +
                boundScenes.join(', ') +
                '.'
              : tr('Референс будет удалён из общей библиотеки.')}
          </p>
          <div className="actions">
            <Button disabled={busy} onClick={() => setRemoving(null)}>
              {tr('Отмена')}
            </Button>
            <Button
              className="danger"
              disabled={busy}
              icon={Trash2}
              onClick={() => void confirmRemoval()}
            >
              {tr('Удалить референс')}
            </Button>
          </div>
        </Dialog>
      )}
    </>
  )
}
