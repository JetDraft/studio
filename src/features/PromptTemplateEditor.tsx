import { tr } from '../i18n.ts'
import { useRef, useState, type FormEvent } from 'react'
import { Check, Plus, Trash2 } from 'lucide-react'
import { Button, Dialog, Field } from '../components/UI'
import { uid } from '../model'
import { savePromptTemplates, usePromptTemplates, type PromptTemplate } from '../promptTemplates'

const emptyTemplate = { title: '', text: '' }

export function PromptTemplateEditor({ active }: { active: boolean }) {
  const { library, error: loadError, reload } = usePromptTemplates(active)
  const [selection, setSelection] = useState<string>()
  const [drafts, setDrafts] = useState<Record<string, typeof emptyTemplate>>({})
  const [busy, setBusy] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const [saveError, setSaveError] = useState('')
  const [status, setStatus] = useState('')
  const titleInput = useRef<HTMLInputElement>(null)
  const selected = selection ?? library?.items[0]?.id ?? ''
  const saved = library?.items.find((item) => item.id === selected)
  const baseline = saved ?? emptyTemplate
  const draft = drafts[selected] ?? baseline
  const changed = draft.title !== baseline.title || draft.text !== baseline.text
  const error = saveError || loadError

  function select(id: string) {
    setSelection(id)
    setSaveError('')
    setStatus('')
  }

  function edit(field: 'title' | 'text', value: string) {
    setDrafts((current) => ({ ...current, [selected]: { ...draft, [field]: value } }))
    setStatus('')
  }

  async function commit(items: PromptTemplate[], nextSelection?: string) {
    if (!library || busy) return
    setBusy(true)
    setDeleting(false)
    setSaveError('')
    setStatus('')
    try {
      await savePromptTemplates(items, library.revision)
      setDrafts((current) => {
        const next = { ...current }
        delete next[selected]
        return next
      })
      setSelection(nextSelection)
      setStatus(nextSelection ? tr('Шаблон сохранён') : tr('Шаблон удалён'))
    } catch (failure) {
      setSaveError((failure as Error).message)
    } finally {
      setBusy(false)
    }
  }

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const title = draft.title.trim()
    const text = draft.text.trim()
    if (!library || !title || !text || !changed) return
    const item = { id: saved?.id ?? uid(), title, text }
    const items = saved ? library.items.map((previous) => previous.id === saved.id ? item : previous)
      : [...library.items, item]
    void commit(items, item.id)
  }

  return (
    <form className="studio-card wizard-layout prompt-form" onSubmit={save}>
      {!library && !error && <p role="status">{tr('Загружаем шаблоны…')}</p>}
      {library && <>
        <div className="prompt-template-picker">
          <Field label={tr('Шаблон')}>
            <select value={saved?.id ?? ''} disabled={busy} onChange={(event) => select(event.target.value)}>
              {!saved && <option value="">{tr('Новый шаблон')}</option>}
              {library.items.map((item) => <option key={item.id} value={item.id}>{tr(item.title)}</option>)}
            </select>
          </Field>
          <Button icon={Plus} disabled={busy || selected === ''} onClick={() => {
            select('')
            titleInput.current?.focus()
          }}>{tr('Новый шаблон')}</Button>
        </div>
        <Field label={tr('Название')}>
          <input ref={titleInput} value={draft.title} maxLength={80} disabled={busy} required
            onChange={(event) => edit('title', event.target.value)} />
        </Field>
        <Field label={tr('Текст шаблона')}>
          <textarea rows={12} value={draft.text} maxLength={48000} disabled={busy} required
            onChange={(event) => edit('text', event.target.value)} />
        </Field>
        <div className="actions">
          {saved && <Button icon={Trash2} disabled={busy} onClick={() => setDeleting(true)}>{tr('Удалить шаблон')}</Button>}
          <Button type="submit" primary icon={Check} disabled={busy || !changed || !draft.title.trim() || !draft.text.trim()}>
            {busy ? tr('Сохраняем…') : tr('Сохранить шаблон')}
          </Button>
        </div>
        {status && <p role="status">{status}</p>}
      </>}
      {error && <div>
        <p role="alert" className="error">{error}</p>
        <Button disabled={busy} onClick={() => { setSaveError(''); reload() }}>{tr('Загрузить актуальную версию')}</Button>
      </div>}
      {library && saved && deleting && <Dialog title={tr('Удалить шаблон?')} close={() => setDeleting(false)}
        footer={<Button icon={Trash2} className="danger"
          onClick={() => void commit(library.items.filter((item) => item.id !== saved.id))}>{tr('Удалить шаблон')}</Button>}>
        <p>{tr('Шаблон «')}{tr(saved.title)}{tr('» будет удалён.')}</p>
      </Dialog>}
    </form>
  )
}
