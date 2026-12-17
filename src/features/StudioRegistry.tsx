import { byLocale, locale, localized, modelLabel, tr } from '../i18n.ts'
import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import { AudioLines, Bot, Check, ChevronDown, Clapperboard, Copy, Cpu, Image, MessageSquareText, Plus, Power, PowerOff, Search, Settings2, Sparkles, Trash2, type LucideIcon } from 'lucide-react'
import { api, ApiError, assistantEffortNames, type AssistantEffort } from '../api'
import { ProviderIcon } from '../components/ProviderIcon'
import { Button, Dialog, Field, Glyph, IconButton } from '../components/UI'
import { useStudio } from '../session'

export type SettingsTab = 'providers' | 'models' | 'assignments' | 'editor'
type Kind = 'text' | 'image' | 'video' | 'audio' | 'analysis'
type Adapter = {
  label: string
  url: string
  kinds: Kind[]
  optionalKey?: boolean
  fixedUrl?: boolean
  managed?: boolean
}
type Provider = {
  id: string
  label: string
  adapter: string
  baseUrl: string
  imageBaseUrl?: string
  configured: boolean
  enabled: boolean
  hasKey: boolean
  managed?: boolean
  workflow?: Record<string, unknown>
}
type Model = {
  id: string
  label: string
  nativeId: string
  providerId: string
  kind: Kind
  templateId: string
  assignmentRoles: string[]
  enabled: boolean
  configured: boolean
  params: Record<string, unknown>
}
type Template = Pick<Model, 'id' | 'label' | 'kind' | 'nativeId' | 'templateId'> & {
  adapter: string
}
type Role = {
  label: string
  kind: Kind
  vision?: boolean
  tools?: boolean
  host?: boolean
  role?: string
  projectDefault?: boolean
}
type Registry = {
  revision: number
  providers: Provider[]
  models: Model[]
  templates: Template[]
  adapters: Record<string, Adapter>
  roles: Record<string, Role>
  assignments: Record<string, string | undefined>
  effectiveAssignments: Record<string, string | undefined>
  defaults: { assistantEffort?: string; imageQuality?: string }
  editableParameters: Partial<Record<Kind, string[]>>
  hostSettings: Record<string, string | number>
}
type Save = (path: string, method: string, fields: Record<string, unknown>) => Promise<void>
const labels: Record<Kind, string> = localized({
  text: 'Текст и анализ',
  image: 'Изображения',
  video: 'Видео',
  audio: 'Звук',
  analysis: 'Локальная обработка',
})
const modelIcons: Record<Kind, LucideIcon> = {
  text: MessageSquareText,
  image: Image,
  video: Clapperboard,
  audio: AudioLines,
  analysis: Cpu,
}
const base = 'studio/settings'
const modelPlural = byLocale(() => new Intl.PluralRules(locale))

function modelCount(count: number) {
  const form = modelPlural().select(count)
  return count + ' ' + (form === 'one' ? tr('модель') : form === 'few' ? tr('модели') : tr('моделей'))
}

function modelsByProvider(models: Model[]) {
  const groups = new Map<string, Model[]>()
  for (const model of models) {
    const items = groups.get(model.providerId)
    if (items) items.push(model)
    else groups.set(model.providerId, [model])
  }
  return groups
}

function Status({ configured, enabled, providerEnabled = true }: { configured: boolean; enabled: boolean; providerEnabled?: boolean }) {
  return (
    <span className={'registry-status' + (configured && enabled ? ' ready' : '')}>
      {!enabled ? tr('Отключено') : !providerEnabled ? tr('Провайдер отключён') : configured ? tr('Настроено') : tr('Не подключено')}
    </span>
  )
}

function ToggleEnabled({ item, pending, change }: {
  item: Pick<Provider, 'label' | 'enabled'>
  pending: boolean
  change: () => void
}) {
  return (
    <IconButton icon={item.enabled ? Power : PowerOff}
      label={(item.enabled ? tr('Отключить ') : tr('Включить ')) + modelLabel(item.label)}
      className="registry-power" data-enabled={item.enabled}
      aria-busy={pending || undefined} disabled={pending} onClick={change} />
  )
}

function ProviderForm({
  data,
  original,
  busy,
  error,
  save,
  close,
}: {
  data: Registry
  original?: Provider
  busy: boolean
  error: string
  save: Save
  close: () => void
}) {
  const [adapter, setAdapter] = useState(original?.adapter || 'runpod')
  const [label, setLabel] = useState(original?.label || '')
  const [url, setUrl] = useState(original?.baseUrl ?? data.adapters[adapter].url)
  const [imageUrl, setImageUrl] = useState(original?.imageBaseUrl || '')
  const [key, setKey] = useState('')
  const [clear, setClear] = useState(false)
  const [enabled, setEnabled] = useState(original?.enabled ?? true)
  const [workflow, setWorkflow] = useState(
    original?.workflow ? JSON.stringify(original.workflow, null, 2) : '',
  )
  const [invalid, setInvalid] = useState('')
  const spec = data.adapters[adapter]

  async function submit(event: FormEvent) {
    event.preventDefault()
    setInvalid('')
    let parsed: unknown = adapter === 'comfyui' ? null : undefined
    if (adapter === 'comfyui' && workflow.trim()) {
      try {
        parsed = JSON.parse(workflow)
      } catch {
        setInvalid(tr('Проверьте JSON workflow.'))
        return
      }
    }
    await save(
      '/providers' + (original ? '/' + encodeURIComponent(original.id) : ''),
      original ? 'PUT' : 'POST',
      {
        adapter,
        label,
        baseUrl: url,
        imageBaseUrl: adapter === 'openai' ? imageUrl : undefined,
        key: clear ? '' : key.trim() || undefined,
        enabled,
        workflow: parsed,
      },
    )
  }

  return (
    <Dialog
      title={original ? tr('Настройки провайдера') : tr('Добавить провайдера')}
      sub={original && modelLabel(original.label)}
      close={close}
      wide
    >
      <form className="registry-form" onSubmit={(e) => void submit(e)}>
        <fieldset disabled={busy}>
          <Field label={tr('Тип API')}>
            <select
              value={adapter}
              disabled={!!original}
              onChange={(e) => {
                setAdapter(e.target.value)
                setUrl(data.adapters[e.target.value].url)
                setClear(false)
              }}
            >
              {Object.entries(data.adapters)
                .filter(([, value]) => !value.managed)
                .map(([id, value]) => (
                  <option key={id} value={id}>
                    {modelLabel(value.label)}
                  </option>
                ))}
            </select>
          </Field>
          <Field label={tr('Название подключения')}>
            <input
              required
              maxLength={100}
              value={label}
              onChange={(e) => setLabel(e.target.value)}
            />
          </Field>
          <Field label={adapter === 'runpod' ? 'URL endpoint Runpod' : tr('Базовый URL')}>
            <input
              required={!spec.fixedUrl}
              readOnly={spec.fixedUrl}
              value={url}
              maxLength={500}
              placeholder={adapter === 'runpod' ? 'https://api.runpod.ai/v2/ENDPOINT_ID'
                : adapter === 'openai-chat' ? 'http://127.0.0.1:11434/v1' : spec.url}
              onChange={(e) => setUrl(e.target.value)}
            />
          </Field>
          {adapter === 'openai' && (
            <Field label={tr('Отдельный URL для изображений')}>
              <input
                value={imageUrl}
                maxLength={500}
                placeholder={tr('Использовать базовый URL')}
                onChange={(e) => setImageUrl(e.target.value)}
              />
            </Field>
          )}
          <Field label={spec.optionalKey ? tr('Ключ API (если нужен)') : tr('Ключ API')}>
            <input
              type="password"
              value={key}
              autoComplete="new-password"
              disabled={clear}
              maxLength={4096}
              placeholder={original?.hasKey ? tr('Ключ уже сохранён') : tr('Введите ключ')}
              onChange={(e) => setKey(e.target.value)}
            />
          </Field>
          {original?.hasKey && (
            <label className="checkline">
              <input type="checkbox" checked={clear} onChange={(e) => setClear(e.target.checked)} />{' '}
              {tr('Удалить сохранённый ключ')}
            </label>
          )}
          {adapter === 'comfyui' && (
            <Field label={tr('Workflow в формате API')}>
              <textarea
                rows={7}
                value={workflow}
                placeholder={tr('Вставьте JSON workflow со входами студии')}
                onChange={(e) => setWorkflow(e.target.value)}
              />
            </Field>
          )}
          <label className="checkline">
            <input
              type="checkbox"
              checked={enabled}
              onChange={(e) => setEnabled(e.target.checked)}
            />{' '}
            {tr('Подключение включено')}
          </label>
        </fieldset>
        {(invalid || error) && (
          <p className="error" role="alert">
            {invalid || error}
          </p>
        )}
        <div className="actions">
          <Button onClick={close} disabled={busy}>
            {tr('Отмена')}
          </Button>
          <Button primary icon={Check} type="submit" disabled={busy}>
            {tr('Сохранить провайдера')}
          </Button>
        </div>
      </form>
    </Dialog>
  )
}

function ModelForm({
  data,
  original,
  copy,
  busy,
  error,
  save,
  close,
}: {
  data: Registry
  original?: Model
  copy?: Model
  busy: boolean
  error: string
  save: Save
  close: () => void
}) {
  const source = original || copy
  const enabledProviders = data.providers.filter((item) => item.enabled && !item.managed)
  const defaultProvider = enabledProviders.find((item) => item.adapter === 'runpod' && item.configured) ||
    enabledProviders.find((item) => item.adapter === 'runpod') || enabledProviders[0]
  const [providerId, setProvider] = useState(
    original?.providerId ||
      data.providers.find((p) => p.id === copy?.providerId && p.enabled)?.id ||
      (!copy && defaultProvider?.id) ||
      '',
  )
  const [kind, setKind] = useState<Kind>(source?.kind || (defaultProvider && data.adapters[defaultProvider.adapter].kinds[0]) || 'text')
  const [template, setTemplate] = useState(source?.templateId || '')
  const [label, setLabel] = useState(source?.label || '')
  const [nativeId, setNativeId] = useState(source?.nativeId || '')
  const [enabled, setEnabled] = useState(source?.enabled ?? true)
  const [parameters, setParameters] = useState(() =>
    JSON.stringify(
      Object.fromEntries(
        Object.entries(source?.params || {}).filter(([key]) =>
          data.editableParameters[kind]?.includes(key),
        ),
      ),
      null,
      2,
    ),
  )
  const [invalid, setInvalid] = useState('')
  const provider = data.providers.find((item) => item.id === providerId)
  const sourceProvider = data.providers.find((item) => item.id === copy?.providerId)
  const templates = data.templates.filter(
    (item) => item.kind === kind && item.adapter === provider?.adapter,
  )
  const availableKinds = provider
    ? data.adapters[provider.adapter].kinds.filter((name) => name !== 'analysis')
    : []
  const requiresTemplate =
    !original &&
    !copy &&
    !!templates.length &&
    ((kind !== 'text' && kind !== 'image') || provider?.adapter === 'fal')

  async function submit(event: FormEvent) {
    event.preventDefault()
    setInvalid('')
    let params: unknown
    try {
      params = JSON.parse(parameters.trim() || '{}')
      if (!params || typeof params !== 'object' || Array.isArray(params)) throw Error()
    } catch {
      setInvalid(tr('Параметры модели должны быть JSON-объектом.'))
      return
    }
    await save(
      '/models' + (original ? '/' + encodeURIComponent(original.id) : ''),
      original ? 'PUT' : 'POST',
      {
        label,
        providerId,
        kind,
        templateId: template || undefined,
        sourceId: copy?.id,
        nativeId,
        enabled,
        params,
      },
    )
  }

  return (
    <Dialog
      title={original ? tr('Настройки модели') : copy ? tr('Копировать модель') : tr('Добавить модель')}
      sub={source && modelLabel(source.label)}
      close={close}
      wide
    >
      <form className="registry-form" onSubmit={(e) => void submit(e)}>
        <fieldset disabled={busy}>
          <div className="fields-2">
            <Field label={tr('Провайдер')}>
              <select
                value={providerId}
                required
                disabled={!!original}
                onChange={(e) => {
                  const target = data.providers.find((p) => p.id === e.target.value)
                  const kinds = target ? data.adapters[target.adapter].kinds : []
                  setProvider(e.target.value)
                  if (!copy) {
                    setKind(kinds.includes(kind) ? kind : kinds[0] || 'text')
                    setTemplate('')
                    setParameters('{}')
                  }
                }}
              >
                <option value="">{tr('Выберите подключение')}</option>
                {data.providers
                  .filter(
                    (item) =>
                      !item.managed && (item.enabled || item.id === original?.providerId) &&
                      (!copy ||
                        item.adapter === sourceProvider?.adapter ||
                        (data.adapters[item.adapter].kinds.includes(copy.kind) &&
                          (!sourceProvider ||
                            (copy.templateId === 'assistant' && item.adapter !== 'fal')))),
                  )
                  .map((item) => (
                    <option key={item.id} value={item.id}>
                      {modelLabel(item.label)}
                    </option>
                  ))}
              </select>
            </Field>
            <Field label={tr('Тип модели')}>
              <select
                value={kind}
                disabled={!!source}
                onChange={(e) => {
                  setKind(e.target.value as Kind)
                  setTemplate('')
                  setParameters('{}')
                }}
              >
                {availableKinds.map((item) => (
                  <option key={item} value={item}>
                    {labels[item]}
                  </option>
                ))}
              </select>
            </Field>
          </div>
          {requiresTemplate && (
            <Field label={tr('Шаблон запроса')}>
              <select
                required
                value={template}
                onChange={(e) => {
                  const chosen = templates.find((item) => item.id === e.target.value)
                  setTemplate(e.target.value)
                  if (chosen) {
                    if (!label) setLabel(chosen.label)
                    setNativeId(chosen.nativeId)
                  }
                }}
              >
                <option value="">{tr('Выберите совместимую модель')}</option>
                {templates.map((item) => (
                  <option key={item.id} value={item.id}>
                    {modelLabel(item.label)}
                  </option>
                ))}
              </select>
            </Field>
          )}
          <Field label={tr('Название модели')}>
            <input
              required
              value={label}
              maxLength={160}
              onChange={(e) => setLabel(e.target.value)}
            />
          </Field>
          <Field label={tr('ID модели у провайдера')}>
            <input
              required
              value={nativeId}
              maxLength={180}
              onChange={(e) => setNativeId(e.target.value)}
            />
          </Field>
          <label className="checkline">
            <input
              type="checkbox"
              checked={enabled}
              onChange={(e) => setEnabled(e.target.checked)}
            />{' '}
            {tr('Модель включена')}
          </label>
          {kind === 'text' && (
            <div className="registry-capabilities">
              {(['tools', 'vision'] as const).map((key) => {
                let checked = true
                try {
                  checked = JSON.parse(parameters)[key] ?? (source ? !!source.params[key] : true)
                } catch {
                  /* JSON editor reports a syntax error on save. */
                }
                return (
                  <label className="checkline" key={key}>
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={(e) => {
                        try {
                          setParameters(
                            JSON.stringify(
                              { ...JSON.parse(parameters.trim() || '{}'), [key]: e.target.checked },
                              null,
                              2,
                            ),
                          )
                        } catch {
                          setInvalid(tr('Исправьте JSON параметров перед изменением возможностей.'))
                        }
                      }}
                    />
                    {key === 'tools' ? tr('Вызов инструментов') : tr('Анализ изображений')}
                  </label>
                )
              })}
            </div>
          )}
          <details className="registry-details">
            <summary>{tr('Параметры модели')}</summary>
            <Field label={tr('Параметры JSON')}>
              <textarea
                rows={9}
                spellCheck={false}
                value={parameters}
                onChange={(e) => setParameters(e.target.value)}
              />
            </Field>
            <p className="note">{tr('Доступные поля · ')}{data.editableParameters[kind]?.join(', ')}</p>
          </details>
          {source && (
            <details className="registry-details">
              <summary>{tr('Сохранённый контракт модели')}</summary>
              <pre>{JSON.stringify(source.params, null, 2)}</pre>
            </details>
          )}
        </fieldset>
        {(invalid || error) && (
          <p className="error" role="alert">
            {invalid || error}
          </p>
        )}
        <div className="actions">
          <Button onClick={close} disabled={busy}>
            {tr('Отмена')}
          </Button>
          <Button primary icon={Check} type="submit" disabled={busy || !providerId}>
            {tr('Сохранить модель')}
          </Button>
        </div>
      </form>
    </Dialog>
  )
}

function AssignmentsForm({
  data,
  busy,
  error,
  save,
}: {
  data: Registry
  busy: boolean
  error: string
  save: Save
}) {
  const [selected, setSelected] = useState(data.assignments)
  const [effort, setEffort] = useState(data.defaults.assistantEffort || '')
  const [quality, setQuality] = useState(data.defaults.imageQuality || '')
  const providers = new Map(data.providers.map((provider) => [provider.id, provider]))
  const enabledModels = data.models.filter((item) => item.enabled && providers.get(item.providerId)?.enabled)
  const assistant = enabledModels.find((item) => item.id === selected.assistant)
  const efforts = (assistant?.params.efforts || ['auto', 'low', 'medium', 'high']) as string[]
  function modelName(model: Model) {
    const provider = providers.get(model.providerId)
    const connection = provider?.label || tr('Подключение удалено')
    const label = connection.endsWith(` · ${model.label}`) ? modelLabel(connection) : `${modelLabel(model.label)} · ${modelLabel(connection)}`
    return `${label}${model.configured ? '' : tr(' · не подключено')}`
  }
  const selectable = Object.entries(data.roles).filter(([, role]) => !role.host)
  return (
    <form
      className="registry-layout"
      onSubmit={(e) => {
        e.preventDefault()
        const assignments = Object.fromEntries(
          selectable
            .filter(([id]) => selected[id] !== data.assignments[id])
            .map(([id]) => [id, selected[id] || null]),
        )
        void save('/assignments', 'PUT', {
          assignments,
          assistantEffort: assistant && effort && efforts.includes(effort) ? effort : undefined,
          imageQuality: quality || undefined,
        })
      }}
    >
      <fieldset disabled={busy}>
        {(['text', 'media'] as const).map((group) => (
          <section key={group} className="studio-card">
            <h2 className="studio-icon-title">
              <Glyph icon={group === 'text' ? Bot : Sparkles} size={16} />
              {group === 'text' ? tr('Помощник и агенты') : tr('Генерация материалов')}
            </h2>
            <div className="registry-role-grid">
              {selectable
                .filter(([, role]) => (role.kind === 'text') === (group === 'text'))
                .map(([id, role]) => {
                  const choices = enabledModels.filter((item) => item.assignmentRoles.includes(id))
                  const current = selected[id] || ''
                  const saved = current === (data.assignments[id] || '')
                  const effective = saved ? choices.find((item) => item.id === data.effectiveAssignments?.[id]) : undefined
                  const fallback = effective && effective.id !== current ? modelName(effective) : ''
                  const preferred = choices.find((item) => item.id === current)
                  const unavailable = current && (!preferred || (saved && !preferred.configured && fallback))
                  return (
                    <Field key={id} label={tr(role.label)}>
                      <select
                        value={unavailable ? 'unavailable' : current}
                        onChange={(e) => {
                          setSelected({ ...selected, [id]: e.target.value || undefined })
                          if (id === 'assistant') setEffort('')
                        }}
                      >
                        <option value="">{!current && fallback ? tr('По умолчанию · {0}', fallback) : tr('По умолчанию')}</option>
                        {unavailable && (
                          <option value="unavailable" disabled>
                            {fallback ? tr('Автоматически · {0}', fallback) : tr('Сохранённая модель недоступна')}
                          </option>
                        )}
                        {choices.map((item) => (
                          <option key={item.id} value={item.id}>
                            {modelName(item)}
                          </option>
                        ))}
                      </select>
                    </Field>
                  )
                })}
              {group === 'text' ? (
                <Field label={tr('Усилие основного помощника')}>
                  <select value={effort} onChange={(e) => setEffort(e.target.value)}>
                    <option value="">{tr('По настройке модели')}</option>
                    {efforts.map((item) => (
                      <option key={item} value={item}>
                        {assistantEffortNames[item as AssistantEffort] || item}
                      </option>
                    ))}
                  </select>
                </Field>
              ) : (
                <Field label={tr('Качество изображений по умолчанию')}>
                  <select value={quality} onChange={(e) => setQuality(e.target.value)}>
                    <option value="">{tr('Среднее')}</option>
                    <option value="auto">{tr('Авто')}</option>
                    <option value="low">{tr('Низкое')}</option>
                    <option value="medium">{tr('Среднее')}</option>
                    <option value="high">{tr('Высокое')}</option>
                  </select>
                </Field>
              )}
            </div>
          </section>
        ))}
      </fieldset>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <div className="actions">
        <Button primary icon={Check} type="submit" disabled={busy}>
          {tr('Сохранить назначения')}
        </Button>
      </div>
    </form>
  )
}

export function StudioRegistry({ tab, openModels }: { tab: Exclude<SettingsTab, 'editor'>; openModels: () => void }) {
  const { catalog, toast } = useStudio()
  const [data, setData] = useState<Registry>()
  const [busy, setBusy] = useState(false)
  const [toggling, setToggling] = useState<string[]>([])
  const [error, setError] = useState('')
  const [reload, setReload] = useState(0)
  const [filter, setFilter] = useState<Kind | ''>('')
  const [providerFilter, setProviderFilter] = useState('')
  const [query, setQuery] = useState('')
  const [providerForm, setProviderForm] = useState<{ original?: Provider }>()
  const [modelForm, setModelForm] = useState<{ original?: Model; copy?: Model }>()
  const [removal, setRemoval] = useState<{ path: string; label: string; provider?: boolean }>()
  const [localInfo, setLocalInfo] = useState(false)
  const latest = useRef<Registry | undefined>(undefined)
  const pending = useRef(new Set<string>())
  const writes = useRef(Promise.resolve())
  const accept = useCallback((value: Registry) => {
    if (latest.current && value.revision < latest.current.revision) return
    latest.current = value
    setData(value)
  }, [])
  useEffect(() => {
    const abort = new AbortController()
    api<Registry>(base, undefined, undefined, abort.signal)
      .then((value) => {
        if (!abort.signal.aborted) {
          accept(value)
          setError('')
        }
      })
      .catch((failure) => {
        if (!abort.signal.aborted) setError(failure.message)
      })
    return () => abort.abort()
  }, [accept, reload])

  function close() {
    if (busy) return
    setProviderForm(undefined)
    setModelForm(undefined)
    setRemoval(undefined)
    setError('')
  }

  function showProviderModels(id: string) {
    setProviderFilter(id)
    setFilter('')
    setQuery('')
    openModels()
  }

  async function persist(path: string, method: string, fields: Record<string, unknown>) {
    const before = latest.current
    const toggle = method === 'PATCH'
    if (!before || pending.current.has(path) || (!toggle && busy)) return
    pending.current.add(path)
    if (toggle) setToggling((items) => [...items, path])
    else setBusy(true)
    setError('')
    const save = writes.current.then(async () => {
      const revision = latest.current?.revision ?? before.revision
      try {
        const result =
          method === 'DELETE'
            ? await api<Registry>(base + path + '?revision=' + revision, undefined, method)
            : await api<Registry>(base + path, { revision, ...fields }, method)
        accept(result)
        if (!toggle) close()
        catalog.refresh()
        toast(tr('Настройки студии сохранены'))
      } catch (failure) {
        const message = (failure as Error).message
        const conflict = failure instanceof ApiError && failure.status === 409
        if (toggle || conflict) toast(message, true)
        else setError(message)
        if (conflict) await api<Registry>(base).then(accept).catch(() => {})
      } finally {
        pending.current.delete(path)
        if (toggle) setToggling((items) => items.filter((item) => item !== path))
        else setBusy(false)
      }
    })
    writes.current = save
    await save
  }

  if (!data)
    return (
      <div>
        {error ? (
          <p className="error" role="alert">
            {error}
          </p>
        ) : (
          <p role="status">{tr('Загружаем настройки студии…')}</p>
        )}
        {error && (
          <Button onClick={() => setReload((value) => value + 1)}>{tr('Повторить загрузку')}</Button>
        )}
      </div>
    )
  const providers = new Map(data.providers.map((provider) => [provider.id, provider]))
  const byProvider = modelsByProvider(data.models)
  const selectedProvider = providers.has(providerFilter) ? providerFilter : ''
  const search = query.trim().toLocaleLowerCase(locale)
  const models = (selectedProvider ? byProvider.get(selectedProvider) || [] : data.models).filter(
    (item) =>
      (!filter || item.kind === filter) &&
      [modelLabel(item.label), item.label, item.nativeId, providers.get(item.providerId)?.label || ''].some((value) =>
        value.toLocaleLowerCase(locale).includes(search),
      ),
  )
  const groups = (Object.keys(labels) as Kind[]).map((kind) => ({ kind, items: models.filter((item) => item.kind === kind) }))
  const expandProviders = Boolean(selectedProvider || search)

  function modelRow(item: Model, provider?: Provider) {
    const path = '/models/' + encodeURIComponent(item.id)
    return (
      <article className="registry-model" key={item.id}>
        <div>
          <strong>{modelLabel(item.label)}</strong>
          <span className="registry-id">{item.nativeId}</span>
        </div>
        <Status configured={item.configured} enabled={item.enabled} providerEnabled={provider?.enabled} />
        <div className="registry-buttons">
          {item.kind !== 'analysis' && (
            <>
              <IconButton
                icon={Settings2}
                label={tr('Настроить ') + modelLabel(item.label)}
                disabled={!provider}
                onClick={() => setModelForm({ original: item })}
              />
              <IconButton
                icon={Copy}
                label={tr('Копировать ') + modelLabel(item.label)}
                disabled={item.providerId === 'local'}
                onClick={() => setModelForm({ copy: item })}
              />
            </>
          )}
          <ToggleEnabled item={item} pending={toggling.includes(path)}
            change={() => void persist(path, 'PATCH', { enabled: !item.enabled })} />
          {item.kind !== 'analysis' && (
            <IconButton icon={Trash2} label={tr('Удалить ') + modelLabel(item.label)}
              onClick={() => setRemoval({ label: item.label, path })} />
          )}
        </div>
      </article>
    )
  }

  return (
    <div className="registry-layout">
      {tab === 'providers' && (
        <>
          <div className="registry-toolbar">
            <h2>{tr('Провайдеры')}</h2>
            <Button primary icon={Plus} onClick={() => setProviderForm({})}>
              {tr('Добавить провайдера')}
            </Button>
          </div>
          <div className="registry-cards">
            {data.providers.map((item) => (
              <article key={item.id} className="studio-card registry-card">
                <div className="registry-provider-head">
                  <strong className="provider-name"><ProviderIcon adapter={item.adapter} />{modelLabel(item.label)}</strong>
                  <Status configured={item.configured} enabled={item.enabled} />
                </div>
                <p className="note">{modelLabel(data.adapters[item.adapter].label)}</p>
                {item.baseUrl && <span className="registry-id">{item.baseUrl}</span>}
                <button type="button" className="text-button registry-model-link"
                  title={tr('Показать модели «{0}»', modelLabel(item.label))} onClick={() => showProviderModels(item.id)}>
                  {modelCount(byProvider.get(item.id)?.length ?? 0)}
                </button>
                <div className="registry-toolbar registry-provider-actions">
                  {item.managed ? (
                    <Button icon={Settings2} onClick={() => setLocalInfo(true)}>
                      {tr('Параметры runtime')}
                    </Button>
                  ) : (
                    <Button icon={Settings2} onClick={() => setProviderForm({ original: item })}>
                      {tr('Настроить')}
                    </Button>
                  )}
                  <div className="registry-buttons">
                    <ToggleEnabled item={item} pending={toggling.includes('/providers/' + encodeURIComponent(item.id))} change={() => void persist(
                      '/providers/' + encodeURIComponent(item.id), 'PATCH', { enabled: !item.enabled },
                    )} />
                    {!item.managed && (
                      <IconButton
                        icon={Trash2}
                        label={tr('Удалить ') + modelLabel(item.label)}
                        onClick={() =>
                          setRemoval({
                            label: item.label,
                            path: '/providers/' + encodeURIComponent(item.id),
                            provider: true,
                          })
                        }
                      />
                    )}
                  </div>
                </div>
              </article>
            ))}
          </div>
        </>
      )}
      {tab === 'models' && (
        <>
          <div className="registry-toolbar">
            <h2>{tr('Модели')}</h2>
            <Button primary icon={Plus} onClick={() => setModelForm({})}>
              {tr('Добавить модель')}
            </Button>
          </div>
          <div className="registry-filters">
            <label className="search">
              <Glyph icon={Search} />
              <input
                aria-label={tr('Поиск моделей')}
                placeholder={tr('Модель, ID или провайдер')}
                value={query}
                onChange={(e) => setQuery(e.target.value)}
              />
            </label>
            <select aria-label={tr('Провайдер моделей')} value={selectedProvider}
              onChange={(e) => setProviderFilter(e.target.value)}>
              <option value="">{tr('Все провайдеры')}</option>
              {data.providers.map((provider) => (
                <option key={provider.id} value={provider.id}>{modelLabel(provider.label)}</option>
              ))}
            </select>
            <select
              aria-label={tr('Тип модели')}
              value={filter}
              onChange={(e) => setFilter(e.target.value as Kind | '')}
            >
              <option value="">{tr('Все типы')}</option>
              {Object.entries(labels).map(([id, label]) => (
                <option key={id} value={id}>
                  {label}
                </option>
              ))}
            </select>
          </div>
          {groups.filter((group) => group.items.length).map(({ kind, items }) => (
            <details className="registry-models" key={kind} open={expandProviders || Boolean(filter)}>
              <summary className="studio-icon-title registry-group-title">
                <Glyph icon={modelIcons[kind]} size={16} />
                <span>{labels[kind]}</span>
                <span className="registry-group-count">{items.length}</span>
                <Glyph icon={ChevronDown} size={16} />
              </summary>
              {Array.from(modelsByProvider(items), ([id, providerModels]) => {
                const provider = providers.get(id)
                return (
                  <details className="registry-provider-group" key={id} open={expandProviders}>
                    <summary className="studio-icon-title registry-group-title">
                      <ProviderIcon adapter={provider?.adapter || ''} />
                      <span>{provider ? modelLabel(provider.label) : tr('Подключение удалено')}</span>
                      <span className="registry-group-count">{providerModels.length}</span>
                      <Glyph icon={ChevronDown} size={16} />
                    </summary>
                    {providerModels.map((item) => modelRow(item, provider))}
                  </details>
                )
              })}
            </details>
          ))}
          {!models.length && <p className="note">{tr('Модели по этим условиям не найдены.')}</p>}
        </>
      )}
      {tab === 'assignments' && (
        <AssignmentsForm key={data.revision} data={data} busy={busy} error={error} save={persist} />
      )}
      {error && !providerForm && !modelForm && !removal && tab !== 'assignments' && (
        <div>
          <p className="error" role="alert">{error}</p>
          <Button onClick={() => setReload((value) => value + 1)}>{tr('Загрузить актуальные настройки')}</Button>
        </div>
      )}
      {providerForm && (
        <ProviderForm
          data={data}
          original={providerForm.original}
          busy={busy}
          error={error}
          save={persist}
          close={close}
        />
      )}
      {modelForm && (
        <ModelForm
          data={data}
          original={modelForm.original}
          copy={modelForm.copy}
          busy={busy}
          error={error}
          save={persist}
          close={close}
        />
      )}
      {localInfo && (
        <Dialog title={tr('Локальный runtime')} close={() => setLocalInfo(false)} wide>
          <p className="note">
            {tr('Пути к установленным программам и весам задаются на сервере через runtime.json.')}
          </p>
          <div className="registry-details">
            <pre>{JSON.stringify(data.hostSettings, null, 2)}</pre>
          </div>
        </Dialog>
      )}
      {removal && (
        <Dialog
          title={removal.provider ? tr('Удалить подключение?') : tr('Удалить модель?')}
          sub={modelLabel(removal.label)}
          close={close}
        >
          <p>
            {removal.provider
              ? tr('Ключ подключения будет удалён. Модели этого провайдера станут недоступны для новых заданий.')
              : tr('Модель исчезнет из выбора для новых заданий. В проектах с этой моделью можно выбрать другую.')}
          </p>
          {error && (
            <p className="error" role="alert">
              {error}
            </p>
          )}
          <div className="actions">
            <Button onClick={close} disabled={busy}>
              {tr('Отмена')}
            </Button>
            <Button
              className="destructive"
              icon={Trash2}
              disabled={busy}
              onClick={() => void persist(removal.path, 'DELETE', {})}
            >
              {tr('Удалить')}
            </Button>
          </div>
        </Dialog>
      )}
    </div>
  )
}
