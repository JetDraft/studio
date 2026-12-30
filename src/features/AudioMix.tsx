import { tr } from '../i18n.ts'
import { timelineAudioMuteLabel } from '../audioMuteLabel.ts'
import { useRef, useState } from 'react'
import { Music2, Sparkles, Trash2, Upload, Volume2, VolumeX } from 'lucide-react'
import { api, submitJobs, uploadMedia } from '../api'
import { ProviderModelFields } from '../components/ProviderModelFields'
import { useAudioModelOptions } from '../components/AudioModelOptions'
import { GenerationStatus } from '../components/GenerationStatus'
import { Button, Field, FilePick, Glyph, IconButton } from '../components/UI'
import { audioLaneNames, patchSceneAudio, sceneAudioFader, secondsText, spans, type AudioFader, type AudioLane, type Scene } from '../model'
import { useStudio } from '../session'

function FaderFields({ fader, title, save }: {
  fader: AudioFader; title: string; save: (patch: Partial<AudioFader>) => Promise<void>
}) {
  const { toast } = useStudio()
  const [draft, setDraft] = useState<number | null>(null)
  const pending = useRef<number | null>(null)
  const dragging = useRef(false)
  const writes = useRef(Promise.resolve())
  const write = useRef(0)
  const volume = draft ?? Math.round(fader.gain * 100)

  function saveInOrder(patch: Partial<AudioFader>) {
    const result = writes.current.then(() => save(patch))
    writes.current = result.catch(() => {})
    return result
  }

  function commitVolume() {
    dragging.current = false
    if (pending.current === null) return
    const gain = pending.current / 100
    pending.current = null
    const ticket = ++write.current
    void saveInOrder({ gain }).catch((error: Error) => toast(error.message)).finally(() => {
      if (write.current === ticket && pending.current === null) setDraft(null)
    })
  }

  return <div className="lane-faders">
    <label className="lane-volume">
      <span>{tr('Громкость ')}<b>{volume}%</b></span>
      <input type="range" min={0} max={100} value={volume} aria-label={tr('Громкость · ') + title}
        onPointerDown={(e) => { dragging.current = true; e.currentTarget.setPointerCapture(e.pointerId) }}
        onChange={(e) => {
          pending.current = e.currentTarget.valueAsNumber
          setDraft(pending.current)
          if (!dragging.current) commitVolume()
        }}
        onPointerUp={commitVolume} onLostPointerCapture={commitVolume} onKeyUp={commitVolume} onBlur={commitVolume} />
    </label>
    {(['fadeIn', 'fadeOut'] as const).map((field) => {
      const caption = field === 'fadeIn' ? tr('Нарастание') : tr('Затухание')
      return <label key={field}>
        <span>{caption}{tr(', с')}</span>
        <input key={fader[field]} aria-label={caption + ' · ' + title} type="number" min={0} max={86400} step={0.1}
          defaultValue={fader[field]} onKeyDown={(e) => { if (e.key === 'Enter') e.currentTarget.blur() }}
          onBlur={(e) => {
            const input = e.currentTarget
            const value = Math.min(86400, Math.max(0, input.valueAsNumber || 0))
            input.value = String(value)
            if (value !== fader[field]) void saveInOrder({ [field]: value }).catch((error: Error) => {
              input.value = String(fader[field])
              toast(error.message)
            })
          }} />
      </label>
    })}
  </div>
}

export function SceneAudioMute({ scene, lane, compact = false }: { scene: Scene; lane: AudioLane; compact?: boolean }) {
  const { changeProject, toast } = useStudio()
  const [saving, setSaving] = useState(false)
  const muted = sceneAudioFader(scene, lane).muted
  const title = timelineAudioMuteLabel(muted, audioLaneNames[lane], scene.name)
  return <IconButton label={title} icon={muted ? VolumeX : Volume2} active={muted} aria-pressed={muted} disabled={saving}
    className={compact ? 'scene-lane-mute' : undefined} onClick={async () => {
      setSaving(true)
      try {
        await changeProject((project) => patchSceneAudio(project, scene.id, lane, { muted: !muted }))
      } catch (error) {
        toast((error as Error).message)
      } finally {
        setSaving(false)
      }
    }} />
}

export function SceneAudioMixer({ scene, lane }: { scene: Scene; lane: AudioLane }) {
  const { changeProject } = useStudio()
  const title = audioLaneNames[lane] + tr(' в сцене')
  return <section className="lane-mixer" aria-label={title}>
    <div className="lane-mixer-heading"><strong>{title}</strong><SceneAudioMute scene={scene} lane={lane} /></div>
    <FaderFields title={title} fader={sceneAudioFader(scene, lane)}
      save={async (patch) => { await changeProject((project) => patchSceneAudio(project, scene.id, lane, patch)) }} />
    {lane === 'music' && <small>{tr('Плавные переходы связывают громкость этой сцены с соседними.')}</small>}
  </section>
}

export function MusicFilePicker({ compact = false }: { compact?: boolean }) {
  const { p, changeProject, toast } = useStudio()
  const [busy, setBusy] = useState(false)
  return <span className={compact ? 'music-pick compact' : 'music-pick'} title={compact ? tr('Загрузить MP3') : undefined}>
    <FilePick accept=".mp3,audio/mpeg" disabled={busy || !p.id} onPick={async (file) => {
      setBusy(true)
      try {
        if (!file.name.toLowerCase().endsWith('.mp3')) throw Error(tr('Выберите файл MP3.'))
        const media = await uploadMedia(file, p.id)
        if (!media.hasAudio || !media.durationMs || media.hasVideo) throw Error(tr('В файле нет звуковой дорожки.'))
        const duration = media.durationMs / 1000
        await changeProject((project) => ({ ...project,
          audioMuted: { ...project.audioMuted, music: project.audioMuted?.music ?? false }, musicBed: {
          url: media.url, name: file.name, duration,
          gain: project.musicBed?.gain ?? .35, fadeIn: project.musicBed?.fadeIn ?? .4, fadeOut: project.musicBed?.fadeOut ?? .6,
        } }), 'Загружена музыка фильма', file.name)
        toast(tr('Музыка добавлена на весь фильм'))
      } catch (error) {
        toast((error as Error).message)
      } finally {
        setBusy(false)
      }
    }}>
      <Glyph icon={Upload} size={14} />
      {compact ? <span className="music-pick-label">{tr('Загрузить MP3')}</span> : busy ? tr('Загружаем…') : p.musicBed ? tr('Заменить MP3') : tr('Загрузить MP3')}
    </FilePick>
  </span>
}

function FilmMusicGeneration() {
  const { p, w, catalog, open, generationQueued } = useStudio()
  const [modelId, setModelId] = useState('')
  const [prompt, setPrompt] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const lock = useRef(false)
  const models = catalog.value?.catalog.audio.filter((item) => item.configured && ['music', 'film-music'].includes(item.role || '')) ?? []
  const model = models.find((item) => item.id === modelId) ||
    models.find((item) => item.id === catalog.value?.defaults.filmMusicModel) || models[0]
  const options = useAudioModelOptions(model, busy)
  const seconds = spans(p.scenes, 'result').reduce((total, shot) => total + Math.max(1, Math.round(shot.length * 24)), 0) / 24
  const latest = w.jobs.find((job) => job.projectId === p.id && job.spec.audioRole === 'film-music')
  const pending = latest && (latest.blocksGeneration || latest.status === 'running' || latest.status === 'queued')
  async function generate() {
    if (!model || !options.valid || !prompt.trim() || lock.current || pending) return
    lock.current = true
    setBusy(true)
    setError('')
    try {
      const body = { kind: 'audio', operation: 'film-music', projectId: p.id, model: model.id,
        description: prompt.trim(), ...options.params }
      const plan = await api<{token: string}>('plan', body)
      await generationQueued(await submitJobs({ ...body, planToken: plan.token }))
    } catch (e) {
      setError((e as Error).message)
    } finally {
      lock.current = false
      setBusy(false)
    }
  }
  return <div className="film-music-generation">
    <Field label={tr('Описание музыки')}><textarea disabled={busy} rows={2} maxLength={2000} value={prompt}
      placeholder={tr('Жанр, настроение и инструменты')} onChange={(e) => setPrompt(e.target.value)} /></Field>
    <div className="fields-2"><ProviderModelFields models={models} model={model} label={tr('Модель музыки фильма')}
      disabled={busy} onChange={(item) => setModelId(item.id)} /></div>
    {options.field}
    <div className="row-tools">
      <Button primary icon={Sparkles} disabled={!model || !options.valid || !prompt.trim() || !seconds || busy || !!pending}
        onClick={() => void generate()}>{busy ? tr('Добавляем…') : tr('Сгенерировать музыку')}</Button>
      <small>{tr('Весь фильм · ')}{secondsText(seconds)}{seconds > (model?.maxSeconds || 600) ? tr(' · с повтором записи') : ''}</small>
      {!model && catalog.value && <Button onClick={() => open({kind: 'settings'})}>{tr('Настройки моделей')}</Button>}
    </div>
    {model?.provider === 'runpod' && <small>{tr('Оплачивается время работы GPU, включая запуск и ожидание перед выключением.')}</small>}
    {latest && (pending || latest.status === 'error' || latest.status === 'stale') && <GenerationStatus job={latest} />}
    {error && <p role="alert" className="error">{error}</p>}
  </div>
}

export function FilmMusicMixer() {
  const { p, changeProject, toast, manualOnly } = useStudio()
  const bed = p.musicBed
  return <section className="lane-mixer" aria-label={tr('Сквозная музыка фильма')}>
    <div className="lane-mixer-heading">
      <span className="lane-mixer-title"><Glyph icon={Music2} /> <strong>{tr('Музыка фильма')}</strong></span>
      <div className="row-tools">
        <MusicFilePicker />
        {bed && <Button icon={Trash2} onClick={() => void changeProject((project) => project.musicBed?.url === bed.url
          ? { ...project, musicBed: undefined } : project, 'Убрана сквозная музыка').catch((err: Error) => toast(err.message))}>{tr('Убрать')}</Button>}
      </div>
    </div>
    {!manualOnly && <FilmMusicGeneration />}
    {bed && <>
      <small className="music-file-name" title={bed.name}>{bed.name} · {secondsText(bed.duration)}</small>
      <FaderFields key={bed.url} title={tr('Музыка фильма')} fader={bed} save={async (patch) => {
        await changeProject((project) => project.musicBed?.url === bed.url
          ? { ...project, musicBed: { ...project.musicBed, ...patch } } : project)
      }} />
    </>}
  </section>
}
