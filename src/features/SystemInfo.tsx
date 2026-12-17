import { byLocale, locale, modelLabel, tr } from '../i18n.ts'
import { useEffect, useState } from 'react'
import { RefreshCw, ShieldCheck } from 'lucide-react'
import { api } from '../api'
import { Button, Glyph } from '../components/UI'
import { providerNames } from '../components/ProviderModelFields'
import { useStudio } from '../session'

type Capacity = { total: number; available: number }
type SystemStatus = {
  version: string
  build: string | null
  uptime: number
  checkedAt: number
  integrity: string
  workerEnabled: boolean
  worker: boolean
  ffmpeg: boolean
  files: number
  bytes: number
  local: boolean
  memory: (Capacity & { limited: boolean }) | null
  disk: Capacity
  temperature: number | null
}

const decimal = byLocale(() => new Intl.NumberFormat(locale, { maximumFractionDigits: 1 }))
const timestamp = byLocale(() => new Intl.DateTimeFormat(locale, {
  dateStyle: 'short', timeStyle: 'short', timeZone: 'Europe/Samara',
}))

function bytes(value: number) {
  const unit = value >= 1024 ** 3 ? 3 : value >= 1024 ** 2 ? 2 : value >= 1024 ? 1 : 0
  return decimal().format(value / 1024 ** unit) + ' ' + [tr('Б'), tr('КБ'), tr('МБ'), tr('ГБ')][unit]
}

function uptime(seconds: number) {
  const days = Math.floor(seconds / 86400)
  const hours = Math.floor(seconds / 3600) % 24
  const minutes = Math.floor(seconds / 60) % 60
  return [days && days + tr(' дн.'), hours && hours + tr(' ч.'), minutes + tr(' мин.')].filter(Boolean).join(' ')
}

function CapacityCard({ title, value }: { title: string; value?: Capacity | null }) {
  const percent = value && value.total > 0 ? 100 * (value.total - value.available) / value.total : null
  return (
    <section className="system-card system-metric" aria-label={title}>
      <div className="system-card-label">
        <h2>{title}</h2>
        {percent != null && <small>{decimal().format(percent)} %</small>}
      </div>
      {value && percent != null ? (
        <>
          <div className="system-metric-value">
            <strong>{bytes(value.total - value.available)}</strong>
            <small>{tr('из ')}{bytes(value.total)}</small>
          </div>
          <meter aria-label={title + tr(' · занято')} value={percent} min={0} max={100} />
          <p>{tr('Свободно ')}{bytes(value.available)}</p>
        </>
      ) : <p>{tr('Нет показаний')}</p>}
    </section>
  )
}

function ModelAvailability({ active }: { active?: boolean }) {
  return (
    <span className="model-availability" data-active={active === true}>
      <i aria-hidden="true" />
      {active == null ? tr('Статус недоступен') : active ? tr('Активна') : tr('Неактивна')}
    </span>
  )
}

function StudioModels() {
  const { catalog, manualOnly } = useStudio()
  const models = Object.values(catalog.value?.catalog || {}).flat().filter((model) => model.provider !== 'local')
  const providers = [...new Set([...Object.keys(providerNames), ...models.map((model) => model.provider)])]
  const analysis = catalog.value?.analysis
  const local = [
    [tr('Поиск склеек'), analysis?.configured],
    [tr('Описание планов'), analysis?.vision],
    [tr('Распознавание речи'), analysis?.speech],
  ] as const
  return (
    <section className="system-card" aria-labelledby="system-models-title">
      <h2 id="system-models-title">{tr('ИИ-модели')}</h2>
      {manualOnly ? <p className="system-model-note">{tr('В режиме монтажа генерация через API выключена.')}</p>
        : catalog.error ? <p className="system-model-note" role="status">{tr('Не удалось обновить каталог моделей.')}</p>
        : !catalog.value ? <p className="system-model-note">{tr('Проверяем настройки моделей…')}</p>
        : <p className="system-model-note">{tr('Статус показывает, доступна ли модель по настройкам студии.')}</p>}
      <div className="system-models">
        <div className="system-model-group">
          <h3>{tr('Локальные модели')}</h3>
          {local.map(([name, active]) => (
            <div className="system-model-line" key={name}>
              <span>{name}</span><ModelAvailability active={manualOnly ? false : active} />
            </div>
          ))}
        </div>
        <div className="system-model-group">
          <h3>{tr('Модели API')}</h3>
          {providers.map((id) => {
            const group = models.filter((model) => model.provider === id)
            const name = providerNames[id] || (id === 'local' ? tr('Локальный рендер') : id === 'comfyui' ? 'ComfyUI' : id)
            const available = group.filter((model) => model.configured).length
            return group.length > 0 && !manualOnly ? (
              <details key={id} className="system-model-provider">
                <summary>
                  <span>{name}</span>
                  <span>{available}{tr(' из ')}{group.length}{tr(' активны')}</span>
                </summary>
                {group.map((model) => (
                  <div className="system-model-line" key={model.id}>
                    <span>{modelLabel(model.label)}</span><ModelAvailability active={model.configured} />
                  </div>
                ))}
              </details>
            ) : (
              <div className="system-model-line" key={id}>
                <span>{name}</span><ModelAvailability active={manualOnly || catalog.value ? false : undefined} />
              </div>
            )
          })}
        </div>
      </div>
    </section>
  )
}

export function SystemInfo() {
  const { w, manualOnly, catalog } = useStudio()
  const [sys, setSys] = useState<SystemStatus>()
  const [pending, setPending] = useState(true)
  const [error, setError] = useState('')
  const [refresh, setRefresh] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    api<SystemStatus>('system', undefined, undefined, controller.signal)
      .then((status) => { if (!controller.signal.aborted) setSys(status) })
      .catch((e: Error) => { if (!controller.signal.aborted) setError(e.message) })
      .finally(() => { if (!controller.signal.aborted) setPending(false) })
    return () => controller.abort()
  }, [refresh])
  const database = sys?.integrity === 'ok'
  const healthy = sys && database && sys.ffmpeg && (!sys.workerEnabled || sys.worker)
  const status = error ? tr('Показатели недоступны') : sys ? (healthy ? tr('Работает штатно') : tr('Требует внимания')) : tr('Проверяем систему')
  const state = error ? 'warning' : sys ? (healthy ? 'ok' : 'warning') : 'pending'
  const modules = [
    [tr('Веб-приложение'), !error, error ? tr('Статус недоступен') : tr('Работает')],
    [tr('База данных'), database, database ? tr('SQLite · доступна') : tr('Ошибка проверки')],
    [tr('Очередь заданий'), sys?.worker, sys?.worker ? tr('Обработчик работает') : sys?.workerEnabled ? tr('Остановлен') : tr('Выключен')],
    [tr('Монтаж и экспорт'), sys?.ffmpeg, sys?.ffmpeg ? tr('FFmpeg готов') : tr('FFmpeg недоступен')],
  ] as const
  const active = w.jobs.filter((job) => job.status === 'queued' || job.status === 'running').length
  return (
    <div className="system-dashboard" aria-busy={pending}>
      <div className="row-tools system-toolbar">
        <span>{manualOnly ? tr('Монтаж и экспорт') : tr('Студия с генерацией через API')}</span>
        <Button icon={RefreshCw} disabled={pending} onClick={() => {
          setPending(true)
          setError('')
          setRefresh((value) => value + 1)
          catalog.refresh()
        }}>
          {tr('Обновить показатели')}
        </Button>
      </div>
      <section className="system-card system-overview" aria-label={tr('Версия и состояние студии')}>
        <div>
          <span className="system-brand">{tr('JetDraft')}</span>
          <h2>{sys ? tr('Версия ') + sys.version : tr('Версия студии')}</h2>
          {sys?.uptime != null && <p>{[sys.build ? tr('Сборка ') + sys.build : tr('Локальная сборка'), tr('Работает ') + uptime(sys.uptime)].join(' · ')}</p>}
        </div>
        <div className="system-status" role="status" data-state={state}>
          <i aria-hidden="true" />
          <div>
            <strong>{status}</strong>
            <p>{error || (healthy ? tr('Основные компоненты доступны') : sys ? tr('Состояние компонентов указано ниже') : tr('Запрашиваем показатели сервера'))}</p>
          </div>
        </div>
      </section>
      <div className="system-metrics">
        <CapacityCard title={sys?.memory?.limited ? tr('Память сервиса') : tr('Память')} value={sys?.memory} />
        <CapacityCard title={tr('Диск данных')} value={sys?.disk} />
        <section className="system-card system-metric" aria-label={tr('Температура')}>
          <div className="system-card-label"><h2>{tr('Температура')}</h2></div>
          {sys?.temperature != null
            ? <div className="system-metric-value"><strong>{decimal().format(sys.temperature)} °C</strong></div>
            : <p>{tr('Нет показаний датчика')}</p>}
        </section>
      </div>
      <div className="system-details">
        <section className="system-card">
          <h2>{tr('Основные модули')}</h2>
          <dl className="system-module-list">
            {modules.map(([name, ok, detail]) => (
              <div key={name}>
                <dt><i className={sys && ok ? 'ok' : ''} aria-hidden="true" />{name}</dt>
                <dd>{sys ? detail : '…'}</dd>
              </div>
            ))}
          </dl>
          {sys && <p>{w.projects.length}{tr(' проектов · ')}{active}{tr(' активных заданий · ')}{sys.files}{tr(' медиафайлов (')}{bytes(sys.bytes)})</p>}
        </section>
        <section className="system-card">
          <h2>{tr('Защита')}</h2>
          <ul className="system-protection">
            {[
              ...(sys ? [sys.local ? tr('Доступ с этого компьютера') : tr('Вход по паролю')] : []),
              tr('Медиа доступны по сессии'),
              tr('Проверка источника запросов'),
              tr('Ключи хранятся в зашифрованном виде'),
            ].map((label) => <li key={label}><Glyph icon={ShieldCheck} size={17} />{label}</li>)}
          </ul>
        </section>
      </div>
      <StudioModels />
      {sys?.checkedAt && <footer className="system-checked">
        {tr('Показатели на ')}<time dateTime={new Date(sys.checkedAt).toISOString()}>{timestamp().format(sys.checkedAt)}</time>{tr(' по Самаре')}
      </footer>}
    </div>
  )
}
