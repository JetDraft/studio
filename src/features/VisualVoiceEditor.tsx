import { locale, localized, tr } from '../i18n.ts'
import { useEffect, useId, useRef, useState } from 'react'
import { Check, Mic, Sparkles, Trash2, Upload } from 'lucide-react'
import { api, notifyWorkspace, submitJobs, type Catalog } from '../api'
import { AudioPreview } from '../components/AudioPreview'
import { JobProgress } from '../components/GenerationStatus'
import { ProviderModelFields } from '../components/ProviderModelFields'
import { Button, Dialog, Empty, Field, FilePick, Glyph, IconButton, Picture } from '../components/UI'
import { languageName } from '../dialogue'
import { isActiveJob, jobErrorMessage } from '../generationActivity'
import type { CharacterVoice, CharacterVoiceSample, Look, Project, Visual, VoiceTrial } from '../model'
import { useStudio } from '../session'
import { storeBlob, useMedia } from '../storage'
import { projectVisual } from '../visualReferences'

type VoiceMode = 'design' | 'preset' | 'reference' | 'file'
type VoiceTarget = { project: Project; visual: Visual; look?: Look }
type VoiceDraft = { mode: VoiceMode; voice: CharacterVoice; description: string; text: string }
type VoiceVersion = {
  id: string
  label: string
  voice: CharacterVoice & { sample: CharacterVoiceSample }
  date?: string
  episode?: string
}

const normalize = (value: string) => value.trim().toLocaleLowerCase('ru').replaceAll('ё', 'е')
const russianPresets: Record<string, string> = localized({
  Russian_HandsomeChildhoodFriend: 'Друг детства',
  Russian_BrightHeroine: 'Яркая героиня',
  Russian_AmbitiousWoman: 'Амбициозная женщина',
  Russian_ReliableMan: 'Надёжный мужчина',
  Russian_CrazyQueen: 'Эксцентричная королева',
  Russian_PessimisticGirl: 'Пессимистичная девушка',
  Russian_AttractiveGuy: 'Привлекательный парень',
  'Russian_Bad-temperedBoy': 'Раздражённый юноша',
})

function presetName(preset: string, genders: Catalog['voicePresetGenders']) {
  const gender = genders?.[preset]
  const label = russianPresets[preset] || preset
  return gender ? label + ' · ' + (gender === 'male' ? tr('мужской') : tr('женский')) : label
}

function trialVersion(trial: VoiceTrial, genders: Catalog['voicePresetGenders']): VoiceVersion {
  return {
    id: trial.id,
    label: trial.preset ? presetName(trial.preset, genders) : trial.source === 'reference' ? tr('По записи') : tr('По описанию'),
    voice: { language: trial.language, preset: trial.preset,
      sample: { url: trial.url, name: tr('Пробная запись'), description: trial.description, text: trial.text } },
    date: trial.time ? new Date(trial.time).toLocaleString(locale, {
      day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit',
    }) : undefined,
    episode: trial.origin?.episode,
  }
}

function VoiceSampleSettings({
  target, draft, blocked, saving, canClear, saveError, close, save, queued,
}: {
  target: VoiceTarget
  draft: VoiceDraft
  blocked: boolean
  saving: boolean
  canClear: boolean
  saveError: string
  close: () => void
  save: (voice: CharacterVoice, file?: File, referenceText?: string) => Promise<void>
  queued: (id: string) => void
}) {
  const { project, visual, look } = target
  const { w, catalog, manualOnly } = useStudio()
  const portrait = look || visual.looks.find((item) => item.image)
  const savedVoice = look?.voice ?? visual.voice
  const canReference = savedVoice?.language === 'ru' && !!savedVoice.sample?.text?.trim()
  const [voice, setVoice] = useState(draft.voice)
  const [mode, setMode] = useState(draft.mode)
  const [description, setDescription] = useState(draft.description)
  const [text, setText] = useState(draft.text)
  const [referenceText, setReferenceText] = useState(draft.voice.sample?.text ?? '')
  const [modelId, setModelId] = useState('')
  const [speed, setSpeed] = useState(1)
  const [pitch, setPitch] = useState(0)
  const [file, setFile] = useState<File>()
  const [localPreview, setLocalPreview] = useState('')
  const [generating, setGenerating] = useState(false)
  const [error, setError] = useState('')
  const sending = useRef(false)
  const descriptionHint = useId()
  const busy = saving || generating
  const serverPreview = useMedia(mode === 'file' ? voice.sample?.url : undefined)
  const preview = file ? localPreview : serverPreview
  const presets = catalog.value?.voicePresets ?? {}
  const genders = catalog.value?.voicePresetGenders
  const languages = mode === 'reference' ? ['ru'] : [...new Set([...(catalog.value?.voiceLanguages ?? ['ru']), voice.language])]
  const models = (catalog.value?.voiceSampleModels ?? []).filter((item) => item.configured && item.sampleMode === mode)
  const preferred = mode === 'reference' ? catalog.value?.defaults.russianVoiceReferenceModel
    : mode === 'design' ? catalog.value?.defaults.voiceDesignModel : catalog.value?.defaults.voicePresetModel
  const model = models.find((item) => item.id === modelId) || models.find((item) => item.id === preferred) || models[0]
  const canDesign = catalog.value?.voiceDesignLanguages?.includes(voice.language)
  const descriptionLimit = model?.descriptionLimit ?? 1200
  const descriptionLength = [...description.trim()].length
  const tooLong = descriptionLength > descriptionLimit
  const generationDisabled = busy || blocked || !model || !text.trim() ||
    (mode === 'design' ? !canDesign || !descriptionLength || tooLong : mode === 'reference' ? !canReference : !voice.preset)
  const recordings = mode === 'file' ? w.projects.flatMap((entry) => {
    const linked = visual.folderVisualId && entry.folderId === project.folderId
      ? entry.visuals.find((item) => item.folderVisualId === visual.folderVisualId)
      : projectVisual(entry, { projectId: project.id, visualId: visual.id })
    if (!linked) return []
    return entry.scenes.flatMap((scene) => {
      if (look && scene.bindings[linked.id] !== look.id) return []
      if (scene.dialogue?.edited && !scene.dialogue.cues.some((cue) => cue.kind === 'speech')) return []
      return (scene.voiceover?.lines ?? []).filter((line) => line.url.startsWith('srv:') && !line.warning &&
        (line.character === linked.id || normalize(line.character) === normalize(linked.name))).map((line) => ({
          line,
          label: scene.name + ' · ' + (['fal-ai/chatterbox/text-to-speech/multilingual', 'alibaba:qwen@3-tts-1.7b-base', 'runpod/espeech-tts-1-rl-v2'].includes(line.voiceModel || '') ? tr('По образцу') :
            line.voiceModel?.includes('elevenlabs') ? 'ElevenLabs' : presetName(line.voice, genders)) + ' · ' + line.text,
          title: entry.name + ' · ' + scene.name,
        }))
    })
  }) : []

  useEffect(() => {
    if (!file) return
    const url = URL.createObjectURL(file)
    setLocalPreview(url)
    return () => URL.revokeObjectURL(url)
  }, [file])

  async function generate() {
    if (sending.current || generationDisabled || mode === 'file') return
    sending.current = true
    setGenerating(true)
    setError('')
    try {
      const body = { kind: 'voice-sample', projectId: project.id, visualId: visual.id, ...(look && { lookId: look.id }),
        targetLanguage: voice.language, text: text.trim(), model: model?.id, speechSpeed: speed, voicePitch: pitch,
        ...(mode === 'design' ? { description: description.trim() } : mode === 'preset' ? { voicePreset: voice.preset } : {}) }
      const plan = await api<{ token: string }>('plan', body)
      const receipt = await submitJobs({ ...body, planToken: plan.token })
      queued(receipt.ids[0] || '')
    } catch (e) {
      setError((e as Error).message)
    } finally {
      notifyWorkspace()
      sending.current = false
      setGenerating(false)
    }
  }

  return <Dialog
    wide={mode !== 'file'}
    title={mode === 'file' ? tr('Голос из записи') : tr('Генерация образца голоса')}
    sub={[visual.name, look?.name].filter(Boolean).join(' · ')}
    close={() => { if (!busy && !sending.current) close() }}
    footer={<>
      <Button disabled={busy} onClick={close}>{tr('Отмена')}</Button>
      {(mode === 'file' || mode === 'preset') && <Button primary={mode === 'file'} icon={Check} disabled={busy || !(file || voice.sample || voice.preset || canClear)}
        onClick={() => void save(voice, file, mode === 'file' ? referenceText.trim() : undefined)}>{saving ? tr('Сохраняем…') : tr('Сохранить голос')}</Button>}
      {mode !== 'file' && <Button primary icon={Sparkles} disabled={generationDisabled} onClick={() => void generate()}>
        {generating ? tr('Добавляем…') : tr('Сгенерировать')}
      </Button>}
    </>}
  >
    <div className="character-voice-form">
      <div className="fields-2">
        {!manualOnly && <Field label={tr('Способ создания')}><select value={mode} disabled={busy} onChange={(e) => {
          const method = e.target.value as VoiceMode
          setMode(method)
          if (method === 'preset' && !voice.preset) setVoice({ ...voice, preset: presets[voice.language]?.[0] })
          if (method === 'reference') setVoice({ ...voice, language: 'ru' })
        }}>
          <option value="design">{tr('По описанию')}</option><option value="preset">{tr('Готовый пресет')}</option>
          {canReference && <option value="reference">{tr('По сохранённой записи')}</option>}
          <option value="file">{tr('Из записи')}</option>
        </select></Field>}
        <Field label={tr('Язык голоса')}>
          <select value={voice.language} disabled={busy} onChange={(e) => setVoice({ ...voice, language: e.target.value,
            preset: mode === 'preset' ? presets[e.target.value]?.[0] : undefined })}>
            {languages.map((language) => <option key={language} value={language}>{languageName(language)}</option>)}
          </select>
        </Field>
      </div>
      {(mode === 'preset' || manualOnly) && <Field label={tr('Голос для озвучки')}>
        <select value={voice.preset ?? ''} disabled={busy} onChange={(e) => setVoice({ ...voice, preset: e.target.value || undefined })}>
          <option value="">{file || voice.sample ? tr('По аудиообразцу') : look ? tr('Голос персонажа') : tr('Автоматический подбор')}</option>
          {[...new Set([...(presets[voice.language] ?? []), ...(voice.preset ? [voice.preset] : [])])].map((preset) => (
            <option key={preset} value={preset}>{presetName(preset, genders)}</option>
          ))}
        </select>
      </Field>}
      {mode !== 'file' ? <>
        <div className="fields-2"><ProviderModelFields models={models} model={model} label={tr('Модель образца')}
          disabled={busy} onChange={(next) => setModelId(next.id)} /></div>
        <div className="fields-2">
          <Field label={tr('Темп голоса')}><select value={speed} disabled={busy} onChange={(e) => setSpeed(+e.target.value)}>
            {[.7, .8, .9, 1, 1.1, 1.2].map((n) => <option key={n} value={n}>{n.toLocaleString(locale)}×</option>)}
          </select></Field>
          <Field label={tr('Высота голоса')}><select value={pitch} disabled={busy} onChange={(e) => setPitch(+e.target.value)}>
            {[-6, -4, -2, 0, 2, 4, 6].map((n) => <option key={n} value={n}>{n > 0 ? '+' : ''}{n}{tr(' полутонов')}</option>)}
          </select></Field>
        </div>
        <div className="fields-2 voice-sample-prompts">
          {mode === 'design' && <div>
            <Field label={tr('Описание голоса')}>
              <textarea rows={3} maxLength={1200} value={description} disabled={busy} onChange={(e) => setDescription(e.target.value)}
                aria-describedby={descriptionHint} aria-invalid={tooLong || undefined}
                placeholder={tr('Например, взрослый мужчина со спокойной речью, средне-низким тембром и чёткой дикцией')} />
            </Field>
            <p id={descriptionHint} className={tooLong ? 'error' : 'note'}>
              {descriptionLength}{tr(' из ')}{descriptionLimit}{tr(' символов')}{tooLong && tr('. Сократите описание.')}
            </p>
          </div>}
          <Field label={tr('Текст пробной реплики')}>
            <textarea rows={3} maxLength={300} value={text} disabled={busy} onChange={(e) => setText(e.target.value)} />
          </Field>
        </div>
        {mode === 'reference' && <p className="note">{tr('Ударение можно поставить над гласной или знаком «+» перед ней. Например, постучи́ или постуч+и.')}</p>}
        {mode === 'design' && portrait && <details className="voice-appearance-details">
          <summary>{tr('Описание образа')}</summary>
          <div className="voice-appearance">
            <Picture asset={portrait.image} alt={tr('Образ · ') + visual.name} />
            <div><strong>{portrait.name}</strong>{portrait.description && <p className="note">{portrait.description}</p>}</div>
          </div>
        </details>}
        {blocked && <p className="note">{tr('Новая проба доступна после завершения предыдущего задания.')}</p>}
        {!model && catalog.value && <p className="note">{tr('Подключите модель для выбранного способа записи.')}</p>}
        {mode === 'design' && !canDesign && <p className="note">{tr('Для этого языка выберите способ «Готовый пресет».')}</p>}
      </> : <>
        {!!recordings.length && <Field label={tr('Выбрать сохранённую реплику')}>
          <select value="" disabled={busy} onChange={(e) => {
            if (!e.target.value) return
            const { line, title } = recordings[Number(e.target.value)]
            setFile(undefined)
            setReferenceText(line.text.length <= 300 ? line.text : '')
            setVoice({ language: line.language, sample: { url: line.url, name: title, text: line.text.length <= 300 ? line.text : undefined } })
          }}>
            <option value="">{tr('Выберите реплику')}</option>
            {recordings.map(({ line, label }, i) => <option key={line.url + i} value={i}>{label}</option>)}
          </select>
        </Field>}
        <div className="character-voice-controls">
          <FilePick accept=".wav,.mp3,.m4a,.ogg" disabled={busy} onPick={(audio) => {
            setLocalPreview('')
            setFile(audio)
            setReferenceText('')
            setVoice({ ...voice, preset: undefined, sample: undefined })
          }}>
            <Glyph icon={Upload} /> {file || voice.sample ? tr('Заменить образец') : tr('Загрузить образец')}
          </FilePick>
          {(file || voice.sample) && <Button disabled={busy} onClick={() => {
            setFile(undefined)
            setReferenceText('')
            setVoice({ ...voice, sample: undefined })
          }}>{tr('Убрать образец')}</Button>}
        </div>
        {preview && <AudioPreview label={file?.name || voice.sample?.name || tr('Образец голоса')} url={preview} />}
        {(file || voice.sample) && <Field label={tr('Точный текст записи для E-Speech')}>
          <textarea rows={2} maxLength={300} value={referenceText} disabled={busy} onChange={(e) => setReferenceText(e.target.value)} />
        </Field>}
      </>}
      {(error || saveError) && <p className="error" role="alert">{error || saveError}</p>}
    </div>
  </Dialog>
}

export function VisualVoiceEditor({ project, visual, look, close }: VoiceTarget & { close: () => void }) {
  const { w, p, catalog, open, changeProject, refresh, toast, manualOnly } = useStudio()
  const plan = project.wizard?.voices?.[look?.id || visual.id] || (look ? look.voicePlan : visual.voicePlan)
  const [original] = useState(look ? look.voice : visual.voice)
  const [settings, setSettings] = useState<VoiceDraft>()
  const [selectedId, setSelectedId] = useState('')
  const [queuedId, setQueuedId] = useState('')
  const [removal, setRemoval] = useState<'voice' | VoiceVersion>()
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const locked = useRef(false)
  const strip = useRef<HTMLDivElement>(null)
  const selectedCard = useRef<HTMLDivElement>(null)
  const genders = catalog.value?.voicePresetGenders
  const jobs = w.jobs.filter((job) => {
    const target = job.voiceSampleTarget
    return target && target.lookId === look?.id && (
      job.projectId === project.id && target.visualId === visual.id ||
      !!visual.folderVisualId && target.folderVisualId === visual.folderVisualId && target.folderId === project.folderId)
  })
  const active = jobs.find((job) => isActiveJob(job) || job.blocksGeneration)
  const running = isActiveJob(active) ? active : undefined
  const failed = active?.recovery ? active : jobs[0]?.status === 'error' ? jobs[0] : undefined
  const recent = jobs.flatMap((job): VoiceTrial[] => job.status === 'done' && job.output && job.voiceSampleTarget
    ? [{ id: job.id, url: job.output, language: job.voiceSampleTarget.language, preset: job.voiceSampleTarget.preset,
        source: job.voiceSampleTarget.source, description: job.spec.style, text: job.spec.script, time: job.finishedAt ?? job.time }] : [])
  const trials = look ? look.voiceTrials : visual.voiceTrials
  const versions = [...recent.toReversed(), ...(trials ?? []).filter((trial) => !recent.some((item) => item.id === trial.id))]
    .sort((a, b) => (a.time ?? 0) - (b.time ?? 0))
    .map((trial) => trialVersion(trial, genders))
  const stored = original?.sample
  let saved: VoiceVersion | undefined
  if (stored) {
    const match = versions.findIndex(({ voice }) =>
      voice.sample.url === stored.url && voice.preset === original.preset && voice.language === original.language)
    const version = versions[match]
    saved = { ...version, id: version?.id || 'saved-voice', label: stored.name || tr('Сохранённая запись'),
      voice: { ...original, sample: stored } }
    if (version) versions[match] = saved
    else versions.unshift(saved)
  }
  const completed = queuedId ? versions.find((version) => version.id === queuedId) : undefined
  const submitting = !!queuedId && !completed && !jobs.some((job) => job.id === queuedId)
  const requestedId = selectedId || running?.id
  const selected = completed ?? (requestedId
    ? versions.find((version) => version.id === requestedId)
    : saved ?? versions.at(-1))
  const isSaved = !!selected && selected === saved
  const sample = selected?.voice.sample
  const preview = useMedia(sample?.url)
  const reference = original ?? visual.voice
  const canReference = reference?.language === 'ru' && !!reference.sample?.text?.trim() &&
    catalog.value?.voiceSampleModels?.some((model) => model.sampleMode === 'reference')
  const completedId = completed?.id
  const runningId = running?.id
  const previewId = selected?.id

  useEffect(() => {
    if (completedId) {
      setSelectedId(completedId)
      setQueuedId('')
    } else if (!queuedId && !selectedId && runningId) {
      setSelectedId(runningId)
      setQueuedId(runningId)
    }
  }, [completedId, runningId, queuedId, selectedId])

  useEffect(() => {
    const list = strip.current
    const card = selectedCard.current
    if (!list || !card) return
    const left = card.offsetLeft - 2
    const right = card.offsetLeft + card.offsetWidth + 2
    if (left < list.scrollLeft) list.scrollLeft = left
    else if (right > list.scrollLeft + list.clientWidth) list.scrollLeft = right - list.clientWidth
  }, [previewId])

  function edit(mode: VoiceMode) {
    const voice = original ?? {
      language: (mode !== 'file' && selected?.voice.language) || plan?.language || visual.voice?.language || 'ru',
      preset: mode === 'preset' ? selected?.voice.preset : undefined,
    }
    const chosen = selected?.id === selectedId ? sample : undefined
    const failedDesign = failed?.spec.style ? failed.spec : undefined
    setError('')
    setSettings({
      mode,
      voice: mode === 'reference' ? { ...voice, language: 'ru' }
        : mode === 'preset' && !voice.preset ? { ...voice, preset: catalog.value?.voicePresets?.[voice.language]?.[0] } : voice,
      description: chosen?.description || failedDesign?.style || stored?.description || jobs.find((job) => job.spec.style)?.spec.style || plan?.description || '',
      text: chosen?.text ?? failedDesign?.script ?? stored?.text ?? jobs[0]?.spec.script ?? plan?.text ??
        (voice.language === 'ru' ? 'Я тебя внимательно слушаю. Давай спокойно поговорим и решим, что делать дальше.' : ''),
    })
  }

  async function save(voice: CharacterVoice | undefined, file?: File, referenceText?: string) {
    if (locked.current) return
    locked.current = true
    setSaving(true)
    setError('')
    try {
      const recording = file ? { url: await storeBlob(file, project.id), name: file.name } : voice?.sample
      const sample = recording && referenceText !== undefined ? { ...recording, text: referenceText || undefined } : recording
      const next = voice && (voice.preset || sample) ? { ...voice, sample } : undefined
      await changeProject((current) => {
        const actor = current.visuals.find((v) => v.id === visual.id && (!v.sharedFrom || v.folderVisualId))
        const variant = actor?.looks.find((item) => item.id === look?.id)
        const saved = look ? variant?.voice : actor?.voice
        if (actor?.kind !== 'Персонаж' || (look && !variant) || JSON.stringify(saved) !== JSON.stringify(original)) {
          throw Error(tr('Голос персонажа изменился. Откройте окно заново.'))
        }
        return { ...current, visuals: current.visuals.map((v) => {
          if (v !== actor) return v
          if (variant) return { ...v, looks: v.looks.map((item) => item === variant ? { ...item, voice: next } : item) }
          return { ...v, voice: next }
        }) }
      }, 'Настроен голос персонажа', visual.name, project.id)
      close()
      toast(next ? tr('Голос персонажа сохранён') : tr('Голос персонажа сброшен'))
    } catch (e) {
      setError((e as Error).message)
    } finally {
      locked.current = false
      setSaving(false)
    }
  }

  async function removeTrial(version: VoiceVersion) {
    if (locked.current) return
    locked.current = true
    setSaving(true)
    setError('')
    try {
      await api('v1/actions/delete_voice_sample', { projectId: project.id, visualId: visual.id,
        ...(look && { lookId: look.id }), trialId: version.id, previous: version.voice.sample.url })
      setRemoval(undefined)
      setSelectedId((id) => id === version.id ? '' : id)
      notifyWorkspace()
      await refresh()
      toast(tr('Проба голоса удалена'))
    } catch (e) {
      setError((e as Error).message)
    } finally {
      locked.current = false
      setSaving(false)
    }
  }

  return <>
    <Dialog
      wide
      title={tr('Образец голоса')}
      sub={[visual.name, look?.name, project.name].filter(Boolean).join(' · ')}
      close={() => { if (!locked.current) close() }}
    >
      <div className="take-review ready-audio voice-sample-review">
        <div className="take-review-scroll">
          {selected && sample ? <AudioPreview label={selected.label} url={preview}
            layers={[{ asset: sample.url, offset: 0, gain: 1 }]}>
            {sample.text && <p className="note voice-sample-line">{sample.text}</p>}
          </AudioPreview> : <Empty icon={Mic} title={running || submitting ? tr('Образец готовится')
            : versions.length ? tr('Выберите образец для прослушивания')
            : original?.preset ? presetName(original.preset, genders) : tr('Пока нет образца голоса')}>
            {!running && !submitting && !versions.length && original?.preset && <span>{tr('Готовый пресет')}</span>}
            {!running && !submitting && !versions.length && !original && look && visual.voice && <span>{tr('Образ использует общий голос персонажа.')}</span>}
          </Empty>}
          {!!versions.length && <>
            <div className="take-heading">
              <h3>{tr('Версии образца ')}<small>{versions.length}</small></h3>
              {selected && <span>{[languageName(selected.voice.language), selected.episode, selected.date].filter(Boolean).join(' · ')}</span>}
            </div>
            <div ref={strip} className="take-strip" role="group" aria-label={tr('Версии образца')}>
              {versions.map((version) => {
                const highlighted = selected === version
                return <div key={version.id} ref={highlighted ? selectedCard : undefined} className={'take-card' + (highlighted ? ' selected' : '')}>
                  <button type="button" className="take-choice" aria-pressed={highlighted}
                    title={[version.label, version.episode, version.date].filter(Boolean).join(' · ')}
                    onClick={() => { setSelectedId(version.id); setError('') }}>
                    <span className="take-thumb audio-thumb">
                      <Glyph icon={Mic} size={23} />
                      {version === saved && <span className="take-mounted">{tr('Закреплён')}</span>}
                      {version.date && <small>{version.date}</small>}
                    </span>
                    <span className="take-label">
                      {highlighted && <Glyph icon={Check} size={13} />}
                      <span>{version.label}</span>
                    </span>
                  </button>
                  <IconButton icon={Trash2}
                    label={version === saved ? tr('Удалить голос') : [tr('Удалить пробу'), version.label, version.date].filter(Boolean).join(' · ')}
                    className="take-remove" disabled={saving}
                    onClick={() => { setRemoval(version === saved ? 'voice' : version); setError('') }} />
                </div>
              })}
            </div>
          </>}
          {(submitting || running || failed) && <div className="voice-sample-status">
            {submitting && <p role="status">{tr('Добавляем образец в очередь…')}</p>}
            {running && <JobProgress job={running} />}
            {failed && <>
              <p className="error" role="alert">{jobErrorMessage(failed)}</p>
              <div className="character-voice-controls">
                {failed.providerTaskId && !failed.providerTerminalError && failed.providerCancel !== 'confirmed' && failed.submissionState !== 'rejected' &&
                  <Button onClick={async () => {
                    try { await api('jobs/' + encodeURIComponent(failed.id) + '/resume', {}); notifyWorkspace() }
                    catch (e) { setError((e as Error).message) }
                  }}>{tr('Возобновить получение')}</Button>}
                {p.id === project.id && <Button onClick={() => { close(); open({ kind: 'queue', jobId: failed.id }) }}>{tr('Открыть задание')}</Button>}
              </div>
            </>}
          </div>}
        </div>
        {error && !settings && <p className="take-error error" role="alert">{error}</p>}
        {removal ? <div className="take-actions take-confirm" role="group" aria-label={removal === 'voice' ? tr('Удаление голоса') : tr('Удаление пробы')}>
          <span>{removal === 'voice' ? tr('Убрать сохранённый голос персонажа «') + visual.name + '»?'
            : tr('Удалить пробу «') + [removal.label, removal.date].filter(Boolean).join(' · ') + '»?'}</span>
          <Button disabled={saving} onClick={() => { setRemoval(undefined); setError('') }}>{tr('Отмена')}</Button>
          <Button className="danger" disabled={saving} icon={Trash2}
            onClick={() => void (removal === 'voice' ? save(undefined) : removeTrial(removal))}>{tr('Удалить')}</Button>
        </div> : <div className="take-actions">
          {original && !stored && <Button className="danger" icon={Trash2} disabled={saving}
            onClick={() => { setRemoval('voice'); setError('') }}>{tr('Удалить голос')}</Button>}
          {!manualOnly && <Button primary icon={Sparkles} className="take-generate" disabled={saving}
            onClick={() => edit(canReference ? 'reference' : (original ? original.preset : selected?.voice.preset) ? 'preset' : 'design')}>{tr('Сгенерировать')}</Button>}
          <Button icon={Upload} disabled={saving} onClick={() => edit('file')}>{manualOnly ? tr('Настроить голос') : tr('Из записи')}</Button>
          {selected && <Button primary icon={Check} disabled={saving || isSaved} onClick={() => void save(selected.voice)}>
            {saving ? tr('Сохраняем…') : isSaved ? tr('Закреплён') : tr('Закрепить')}
          </Button>}
        </div>}
      </div>
    </Dialog>
    {settings && <VoiceSampleSettings target={{ project, visual, look }} draft={settings} blocked={submitting || !!active}
      saving={saving} canClear={!!original} saveError={error} save={save}
      close={() => { setSettings(undefined); setError('') }}
      queued={(id) => {
        setQueuedId(id)
        setSelectedId(id)
        setSettings(undefined)
      }} />}
  </>
}
