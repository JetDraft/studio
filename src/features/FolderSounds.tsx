import { localized, tr } from '../i18n.ts'
import { useState } from 'react'
import { Link2, PencilLine, Plus, Sparkles, Volume2 } from 'lucide-react'
import { api, submitJobs, upload } from '../api'
import { assistantCardProps } from '../assistantContext'
import { AssistantCardTitle } from '../components/AssistantCardTitle'
import { JobProgress } from '../components/GenerationStatus'
import { ProviderModelFields } from '../components/ProviderModelFields'
import { useAudioModelOptions } from '../components/AudioModelOptions'
import { Button, Dialog, Field, FilePick, Glyph } from '../components/UI'
import { isActiveJob, jobErrorMessage } from '../generationActivity'
import { secondsText, uid, type FolderSound, type ProjectFolder } from '../model'
import { useStudio } from '../session'
import { useMedia } from '../storage'

const roles = localized({ ambience: 'Атмосфера', effect: 'Звуковой эффект', music: 'Музыка' })

function SoundEditor({ folder, sound, close }: { folder: ProjectFolder; sound?: FolderSound; close: () => void }) {
  const { commit, p } = useStudio()
  const [name, setName] = useState(sound?.name || '')
  const [role, setRole] = useState<FolderSound['role']>(sound?.role || 'ambience')
  const [context, setContext] = useState(sound?.context || '')
  const [description, setDescription] = useState(sound?.description || '')
  const [seconds, setSeconds] = useState(sound?.seconds)
  const duration = seconds ?? (role === 'effect' ? 3 : 12)
  const [file, setFile] = useState<File>()
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const valid = name.trim() && (description.trim() || file || sound?.url)

  async function save() {
    if (!valid || saving) return
    setSaving(true)
    setError('')
    try {
      const url = file ? await upload(file) : sound?.url || ''
      const next = { ...sound, id: sound?.id || uid(), name: name.trim(), role, context: context.trim(),
        description: description.trim(), url, ...(!url && { seconds: duration }),
        origin: sound?.origin || { projectId: p.id, episode: p.name } }
      await commit((workspace) => {
        const current = workspace.projectFolders?.find((item) => item.id === folder.id)
        if (!current) throw Error(tr('Папка уже удалена.'))
        const content = current.content || { visuals: [], sounds: [] }
        if (sound && JSON.stringify(content.sounds.find((item) => item.id === sound.id)) !== JSON.stringify(sound))
          throw Error(tr('Запись изменилась. Откройте её снова.'))
        const sounds = sound ? content.sounds.map((item) => item.id === sound.id ? next : item) : [...content.sounds, next]
        return { ...workspace, projectFolders: workspace.projectFolders!.map((item) =>
          item === current ? { ...current, content: { ...content, sounds } } : item) }
      })
      close()
    } catch (failure) {
      setError((failure as Error).message)
    } finally {
      setSaving(false)
    }
  }

  return <Dialog title={sound ? tr('Настроить звук') : tr('Добавить звук в папку')} sub={folder.name} close={() => !saving && close()}>
    <form className="wizard-layout" onSubmit={(e) => { e.preventDefault(); void save() }}>
      <Field label={tr('Название')}><input required maxLength={160} value={name} onChange={(e) => setName(e.target.value)} /></Field>
      <Field label={tr('Тип записи')}><select value={role} onChange={(e) => setRole(e.target.value as FolderSound['role'])}>
        {Object.entries(roles).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select></Field>
      <Field label={tr('Когда использовать')}><textarea rows={2} maxLength={1000} value={context} onChange={(e) => setContext(e.target.value)} /></Field>
      <Field label={tr('Описание звука')}><textarea rows={3} maxLength={400} value={description} onChange={(e) => setDescription(e.target.value)} /></Field>
      {!sound?.url && !file && <Field label={tr('Длительность, с')}>
        <input type="number" required min={.5} max={600} step="any" value={duration || ''}
          onChange={(e) => setSeconds(Number(e.target.value))} />
      </Field>}
      <FilePick accept=".mp3,.wav,.ogg,.m4a" disabled={saving} onPick={setFile}>
        <Glyph icon={Volume2} /> {file?.name || (sound?.url ? tr('Заменить аудиофайл') : tr('Загрузить аудиофайл'))}
      </FilePick>
      {error && <p className="error" role="alert">{error}</p>}
      <div className="actions"><Button primary type="submit" disabled={!valid || saving}>{tr('Сохранить')}</Button></div>
    </form>
  </Dialog>
}

function SoundCard({ sound, folder, edit }: { sound: FolderSound; folder: ProjectFolder; edit: () => void }) {
  const { p, w, catalog, manualOnly, changeProject, generationQueued, assistantCard, selectAssistantCard } = useStudio()
  const [modelId, setModelId] = useState('')
  const music = sound.role === 'music'
  const models = catalog.value?.catalog.audio.filter((item) => item.configured &&
    (music ? (item.storyMusic || item.role === 'music') : item.role === 'effects')) || []
  const assigned = music ? catalog.value?.defaults.musicModel : catalog.value?.defaults.effectsModel
  const model = models.find((item) => item.id === modelId) || models.find((item) => item.id === assigned) || models[0]
  const requested = sound.seconds ?? (sound.role === 'effect' ? 3 : 12)
  const duration = Math.max(model?.minSeconds ?? .5, Math.min(model?.maxSeconds ?? 600,
    model?.role === 'film-music' ? Math.ceil(requested) : requested))
  const [sceneId, setSceneId] = useState('')
  const [busy, setBusy] = useState(false)
  const options = useAudioModelOptions(model, busy)
  const [error, setError] = useState('')
  const url = useMedia(sound.url)
  const job = w.jobs.find((item) => item.folderSoundTarget?.folderId === folder.id && item.folderSoundTarget.soundId === sound.id)
  const active = isActiveJob(job) || job?.blocksGeneration
  const scene = p.scenes.find((item) => item.id === sceneId)
  const bound = scene?.soundBindings?.some((binding) => binding.soundId === sound.id)
  const episodes = w.projects.filter((project) => project.folderId === folder.id &&
    project.scenes.some((item) => item.soundBindings?.some((binding) => binding.soundId === sound.id)))

  async function generate() {
    if (busy || active || !model || !options.valid) return
    setBusy(true)
    setError('')
    try {
      const body = { kind: 'audio', operation: 'folder-sound', projectId: p.id, soundId: sound.id,
        model: model.id, ...options.params }
      const plan = await api<{ token: string }>('plan', body)
      await generationQueued(await submitJobs({ ...body, planToken: plan.token }))
    } catch (failure) {
      setError((failure as Error).message)
    } finally { setBusy(false) }
  }

  async function bind() {
    if (!sceneId || busy) return
    setBusy(true)
    setError('')
    try {
      await changeProject((project) => {
        if (project.folderId !== folder.id || !project.scenes.some((item) => item.id === sceneId))
          throw Error(tr('Сцена или папка изменилась.'))
        return { ...project, scenes: project.scenes.map((item) => {
          if (item.id !== sceneId) return item
          const bindings = (item.soundBindings || []).filter((binding) => binding.soundId !== sound.id)
          if (!bound) bindings.push({ soundId: sound.id, at: 0, gain: .35 })
          return { ...item, soundBindings: bindings }
        }) }
      }, bound ? 'Снят общий звук' : 'Назначен общий звук', sound.name, p.id)
    } catch (failure) {
      setError((failure as Error).message)
    } finally { setBusy(false) }
  }

  const card = { kind: 'block', id: sound.id, title: sound.name } as const
  return <article className="studio-card wizard-layout" {...assistantCardProps(card, assistantCard, selectAssistantCard)}>
    <div className="wizard-row"><div><strong><AssistantCardTitle card={card} /></strong><p className="note">{roles[sound.role]}</p></div>
      <Button icon={PencilLine} onClick={edit}>{tr('Редактировать')}</Button>
    </div>
    {sound.context && <p className="note">{sound.context}</p>}
    {episodes.length > 0 && <p className="note">{tr('Используется в ')}{episodes.map((episode) => episode.name).join(', ')}</p>}
    {url && <audio controls preload="none" src={url} aria-label={sound.name} />}
    {active && job && <JobProgress job={job} />}
    {!manualOnly && !sound.url && sound.description && !active && <>
      <p className="note">{sound.description}</p>
      <div className="fields-2"><ProviderModelFields models={models} model={model}
        label={music ? tr('Модель музыки по сюжету') : tr('Модель эффектов')} disabled={busy}
        onChange={(item) => setModelId(item.id)} /></div>
      {options.field}
      {model && <small>{tr('Длительность')} · {secondsText(duration)}
        {model.provider === 'runpod' && ' · ' + tr('Оплачивается время работы GPU, включая запуск и ожидание перед выключением.')}</small>}
    </>}
    {job?.status === 'error' && !sound.url && <p className="error">{jobErrorMessage(job)}</p>}
    <div className="wizard-row">
      <Field label={tr('Сцена')}><select value={sceneId} onChange={(e) => setSceneId(e.target.value)}>
        <option value="">{tr('Выберите сцену')}</option>
        {p.scenes.map((item) => <option value={item.id} key={item.id}>{item.name}</option>)}
      </select></Field>
      <div className="wizard-buttons">
        <Button icon={Link2} disabled={!sceneId || busy} onClick={() => void bind()}>{bound ? tr('Снять со сцены') : tr('Назначить сцене')}</Button>
        {!manualOnly && !sound.url && sound.description && <Button icon={Sparkles} disabled={!model || !options.valid || busy || !!active}
          onClick={() => void generate()}>{tr('Сгенерировать звук')}</Button>}
      </div>
    </div>
    {error && <p className="error" role="alert">{error}</p>}
  </article>
}

export function FolderSounds({ folder, embedded = false }: { folder: ProjectFolder; embedded?: boolean }) {
  const [editor, setEditor] = useState<{ sound?: FolderSound }>()
  return <section className="wizard-layout folder-sounds" aria-label={tr('Звуки папки')}>
    <div className="wizard-row"><h2 className="studio-icon-title"><Glyph icon={Volume2} />{embedded ? folder.name : tr(' Звуки папки')}</h2>
      <Button icon={Plus} onClick={() => setEditor({})}>{tr('Добавить звук')}</Button>
    </div>
    {(folder.content?.sounds || []).map((sound) => <SoundCard key={sound.id} sound={sound} folder={folder} edit={() => setEditor({ sound })} />)}
    {editor && <SoundEditor folder={folder} sound={editor.sound} close={() => setEditor(undefined)} />}
  </section>
}
