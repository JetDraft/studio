import { tr } from '../i18n.ts'
import { useRef, useState } from 'react'
import {
  Clapperboard,
  Cpu,
  Download,
  FileText,
  PanelsTopLeft,
} from 'lucide-react'
import { filmStatus } from '../director'
import { activeTake } from '../model'
import { currentPage } from '../navigation'
import { submitExport } from '../projectExports'
import { useStudio } from '../session'
import { Button, Field, Glyph } from '../components/UI'
import { ProviderBalances } from './Connections'
import { StudioRegistry, type SettingsTab } from './StudioRegistry'
import { LanguagePicker } from '../components/LanguagePicker'
import { AgentAccess } from './AgentAccess'

export function ExportPanel() {
  const { p, toast, open } = useStudio()
  const unfinished = p.scenes.filter((scene) => !activeTake(scene))
  const [kind, setKind] = useState(filmStatus(p).ready ? 'final' : 'draft'),
    [busy, setBusy] = useState(false),
    [error, setError] = useState('')
  const submitting = useRef(false)
  const ready = p.scenes.length - unfinished.length
  async function save() {
    if (submitting.current) return
    submitting.current = true
    setBusy(true)
    setError('')
    try {
      const { ids } = await submitExport({
        projectId: p.id,
        exportFormat: kind === 'project' ? 'package' : 'mp4',
        draft: kind === 'draft',
      })
      const page = currentPage()
      if (page.projectId === p.id && page.detail?.kind === 'export') open({ kind: 'queue', queueTab: 'exports', jobId: ids[0] })
      toast(kind === 'project' ? tr('Пакет проекта добавлен в очередь') : tr('Сборка MP4 добавлена в очередь'))
    } catch (e) {
      setError((e as Error).message)
    } finally {
      submitting.current = false
      setBusy(false)
    }
  }
  return (
    <>
      <div className="info-line">
        <Glyph icon={Clapperboard} />
        {p.name}{tr(' · Сцен с дублем в монтаже ')}{ready}{tr(' из ')}{p.scenes.length}
      </div>
      <Field label={tr('Что скачать')}>
        <select
          disabled={busy}
          value={kind}
          onChange={(e) => {
            setKind(e.target.value)
            setError('')
          }}
        >
          <option value="draft">{tr('Быстрый фильм')}</option>
          <option value="final">{tr('Фильм из выбранных версий')}</option>
          <option value="project">{tr('Проект с материалами')}</option>
        </select>
      </Field>
      <p className="output-info">
        {kind === 'project'
          ? tr('Пакет .kontrplan.json содержит сценарий, монтаж, загруженные файлы и образы. Его можно открыть через меню проектов в другой установке этой версии.')
          : kind === 'draft'
            ? tr('В MP4 войдут дубли из монтажа. Для остальных сцен студия возьмёт дубль из предпросмотра, исходное видео, опорный кадр или чёрный экран.')
            : tr('В MP4 войдут выбранные версии всех сцен и их звуковые дорожки.')}
      </p>
      {kind !== 'project' && <div className="dir-actions">
        <Button onClick={() => open({kind: 'director', stage:'check'})}>{tr('Проверить фильм')}</Button>
        <Button onClick={() => open({kind: 'director', stage:'finish'})}>{tr('Звук, цвет и субтитры')}</Button>
      </div>}
      <p className="note">{tr('Готовый файл начнёт скачиваться автоматически.')}</p>
      {kind === 'final' && unfinished.length > 0 && (
        <p className="note">
          {tr('Ожидают сборки · ')}{unfinished.map((scene) => scene.name).join(', ')}
        </p>
      )}
      {kind !== 'project' && !p.scenes.length && (
        <p className="note">{tr('Добавьте сцену, чтобы собрать фильм.')}</p>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <div className="actions">
        <Button
          primary
          icon={Download}
          onClick={() => void save()}
          disabled={
            busy ||
            (kind !== 'project' && !p.scenes.length) ||
            (kind === 'final' && unfinished.length > 0)
          }
        >
          {tr('Экспорт')}
        </Button>
      </div>
    </>
  )
}
export function Settings() {
  const { open } = useStudio()
  const [tab, setTab] = useState<SettingsTab>('providers')
  const modelsTab = useRef<HTMLButtonElement>(null)
  const tabs: [SettingsTab, string][] = [
    ['providers', tr('Провайдеры')], ['models', tr('Модели')], ['assignments', tr('Назначения')], ['editor', tr('Редактор')],
  ]
  return <div className="registry-layout">
    <LanguagePicker />
    <div className="registry-toolbar">
      <div className="tabs settings-tabs" role="group" aria-label={tr('Разделы настроек')}>
        {tabs.map(([id, label]) => <Button key={id} ref={id === 'models' ? modelsTab : undefined}
          className={tab === id ? 'chosen' : ''} aria-pressed={tab === id}
          onClick={() => setTab(id)}>{label}</Button>)}
      </div>
      <Button icon={FileText} onClick={() => open({ kind: 'prompts' })}>{tr('Редактор промптов')}</Button>
    </div>
    {tab === 'editor' ? <EditorSettings /> : <StudioRegistry tab={tab} openModels={() => {
      setTab('models')
      modelsTab.current?.focus()
    }} />}
  </div>
}

function EditorSettings() {
  const { w, commit, manualOnly, catalog } = useStudio()
  const analysis = catalog.value?.analysis
  const localModels = [
    [tr('Поиск склеек'), analysis?.configured],
    [tr('Описание планов'), analysis?.vision],
    [tr('Распознавание речи'), analysis?.speech],
  ] as const
  async function pref(fields: Partial<typeof w.prefs>) {
    await commit((w) => ({ ...w, prefs: { ...w.prefs, ...fields } }))
  }
  return (
    <div className="settings-cards">
      <AgentAccess />
      <section className="studio-card">
        <h2 className="studio-icon-title"><Glyph icon={PanelsTopLeft} size={16} />{tr('Монтажная область')}</h2>
        {(
          [
            ['compact', tr('Компактные дорожки')],
            ['showHints', tr('Подсказки клавиатуры')],
          ] as const
        ).map(([id, label]) => (
          <label className="settings-row" key={id}>
            {label}
            <input
              type="checkbox"
              checked={w.prefs[id]}
              onChange={(e) => void pref({ [id]: e.target.checked })}
            />
          </label>
        ))}
      </section>
      <section className="studio-card">
        <h2 className="studio-icon-title"><Glyph icon={Cpu} size={16} />{tr('Локальная обработка видео')}</h2>
        <p className="note">{tr('Монтаж и экспорт MP4 выполняет FFmpeg. Генерация по API выполняется у подключённого провайдера.')}</p>
        {localModels.map(([label, available]) => (
          <div className="settings-row" key={label}>
            <span>{label}</span>
            <span>{manualOnly ? tr('Выключено') : analysis ? (available ? tr('Настроено') : tr('Не подключено')) : tr('Статус недоступен')}</span>
          </div>
        ))}
      </section>
    </div>
  )
}
export const Balances = ProviderBalances
