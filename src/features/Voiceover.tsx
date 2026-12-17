import { systemMessage, tr } from '../i18n.ts'
import { useRef, useState } from 'react'
import { ListVideo, RotateCw, ScanFace } from 'lucide-react'
import { notifyWorkspace, submitJobs } from '../api'
import { Button, Field } from '../components/UI'
import { languageName } from '../dialogue'
import { activeTake, isOnCameraLine, previewTake, secondsText, takeVersion, type Scene, type Take, type VoiceLine } from '../model'
import { useStudio } from '../session'
import { useMedia } from '../storage'

function LineEditor({ line, character, busy, record }: {
  line: VoiceLine; character: string; busy: boolean; record: (text: string) => void
}) {
  const [text, setText] = useState(line.text)
  const url = useMedia(line.url)
  return <details className="voice-line">
    <summary>{character} · {languageName(line.language)} · {secondsText(line.start)}–{secondsText(line.end)}{line.warning ? tr(' · Проверить') : ''}</summary>
    <Field label={tr('Текст и произношение')}>
      <textarea value={text} rows={2} onChange={(e) => setText(e.target.value)} />
    </Field>
    {line.warning && <p className="error">{systemMessage(line.warning)}</p>}
    {url && <audio controls preload="none" src={url} aria-label={tr('Реплика · ') + character} />}
    <Button icon={RotateCw} disabled={busy || !text.trim()} onClick={() => record(text)}>{tr('Другой дубль реплики')}</Button>
  </details>
}

function SyncControls({ maxDelayMs, version, busy, adjustable, sync }: {
  maxDelayMs?: number; version: number; busy: boolean; adjustable: boolean; sync: (delayMs: number) => void
}) {
  const [delay, setDelay] = useState('0')
  const milliseconds = Math.round(Number(delay) * 1000)
  const tooLong = maxDelayMs !== undefined && maxDelayMs < 0
  const valid = delay !== '' && milliseconds >= 0 && milliseconds <= (maxDelayMs ?? 0)
  return <>
    {adjustable && <Field label={tr('Сдвиг озвучки, с')}>
      <input type="number" value={delay} min={0} max={Math.max(0, maxDelayMs ?? 0) / 1000} step={0.001} disabled={busy || tooLong}
        onChange={(e) => setDelay(e.target.value)} />
    </Field>}
    {tooLong ? <p className="note">{tr('Озвучка длиннее видеодубля. Сократите реплику.')}</p> :
      <p className="note">{tr('Sync-3 получит версию ')}{version}{tr(' и файл речи. Он обработает губы говорящего и сохранит новый дубль для просмотра. Это отдельное платное задание.')}</p>}
    <Button icon={ScanFace} disabled={busy || tooLong || (adjustable && !valid)} onClick={() => sync(adjustable ? milliseconds : 0)}>{tr('Синхронизировать губы')}</Button>
  </>
}

export function VoiceLanguageField({ language, languages, disabled, choose }: {
  language: string
  languages: string[]
  disabled: boolean
  choose: (language: string) => void
}) {
  return (
    <Field label={tr('Язык озвучки')}>
      <select value={language} disabled={disabled} onChange={(e) => choose(e.target.value)}>
        <option value="original">{tr('На языке оригинала · определить автоматически')}</option>
        <optgroup label={tr('Дубляж на другой язык')}>
          {languages.map((code) => <option key={code} value={code}>{languageName(code)}</option>)}
        </optgroup>
      </select>
    </Field>
  )
}

export function SceneVoiceLines({ scene }: { scene: Scene }) {
  const { p, catalog, generationJobs, refresh, toast } = useStudio()
  const voice = scene.voiceover
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const lock = useRef(false)
  const assigned = voice?.track && voice.track === scene.mix.voice.url && voice.lines.length ? voice : undefined
  const active = !!generationJobs.get(scene.id)?.voiceover
  const mounted = activeTake(scene)
  const lastWord = assigned?.lines.reduce((end, line) => Math.max(end, Math.min(line.end, line.start + line.duration)), 0) || 0
  if (!assigned) return null

  async function act(action: () => Promise<void>) {
    if (lock.current) return
    lock.current = true
    setBusy(true)
    setError('')
    try {
      await action()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      lock.current = false
      setBusy(false)
    }
  }

  return <section className="panel-section voiceover">
    <div className="row-tools">
      <h3>{tr('Реплики в монтаже')}</h3>
      <small>{[...new Set(assigned.lines.map((line) => languageName(line.language)))].join(', ')}</small>
    </div>
    {p.dubOf && mounted && lastWord > mounted.duration + .04 && <p className="error" role="status">
      {tr('Реплика заканчивается на ')}{secondsText(lastWord)}{tr(', видеодубль — на ')}{secondsText(mounted.duration)}{tr('. Для экспорта сократите текст или увеличьте темп речи.')}
    </p>}
    {error && <p role="alert" className="error">{error}</p>}
    {assigned.lines.map((line, index) => <LineEditor key={index + ':' + line.url} line={line}
      character={p.visuals.find((v) => v.id === line.character)?.name || (line.character === 'narrator' ? tr('Рассказчик') : line.character)}
      busy={active || busy || !(catalog.value?.rolesReady?.['voice-director'] ?? catalog.value?.connections.fal)}
      record={(text) => void act(async () => {
        await submitJobs({ kind: 'voiceover', projectId: p.id, sceneId: scene.id,
          targetLanguage: assigned.target, track: assigned.track, line: index, text })
        notifyWorkspace()
        await refresh()
        toast(tr('Новый дубль реплики в очереди'))
      })} />)}
  </section>
}

export function VoiceSync({ scene, take }: { scene: Scene; take: Take }) {
  const { p, w, catalog, open, refresh, toast, generationJobs } = useStudio()
  const [sending, setSending] = useState(false)
  const [error, setError] = useState('')
  const lock = useRef(false)
  const voice = scene.voiceover
  const layer = scene.mix.voice
  if (!layer.url || layer.muted || !layer.gain || previewTake(scene)?.id !== take.id) return null
  if (take.syncedVoice === layer.url) return <p className="note">{take.audioDriven ? tr('Видео создано по этой записи.') : tr('Губы синхронизированы с этой записью.')}</p>
  const lines = voice?.track === layer.url ? voice.lines : []
  const visible = lines.filter(isOnCameraLine)
  if (lines.length && !visible.length) return null
  const speechEnd = visible.reduce((end, line) => Math.max(end, Math.min(line.end, line.start + line.duration)), 0)
  const jobs = generationJobs.get(scene.id)
  const busy = sending || !(catalog.value?.rolesReady?.['lip-sync'] ?? catalog.value?.connections.fal) || !!(jobs?.video || jobs?.voiceover)
  const attempt = w.jobs.find((j) => j.projectId === p.id && j.sceneId === scene.id && j.spec.voiceSync)
  async function sync(delayMs: number) {
    if (busy || lock.current) return
    lock.current = true
    setSending(true)
    setError('')
    try {
      await submitJobs({ kind: 'video', operation: 'voiceover-sync', projectId: p.id, sceneId: scene.id,
        takeId: take.id, track: layer.url, delayMs })
      notifyWorkspace()
      await refresh()
      toast(tr('Синхронизация губ в очереди'))
    } catch (e) {
      setError((e as Error).message)
    } finally {
      lock.current = false
      setSending(false)
    }
  }
  return <section className="panel-section">
    <h3>{tr('Губы и озвучка')}</h3>
    <p className="note">{tr('Синхронизация губ с выбранной записью для этого дубля не подтверждена.')}</p>
    <SyncControls key={take.id + layer.url} maxDelayMs={speechEnd ? Math.floor((take.duration - speechEnd) * 1000 + 1) : undefined}
      version={takeVersion(scene, take)} adjustable={!!visible.length && take.url === scene.source?.url} busy={busy} sync={(delay) => void sync(delay)} />
    {(error || attempt?.error) && <p role="alert" className="error">{systemMessage(error || attempt?.error)}</p>}
    {attempt?.status === 'done' && scene.takes.some((entry) => entry.id === attempt.id) &&
      <Button icon={ListVideo} onClick={() => open({ kind: 'ready', jobId: attempt.id })}>{tr('Открыть синхронизированную версию')}</Button>}
  </section>
}
