import { systemMessage, tr } from '../i18n.ts'
import { useEffect, useRef, useState, type ClipboardEvent, type FormEvent } from 'react'
import {
  Check,
  Copy,
  FileText,
  FolderOpen,
  ListVideo,
  LoaderCircle,
  Paperclip,
  Plus,
  Send,
  Square,
  Trash2,
  X,
} from 'lucide-react'
import {
  api,
  assistantProviderNames,
  notifyWorkspace,
  serverUrl,
  upload,
  type AssistantSettings,
} from '../api'
import { Button, Dialog, Glyph, IconButton } from '../components/UI'
import type { AssistantViewContext } from '../assistantContext'
import { clipboardFiles, storyboardImageFile } from '../ingest'
import { uid, type Job } from '../model'
import { currentPage, openProject } from '../navigation'
import { usePromptTemplates } from '../promptTemplates'
import { panelTitle, useStudio, type Panel } from '../session'
import { productionContext } from '../assistantContext'
import { AssistantDivider } from './AssistantDivider'

const MAX_MESSAGE = 120000
const MAX_ATTACHMENTS = 12
const turnsPath = 'assistant/turns'
const dialogsPath = 'assistant/dialogs'
const selectionKey = 'kontrplan.assistant.dialog'

type Attachment = { asset: string; name: string; mime?: string }
type Draft = { message: string; attachments: Attachment[] }
const emptyDraft: Draft = { message: '', attachments: [] }
type AuthorEntry = {
  id: string
  message: string
  attachments?: Attachment[]
}
type Activity = { id: string; text: string }
type Turn = AuthorEntry & {
  dialogId: string
  assistantModel?: string
  assistantProvider?: string
  assistantProviderLabel?: string
  status: 'queued' | 'running' | 'done' | 'error' | 'cancelled'
  answer?: string
  error?: string
  progress?: string
  projects?: { id: string; name: string; wizard?: boolean; wizardRunId?: string }[]
  jobIds?: string[]
  followups?: AuthorEntry[]
  handledFollowups?: number
  activity?: Activity[]
}
type DialogSummary = { id: string; title: string }
type Inbox = {
  dialogs: DialogSummary[]
  dialogId: string | null
  turns: Turn[]
  settings: AssistantSettings
  available: boolean
}
const emptyTurns: Turn[] = []

function rememberedDialog() {
  try {
    return sessionStorage.getItem(selectionKey)
  } catch {
    return null
  }
}

function inProgress(turn: Turn) {
  return turn.status === 'queued' || turn.status === 'running'
}

function AttachmentList({
  files,
  remove,
}: {
  files: Attachment[]
  remove?: (asset: string) => void
}) {
  if (!files.length) return null
  return (
    <ul className="assistant-attachments" aria-label={tr('Вложения')}>
      {files.map((file) => {
        const url = serverUrl(file.asset)
        const image = file.mime?.startsWith('image/') || /\.(png|jpe?g|webp)$/i.test(file.name)
        return (
          <li key={file.asset}>
            <a href={url + '?download=true'} title={tr('Скачать ') + file.name} download={file.name}>
              {image ? (
                <img src={url} alt="" loading="lazy" />
              ) : (
                <Glyph icon={FileText} size={15} />
              )}
              <span>{file.name}</span>
            </a>
            {remove && (
              <IconButton
                icon={X}
                label={tr('Убрать ') + file.name}
                onClick={() => remove(file.asset)}
              />
            )}
          </li>
        )
      })}
    </ul>
  )
}

function AuthorMessage({ entry, waiting = false }: { entry: AuthorEntry; waiting?: boolean }) {
  return (
    <div className="assistant-message">
      {entry.message && <p>{entry.message}</p>}
      <AttachmentList files={entry.attachments || []} />
      {waiting && <small>{tr('Доставлено помощнику')}</small>}
      {entry.message && <CopyMessage text={entry.message} label={tr('Копировать сообщение')} />}
    </div>
  )
}

async function copyText(text: string) {
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text)
      return true
    } catch {
      // Copying may still work through a text selection on a local network.
    }
  }
  const previousFocus = document.activeElement
  const field = document.createElement('textarea')
  field.value = text
  field.readOnly = true
  field.tabIndex = -1
  Object.assign(field.style, {
    position: 'fixed',
    inset: '0 auto auto 0',
    width: '1px',
    height: '1px',
    opacity: '0',
  })
  document.body.append(field)
  try {
    field.focus({ preventScroll: true })
    field.select()
    return document.execCommand('copy')
  } catch {
    return false
  } finally {
    field.remove()
    if (previousFocus instanceof HTMLElement) previousFocus.focus({ preventScroll: true })
  }
}

function CopyMessage({ text, label }: { text: string; label: string }) {
  const [feedback, setFeedback] = useState<'copied' | 'error'>()
  useEffect(() => {
    if (!feedback) return
    const timer = window.setTimeout(() => setFeedback(undefined), 1800)
    return () => window.clearTimeout(timer)
  }, [feedback])
  return (
    <div className="assistant-copy-tools">
      <span className="assistant-copy-feedback" role="status">
        {feedback === 'copied'
          ? tr('Скопировано')
          : feedback === 'error'
            ? tr('Не удалось скопировать текст')
            : ''}
      </span>
      <IconButton
        icon={feedback === 'copied' ? Check : Copy}
        label={label}
        className="assistant-copy"
        data-copied={feedback === 'copied' || undefined}
        onClick={async () => setFeedback((await copyText(text)) ? 'copied' : 'error')}
      />
    </div>
  )
}

function ActivityList({ entries }: { entries: Activity[] }) {
  return (
    <ul className="assistant-activity">
      {entries.map((entry) => (
        <li key={entry.id}>{entry.text}</li>
      ))}
    </ul>
  )
}

function RunProgress({ turn, jobs }: { turn: Turn; jobs: Job[] }) {
  const total = turn.jobIds?.length || 0
  const updated = jobs.filter((job) => turn.jobIds?.includes(job.id))
  const finished = updated.filter((job) => job.status !== 'queued' && job.status !== 'running')
  const ready = finished.filter((job) => job.status === 'done').length
  const problems = finished.filter((job) => job.status === 'error' || job.status === 'stale').length
  return (
    <div className="assistant-run">
      <p className="assistant-progress" role="status">
        <Glyph icon={LoaderCircle} size={15} />
        <span>{systemMessage(turn.progress) || tr('В очереди')}</span>
      </p>
      {total > 0 && (
        <div className="assistant-job-progress">
          <span>
            {tr('Готово ')}{ready}{tr(' из ')}{total}
            {problems > 0 && tr(' · Ошибки или устаревшие результаты {0}', problems)}
          </span>
          <progress aria-label={tr('Завершено заданий генерации')} max={total} value={finished.length} />
        </div>
      )}
      {!!turn.activity?.length && <ActivityList entries={turn.activity.slice(-4)} />}
    </div>
  )
}

export function Assistant({ visible, close, section }: { visible: boolean; close: () => void; section?: Panel }) {
  const { p, s, panel, manualOnly, assistantCard, selectAssistantCard, w, open, refresh } = useStudio()
  const { library: templates, error: templateError } = usePromptTemplates(visible)
  const [data, setData] = useState<Inbox>()
  const [dialogId, setDialogId] = useState(rememberedDialog)
  const [drafts, setDrafts] = useState<Record<string, Draft>>({})
  const [deleteTarget, setDeleteTarget] = useState<DialogSummary>()
  const [pending, setPending] = useState(false)
  const [filesBusy, setFilesBusy] = useState(false)
  const [error, setError] = useState('')
  const [fetchError, setFetchError] = useState('')
  const loading = !data || data.dialogId !== dialogId
  const turns = loading ? emptyTurns : data.turns
  const selected = data?.dialogs.find((item) => item.id === dialogId)
  const active = turns.find(inProgress)
  const draftKey = dialogId ?? ''
  const { message, attachments } = drafts[draftKey] ?? emptyDraft
  const requests = useRef(new Map<string, { content: string; id: string }>())
  const wizardTurns = useRef(new Map<string, string>())
  const shown = useRef(visible)
  const createRequest = useRef<string>(undefined)
  const assistant = useRef<HTMLElement>(null)
  const composer = useRef<HTMLTextAreaElement>(null)
  const [direction, setDirection] = useState('')
  useEffect(() => {
    const receive = (event: Event) => setDirection((event as CustomEvent<string>).detail)
    window.addEventListener('kontrplan-director', receive)
    return () => window.removeEventListener('kontrplan-director', receive)
  }, [])
  useEffect(() => {
    if (!direction || !visible || loading) return
    setDrafts((items) => {
      const draft = items[draftKey] ?? emptyDraft
      return { ...items, [draftKey]: { ...draft, message: [draft.message, direction].filter(Boolean).join('\n') } }
    })
    setDirection('')
    composer.current?.focus()
  }, [direction, visible, loading, draftKey])
  const files = useRef<HTMLInputElement>(null)
  const uploadingFiles = useRef(false)
  const history = useRef<HTMLDivElement>(null)
  const followHistory = useRef(true)
  const latest = turns.at(-1)
  const provider = active?.assistantProvider ?? data?.settings.provider
  const model = active?.assistantModel ?? data?.settings.model
  const modelLabel = provider && `${active?.assistantProviderLabel || data?.settings.providerLabel || assistantProviderNames[provider] || provider} · ${model}`
  const busy = pending || filesBusy
  const viewContext: AssistantViewContext = {
    page: section ? { kind: section.kind, title: panelTitle(section, s, manualOnly) } : { kind: 'editor', title: tr('Монтаж') },
    dialog: panel && panel !== section ? { kind: panel.kind, title: panelTitle(panel, s, manualOnly) } : undefined,
    card: assistantCard || (s && (!section || section.scope === 'scene') ? { kind: 'scene', id: s.id, title: s.name } : undefined),
  }
  const card = viewContext.card
  const cardTitle = card?.kind === 'block' ? tr(card.title) : card?.kind === 'voice'
    ? card.title.replace(/ · Голос$/, ' · ' + tr('Голос')) : card?.title
  const canSend =
    !!data?.available &&
    (!!active || data.settings.configured) &&
    !loading &&
    !busy &&
    (!!message.trim() || attachments.length > 0)

  useEffect(() => {
    shown.current = visible
    if (!visible) wizardTurns.current.clear()
    if (!visible) return
    assistant.current?.focus({ preventScroll: true })
    followHistory.current = true
  }, [visible])

  useEffect(() => {
    try {
      if (dialogId) sessionStorage.setItem(selectionKey, dialogId)
      else sessionStorage.removeItem(selectionKey)
    } catch {}
  }, [dialogId])

  useEffect(() => {
    if (!visible || pending) return
    const controller = new AbortController()
    const path = dialogId ? turnsPath + '?dialogId=' + encodeURIComponent(dialogId) : turnsPath
    let timer: number
    async function poll() {
      let delay = 6000
      try {
        const result = await api<Inbox>(path, undefined, undefined, controller.signal)
        if (controller.signal.aborted) return
        setData(result)
        setDialogId(result.dialogId)
        setFetchError('')
        if (result.turns.some(inProgress)) delay = 2000
      } catch (failure) {
        if (controller.signal.aborted) return
        setFetchError((failure as Error).message)
      }
      timer = window.setTimeout(poll, delay)
    }
    void poll()
    return () => {
      controller.abort()
      window.clearTimeout(timer)
    }
  }, [visible, dialogId, pending])

  useEffect(() => {
    if (!visible) return
    for (const turn of turns) {
      const source = wizardTurns.current.get(turn.id)
      if (!source) continue
      const project = turn.projects?.find((item) => item.wizardRunId === turn.id)
      if (!project && inProgress(turn)) continue
      wizardTurns.current.delete(turn.id)
      if (project && source === JSON.stringify(currentPage())) void refresh().then(() => {
        if (shown.current && source === JSON.stringify(currentPage())) openProject(project.id)
      })
    }
  }, [visible, turns, refresh])

  useEffect(() => {
    const list = history.current
    if (visible && list && followHistory.current) list.scrollTop = list.scrollHeight
  }, [
    visible,
    loading,
    dialogId,
    latest?.id,
    latest?.status,
    latest?.answer,
    latest?.projects?.length,
    latest?.jobIds?.length,
    latest?.followups?.length,
    latest?.activity?.at(-1)?.id,
  ])

  function changeDraft(change: (draft: Draft) => Draft) {
    setDrafts((items) => ({ ...items, [draftKey]: change(items[draftKey] ?? emptyDraft) }))
  }

  function insertTemplate(id: string) {
    const template = templates?.items.find((item) => item.id === id)
    if (!template) return
    const text = message ? message + '\n\n' + template.text : template.text
    if (text.length > MAX_MESSAGE) {
      setError(tr('Шаблон не помещается. Сократите текст сообщения.'))
      return
    }
    changeDraft((draft) => ({ ...draft, message: text }))
    setError('')
    window.requestAnimationFrame(() => {
      const field = composer.current
      if (field?.value !== text) return
      field.focus({ preventScroll: true })
      field.setSelectionRange(text.length, text.length)
      field.scrollTop = field.scrollHeight
    })
  }

  function selectDialog(id: string | null) {
    setDialogId(id)
    setError('')
    setFetchError('')
    followHistory.current = true
  }

  async function newDialog() {
    setPending(true)
    setError('')
    try {
      const requestId = (createRequest.current ??= uid())
      const result = await api<Inbox>(dialogsPath, { requestId })
      createRequest.current = undefined
      setData(result)
      selectDialog(result.dialogId)
      composer.current?.focus({ preventScroll: true })
    } catch (failure) {
      setError((failure as Error).message)
    } finally {
      setPending(false)
    }
  }

  async function removeDialog(target: DialogSummary) {
    setPending(true)
    setError('')
    try {
      const result = await api<Inbox>(dialogsPath + '/' + target.id, undefined, 'DELETE')
      setDrafts((items) => {
        const next = { ...items }
        delete next[target.id]
        return next
      })
      requests.current.delete(target.id)
      setDeleteTarget(undefined)
      setData(result)
      selectDialog(result.dialogId)
    } catch (failure) {
      setError((failure as Error).message)
    } finally {
      setPending(false)
    }
  }

  function updateTurn(turn: Turn) {
    setData((previous) => {
      if (!previous) return previous
      const existing = previous.dialogId === turn.dialogId ? previous.turns : emptyTurns
      return {
        ...previous,
        dialogId: turn.dialogId,
        dialogs: previous.dialogs.some((item) => item.id === turn.dialogId)
          ? previous.dialogs
          : [{ id: turn.dialogId, title: tr('Новый диалог') }, ...previous.dialogs],
        turns: existing.some((item) => item.id === turn.id)
          ? existing.map((item) => (item.id === turn.id ? turn : item))
          : [...existing, turn],
      }
    })
    setDialogId(turn.dialogId)
  }

  async function addFiles(selected: File[], fromClipboard = false) {
    if (pending || loading || uploadingFiles.current) return
    if (selected.length + attachments.length > MAX_ATTACHMENTS) {
      setError(tr('К одному сообщению можно прикрепить до 12 материалов.'))
      return
    }
    uploadingFiles.current = true
    setFilesBusy(true)
    setError('')
    const failed = []
    try {
      for (const file of selected) {
        try {
          const material = fromClipboard && file.type.startsWith('image/') ? await storyboardImageFile(file) : file
          const asset = await upload(material)
          changeDraft((draft) => ({
            ...draft,
            attachments: [...draft.attachments, { name: material.name, asset, mime: material.type }],
          }))
        } catch (failure) {
          failed.push(`${file.name}. ${(failure as Error).message}`)
        }
      }
    } finally {
      if (failed.length) setError(failed.join('\n'))
      uploadingFiles.current = false
      setFilesBusy(false)
    }
  }

  function paste(e: ClipboardEvent<HTMLElement>) {
    const field = composer.current
    if (!visible || loading || !field || e.defaultPrevented ||
        (e.target instanceof Element && e.target.closest('dialog'))) return
    const selected = clipboardFiles(e.clipboardData)
    if (selected.length) {
      e.preventDefault()
      void addFiles(selected, true)
      return
    }
    if (e.target === field) return
    const text = e.clipboardData.getData('text/plain')
    if (!text) return
    e.preventDefault()
    const { selectionStart, selectionEnd } = field
    const available = MAX_MESSAGE - field.value.length + selectionEnd - selectionStart
    const inserted = text.replace(/\r\n?/g, '\n').slice(0, Math.max(0, available))
    field.focus({ preventScroll: true })
    field.setRangeText(inserted, selectionStart, selectionEnd, 'end')
    const next = field.value
    changeDraft((draft) => ({ ...draft, message: next }))
  }

  async function send(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    if (!canSend) return
    const source = JSON.stringify(currentPage())
    const body = {
      dialogId,
      message,
      projectId: p.id || null,
      viewContext: productionContext(viewContext),
      attachments: attachments.map(({ asset }) => ({ assetId: asset.slice(4) })),
    }
    const content = JSON.stringify(body)
    const previous = requests.current.get(draftKey)
    const requestId = previous?.content === content ? previous.id : uid()
    requests.current.set(draftKey, { content, id: requestId })
    setPending(true)
    setError('')
    try {
      const turn = await api<Turn>(turnsPath, { ...body, requestId })
      if (shown.current) wizardTurns.current.set(turn.id, source)
      updateTurn(turn)
      requests.current.delete(draftKey)
      const sent = new Set(attachments.map((file) => file.asset))
      setDrafts((items) => {
        const draft = items[draftKey] ?? emptyDraft
        const next = { ...items }
        delete next[draftKey]
        next[turn.dialogId] = {
          message: draft.message === body.message ? '' : draft.message,
          attachments: draft.attachments.filter((file) => !sent.has(file.asset)),
        }
        return next
      })
      followHistory.current = true
    } catch (failure) {
      setError((failure as Error).message)
    } finally {
      setPending(false)
    }
  }

  async function stop(turn: Turn) {
    setError('')
    setPending(true)
    try {
      const updated = await api<Turn>(turnsPath + '/' + turn.id + '/cancel', {})
      updateTurn(updated)
      notifyWorkspace()
    } catch (failure) {
      setError((failure as Error).message)
    } finally {
      setPending(false)
    }
  }

  return (
    <aside
      id="studio-assistant"
      className="assistant"
      ref={assistant}
      tabIndex={-1}
      aria-label={tr('ИИ-помощник')}
      hidden={!visible}
      onPaste={paste}
      onKeyDown={(e) => {
        if (e.key === 'Escape' && !deleteTarget) {
          e.preventDefault()
          e.stopPropagation()
          close()
        }
      }}
    >
      <AssistantDivider visible={visible} />
      <header className="assistant-dialogs">
        <select
          aria-label={tr('Диалоги ИИ-помощника')}
          title={[selected?.title, modelLabel].filter(Boolean).join('\n') || undefined}
          value={dialogId ?? ''}
          disabled={busy || !data?.dialogs.length}
          onChange={(e) => selectDialog(e.target.value)}
        >
          {!data?.dialogs.length && <option value="">{tr('Нет диалогов')}</option>}
          {data?.dialogs.map((item) => (
            <option key={item.id} value={item.id}>
              {item.title}
            </option>
          ))}
        </select>
        <Button
          icon={Plus}
          aria-label={tr('Новый диалог')}
          title={tr('Новый диалог')}
          disabled={busy || !data?.available}
          onClick={() => void newDialog()}
        >
          {tr('Новый')}
        </Button>
        <IconButton
          icon={Trash2}
          label={tr('Удалить диалог')}
          disabled={busy || loading || !selected}
          onClick={() => {
            setError('')
            setDeleteTarget(selected)
          }}
        />
      </header>
      <div
        className="assistant-history"
        ref={history}
        onScroll={(e) => {
          const { scrollTop, scrollHeight, clientHeight } = e.currentTarget
          followHistory.current = scrollHeight - scrollTop - clientHeight < 70
        }}
      >
        {loading && !fetchError && <p className="assistant-empty">{tr('Загружается история…')}</p>}
        {turns.map((turn) => (
          <article className="assistant-turn" key={turn.id}>
            <AuthorMessage entry={turn} />
            {turn.followups?.map((entry, index) => (
              <AuthorMessage
                key={entry.id}
                entry={entry}
                waiting={inProgress(turn) && index >= (turn.handledFollowups || 0)}
              />
            ))}
            {turn.answer && (
              <div>
                <p className="assistant-answer">{turn.answer}</p>
                <CopyMessage text={turn.answer} label={tr('Копировать ответ')} />
              </div>
            )}
            {inProgress(turn) ? (
              <RunProgress turn={turn} jobs={w.jobs} />
            ) : (
              !!turn.activity?.length && (
                <details className="assistant-activity-details">
                  <summary>{tr('Ход работы')}</summary>
                  <ActivityList entries={turn.activity} />
                </details>
              )
            )}
            {turn.status === 'cancelled' && (
              <p className="assistant-progress">{tr('Работа помощника остановлена')}</p>
            )}
            {turn.error && (
              <p className="error" role="status">
                {systemMessage(turn.error)}
              </p>
            )}
            {(!!turn.projects?.length || !!turn.jobIds?.length) && (
              <div className="assistant-results">
                {turn.projects?.map((project) => (
                  <Button
                    icon={FolderOpen}
                    title={project.name}
                    key={project.id}
                    onClick={async () => {
                      await refresh()
                      openProject(project.id)
                    }}
                  >
                    {project.wizard && !w.projects.find((item) => item.id === project.id)?.wizard?.approvedAt && tr('Мастер · ')}
                    {w.projects.find((item) => item.id === project.id)?.name || project.name}
                  </Button>
                ))}
                {!!turn.jobIds?.length && (
                  <Button
                    icon={ListVideo}
                    onClick={() => open({ kind: 'queue' })}
                  >
                    {tr('Задания · ')}{turn.jobIds.length}
                  </Button>
                )}
              </div>
            )}
          </article>
        ))}
      </div>
      <form className="assistant-compose" onSubmit={send}>
        {data && !data.settings.configured && (
          <Button
            className="assistant-connect"
            onClick={() => open({ kind: 'settings' })}
          >
            {tr('Подключить модель в настройках')}
          </Button>
        )}
        {(error || fetchError) && (
          <p role="status" className="error">
            {error || fetchError}
          </p>
        )}
        <AttachmentList
          files={attachments}
          remove={(asset) =>
            changeDraft((draft) => ({
              ...draft,
              attachments: draft.attachments.filter((item) => item.asset !== asset),
            }))
          }
        />
        <div className="assistant-view-context" role="group" aria-label={tr('Контекст сообщения')}>
          <span title={viewContext.dialog?.title || viewContext.page.title}>
            {viewContext.page.title}{viewContext.dialog && ' · ' + viewContext.dialog.title}
          </span>
          {viewContext.card && <div className="assistant-selected-card">
            <strong title={cardTitle}>{cardTitle}</strong>
            {assistantCard && <IconButton icon={X} label={tr('Убрать карточку из контекста')} onClick={() => selectAssistantCard()} />}
          </div>}
        </div>
        <textarea
          ref={composer}
          aria-label={tr('Задание для ИИ-помощника')}
          disabled={loading}
          placeholder={active ? tr('Дополнить задание') : tr('Что нужно сделать со сценарием?')}
          enterKeyHint="send"
          maxLength={MAX_MESSAGE}
          rows={4}
          value={message}
          onChange={(e) => {
            const text = e.target.value
            changeDraft((draft) => ({ ...draft, message: text }))
          }}
          onKeyDown={(e) => {
            if (e.key !== 'Enter' || e.nativeEvent.isComposing || (e.shiftKey && !e.ctrlKey && !e.metaKey)) return
            e.preventDefault()
            if (!e.repeat && canSend) e.currentTarget.form?.requestSubmit()
          }}
        />
        <div className="assistant-actions">
          <input
            hidden
            type="file"
            ref={files}
            multiple
            accept=".txt,.md,.rtf,.docx,.doc,.png,.jpg,.jpeg,.webp,.wav,.mp3,.m4a,.ogg,.mp4,.mov,.webm,.mkv"
            onChange={(e) => {
              const selected = Array.from(e.target.files || [])
              e.target.value = ''
              if (selected.length) void addFiles(selected)
            }}
          />
          <IconButton
            icon={Paperclip}
            label={tr('Прикрепить сценарий или медиа')}
            disabled={busy || loading}
            onClick={() => files.current?.click()}
          />
          <span className="assistant-context" title={p.name}>
            {filesBusy ? tr('Загрузка…') : p.id ? p.name : tr('Все проекты')}
          </span>
          <div className="assistant-action-buttons">
            {active && (
              <Button
                className="assistant-stop"
                icon={Square}
                aria-label={tr('Остановить помощника')}
                title={tr('Остановить помощника')}
                disabled={pending}
                onClick={() => void stop(active)}
              >
                <span>{tr('Остановить')}</span>
              </Button>
            )}
            <select
              className="assistant-templates"
              aria-label={tr('Шаблоны')}
              title={templateError || (templates && !templates.items.length ? tr('Добавьте шаблоны в редакторе промптов') : tr('Вставить шаблон'))}
              value=""
              disabled={loading || pending || !templates?.items.length}
              onChange={(event) => insertTemplate(event.target.value)}
            >
              <option value="" disabled>{tr('Шаблоны')}</option>
              {templates?.items.map((item) => <option key={item.id} value={item.id}>{tr(item.title)}</option>)}
            </select>
            <Button icon={Send} type="submit" primary className="assistant-send" disabled={!canSend}
              aria-label={tr('Отправить')} title={tr('Отправить')} aria-keyshortcuts="Enter Control+Enter Meta+Enter" />
          </div>
        </div>
        {active && !!active.jobIds?.length && (
          <p className="note">{tr('Запущенные задачи управляются в очереди генераций.')}</p>
        )}
      </form>
      {deleteTarget && (
        <Dialog
          title={tr('Удалить диалог?')}
          close={() => {
            if (pending) return
            setError('')
            setDeleteTarget(undefined)
          }}
          footer={
            <Button
              icon={Trash2}
              className="danger"
              disabled={pending}
              onClick={() => void removeDialog(deleteTarget)}
            >
              {tr('Удалить диалог')}
            </Button>
          }
        >
          <p className="assistant-delete-title">{tr('Переписка «')}{deleteTarget.title}{tr('» будет удалена.')}</p>
          {deleteTarget.id === dialogId && active && (
            <p className="note">{tr('Текущее задание помощника будет остановлено.')}</p>
          )}
          {error && (
            <p className="error" role="alert">
              {error}
            </p>
          )}
        </Dialog>
      )}
    </aside>
  )
}
