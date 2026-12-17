import { modelLabel, tr } from '../i18n.ts'
import { useEffect, useState, type FormEvent } from 'react'
import { Check, RotateCcw } from 'lucide-react'
import { api } from '../api'
import { Button, Field } from '../components/UI'
import { PromptTemplateEditor } from './PromptTemplateEditor'

type Prompt = { id: string; group: string; title: string; default: string; models: string[];
  modelLabels?: Record<string, string>; inheritsFrom?: Record<string, string>; overrides: Record<string, string> }
type PromptLibrary = { revision: string; items: Prompt[] }

export function PromptEditor() {
  const [showTemplates, setShowTemplates] = useState(false)
  return <div className="wizard-layout">
    <div className="tabs settings-tabs" role="group" aria-label={tr('Разделы редактора промптов')}>
      <Button className={showTemplates ? '' : 'chosen'} aria-pressed={!showTemplates}
        onClick={() => setShowTemplates(false)}>{tr('Промпты задач')}</Button>
      <Button className={showTemplates ? 'chosen' : ''} aria-pressed={showTemplates}
        onClick={() => setShowTemplates(true)}>{tr('Шаблоны')}</Button>
    </div>
    <div hidden={showTemplates}><TaskPrompts /></div>
    <div hidden={!showTemplates}><PromptTemplateEditor active={showTemplates} /></div>
  </div>
}

function TaskPrompts() {
  const [library, setLibrary] = useState<PromptLibrary>()
  const [task, setTask] = useState('assistant')
  const [model, setModel] = useState('')
  const [drafts, setDrafts] = useState<Record<string, string>>({})
  const [error, setError] = useState('')
  const [status, setStatus] = useState('')
  const [busy, setBusy] = useState(false)
  const [reload, setReload] = useState(0)

  useEffect(() => {
    const controller = new AbortController()
    api<PromptLibrary>('prompts', undefined, undefined, controller.signal).then((data) => {
      if (!controller.signal.aborted) { setLibrary(data); setError('') }
    }).catch((failure) => {
      if (!controller.signal.aborted) setError(failure.message)
    })
    return () => controller.abort()
  }, [reload])

  const prompt = library?.items.find((item) => item.id === task) || library?.items[0]
  const key = task + '\n' + model
  const inherited = (model && (prompt?.overrides[prompt.inheritsFrom?.[model] || ''] || prompt?.overrides[''])) || prompt?.default || ''
  const saved = prompt?.overrides[model] ?? inherited
  const text = drafts[key] ?? saved
  const changed = text !== saved

  function selectTask(id: string) {
    setTask(id)
    setModel('')
    setStatus('')
    setError('')
  }

  async function save(event?: FormEvent, restore = false) {
    event?.preventDefault()
    if (!prompt || !library || busy) return
    setBusy(true)
    setStatus('')
    setError('')
    try {
      setLibrary(await api<PromptLibrary>('prompts', {
        task: prompt.id, model, text: restore ? null : text, revision: library.revision,
      }, 'PUT'))
      setDrafts((current) => {
        const next = { ...current }
        delete next[key]
        return next
      })
      setStatus(restore ? tr('Промпт восстановлен') : tr('Промпт сохранён'))
    } catch (failure) { setError((failure as Error).message) }
    finally { setBusy(false) }
  }

  const groups = [...new Set(library?.items.map((item) => item.group))]
  return <div className="prompts-layout">
    <nav aria-label={tr('Задачи агентов')} className="studio-card prompts-list">
      {groups.map((group) => <div key={group}>
        <h3>{tr(group)}</h3>
        {library?.items.filter((item) => item.group === group).map((item) => <Button key={item.id}
          aria-current={item.id === prompt?.id ? 'page' : undefined} disabled={busy}
          onClick={() => selectTask(item.id)}>
          {tr(item.title)}
        </Button>)}
      </div>)}
    </nav>
    <form className="studio-card wizard-layout prompt-form" onSubmit={(event) => void save(event)}>
      {!library && !error && <p role="status">{tr('Загружаем инструкции…')}</p>}
      {prompt && <>
        <div className="prompts-compact"><Field label={tr('Задача агента')}>
          <select value={task} disabled={busy} onChange={(e) => selectTask(e.target.value)}>
            {groups.map((group) => <optgroup label={tr(group)} key={group}>
              {library?.items.filter((item) => item.group === group).map((item) => <option key={item.id} value={item.id}>{tr(item.title)}</option>)}
            </optgroup>)}
          </select>
        </Field></div>
        <h2>{tr(prompt.title)}</h2>
        <Field label={tr('Модель')}>
          <select value={model} disabled={busy} onChange={(e) => { setModel(e.target.value); setStatus(''); setError('') }}>
            <option value="">{tr('Общий промпт задачи')}</option>
            {prompt.models.map((id) => <option key={id} value={id}>{modelLabel(prompt.modelLabels?.[id] || id)}{prompt.overrides[id] ? tr(' · свой промпт') : ''}</option>)}
          </select>
        </Field>
        <p className="note">{model ? tr('Свой промпт действует для этой модели в выбранной задаче. По умолчанию используется общий.')
          : tr('Общий промпт применяется, когда для модели нет своей версии.')}</p>
        <Field label={tr('Текст промпта')}>
          <textarea rows={17} value={text} maxLength={48000} disabled={busy} spellCheck={false}
            onChange={(e) => { setStatus(''); setDrafts({ ...drafts, [key]: e.target.value }) }} />
        </Field>
        <div className="actions">
          <Button icon={RotateCcw} disabled={busy || (!changed && prompt.overrides[model] === undefined)} onClick={() => {
            if (prompt.overrides[model] !== undefined) void save(undefined, true)
            else setDrafts({ ...drafts, [key]: saved })
          }}>{model ? tr('Использовать общий') : tr('Восстановить исходный')}</Button>
          <Button primary type="submit" icon={Check} disabled={busy || !changed || !text.trim()}>{busy ? tr('Сохраняем…') : tr('Сохранить промпт')}</Button>
        </div>
        {(changed || prompt.overrides[model] !== undefined) && <details className="wizard-source">
          <summary>{model ? tr('Общий промпт задачи') : tr('Исходный промпт')}</summary>
          <pre>{inherited}</pre>
        </details>}
        {status && <p role="status">{status}</p>}
      </>}
      {error && <div>
        <p role="alert" className="error">{error}</p>
        <Button onClick={() => setReload((value) => value + 1)}>{tr('Загрузить актуальную версию')}</Button>
      </div>}
    </form>
  </div>
}
