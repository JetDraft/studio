import { locale, tr } from '../i18n.ts'
import { useState } from 'react'
import { Button, Dialog, Field } from '../components/UI'
import { updateScene } from '../model'
import { useStudio } from '../session'
import { noTransition, sceneTransitions, transitionNames, type SceneEdge, type Transition, type TransitionKind, type TransitionTarget } from '../transitions'

export function TransitionEditor({ target, close }: {
  target: TransitionTarget; close: () => void
}) {
  const { p, changeProject } = useStudio()
  const [{ edge, both }, setLocation] = useState({ edge: target.edge, both: false })
  const [changes, setChanges] = useState<Partial<Record<SceneEdge, Transition | null>>>({})
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const index = p.scenes.findIndex((scene) => scene.id === target.sceneId)
  if (index < 0) return <Dialog title={tr('Переход')} close={close}>{tr('Сцена уже удалена.')}</Dialog>
  const name = p.scenes[index].name
  const { entry, exit, inheritStart, inheritEnd } = sceneTransitions(p, index)
  const saved = edge === 'start' ? entry : exit
  const inherit = edge === 'start' ? inheritStart : inheritEnd
  const selected = changes[edge] !== undefined ? changes[edge] : saved ?? (inherit ? null : noTransition)
  const transition = both ? selected ?? noTransition : selected
  const frames = transition?.frames ?? noTransition.frames
  function edit(value: Transition | null) {
    setChanges((previous) => both ? { start: value, end: value } : { ...previous, [edge]: value })
  }
  async function save() {
    setSaving(true)
    setError('')
    const start = both || edge === 'start' ? transition : changes.start
    const end = both || edge === 'end' ? transition : changes.end
    try {
      await changeProject((project) => {
        if (!project.scenes.some((scene) => scene.id === target.sceneId)) throw Error(tr('Сцена уже удалена.'))
        return updateScene(project, target.sceneId, {
          ...(start !== undefined && { transitionStart: start ?? undefined }),
          ...(start === null && { transitionIn: undefined }),
          ...(end !== undefined && { transitionEnd: end ?? undefined }),
        }, false)
      }, 'Изменён переход сцены', name)
      close()
    } catch (e) { setError((e as Error).message); setSaving(false) }
  }
  return <Dialog title={tr('Переход')} sub={name} close={close}>
    <Field label={tr('Место на таймлайне')}>
      <select value={both ? 'both' : edge} disabled={saving} onChange={(e) => {
        const location = e.target.value as SceneEdge | 'both'
        setLocation(location === 'both' ? { edge, both: true } : { edge: location, both: false })
      }}>
        <option value="start">{tr('Начало сцены')}</option>
        <option value="end">{tr('Конец сцены')}</option>
        <option value="both">{tr('Начало и конец сцены')}</option>
      </select>
    </Field>
    <Field label={tr('Эффект')}>
      <select value={transition?.type ?? ''} disabled={saving} onChange={(e) => {
        const type = e.target.value as TransitionKind | ''
        edit(type ? { type, frames } : null)
      }}>
        {inherit && !both && <option value="">{tr('Затемнение из настроек фильма')}</option>}
        {Object.entries(transitionNames).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select>
    </Field>
    {transition && transition.type !== 'cut' && <Field label={tr('Длительность')}>
      <select value={frames} disabled={saving} onChange={(e) => edit({ ...transition, frames: Number(e.target.value) })}>
        {Array.from(new Set([6, 12, 24, 36, 48, frames])).sort((a, b) => a - b).map((n) =>
          <option key={n} value={n}>{(n / 24).toLocaleString(locale, { maximumFractionDigits: 2 })}{tr(' с')}</option>)}
      </select>
    </Field>}
    {error && <p role="alert" className="error">{error}</p>}
    <div className="actions"><Button primary disabled={saving} onClick={() => void save()}>{tr('Применить')}</Button></div>
  </Dialog>
}
