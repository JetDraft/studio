import { locale, localized, systemMessage, tr } from '../i18n.ts'
import { useEffect, useRef, useState } from 'react'
import { AudioLines, ListVideo, Sparkles } from 'lucide-react'
import { api, submitJobs } from '../api'
import { ProviderModelFields } from '../components/ProviderModelFields'
import { useAudioModelOptions } from '../components/AudioModelOptions'
import { FolderSounds } from './FolderSounds'
import { Button, Dialog, Field } from '../components/UI'
import { audioLaneNames, secondsText, uid, type AudioLane } from '../model'
import { languageName } from '../dialogue'
import { navigate } from '../navigation'
import { languageEdition } from '../visualReferences'
import { useStudio } from '../session'
import { VoiceLanguageField } from './Voiceover'
import { soundtrackUrl } from './Playback'

const stages = localized({ voice: 'Реплики', ambience: 'Атмосфера и шумы', music: 'Музыка' })
const emotions = localized({
  '': 'По сценарию',
  neutral: 'Нейтрально',
  happy: 'Радость',
  sad: 'Грусть',
  angry: 'Гнев',
  fearful: 'Страх',
  disgusted: 'Отвращение',
  surprised: 'Удивление',
})
type Stage = {
  sceneId: string
  stage: keyof typeof stages
  reason: string
  quote?: { amount: number | null }
  sharedTrack?: boolean
  plannedSilence?: boolean
  modelId?: string
}
type SoundPlan = { count: number; rows: Stage[]; token: string }
const usd = (amount: number) => amount.toLocaleString(locale, { maximumFractionDigits: 5 }) + ' USD'

export function SoundtrackBatch({ title, sub, single = false, lane }: {
  title: string; sub: string; single?: boolean; lane?: AudioLane
}) {
  const { p, s, w, panel, catalog, close, open, commit, generationQueued } = useStudio()
  const initialSynthesis = panel?.synthesis || (single ? s?.voiceover?.synthesis : undefined)
  const [scope, setScope] = useState('all')
  const [language, setLanguage] = useState((p.dubOf && p.voiceLanguage) || (single && s?.voiceover?.target) || p.voiceLanguage || 'original')
  const [modelId, setModelId] = useState('')
  const [speechSource, setSpeechSource] = useState<string>(panel?.speechSource ?? (lane === 'voice' && s?.mix.voice.url ? 'mounted' : 'dialogue'))
  const [character, setCharacter] = useState('')
  const [effectsId, setEffectsId] = useState('')
  const [musicId, setMusicId] = useState('')
  const folder = !single && !lane && w.projectFolders?.find((item) => item.id === p.folderId)
  const [showFolder, setShowFolder] = useState(false)
  const audioModels = catalog.value?.catalog.audio.filter((item) => item.configured) || []
  const effectsModels = audioModels.filter((item) => item.role === 'effects')
  const musicModels = audioModels.filter((item) => item.storyMusic || item.role === 'music')
  const effectsModel = effectsModels.find((item) => item.id === (effectsId || catalog.value?.defaults.effectsModel)) || effectsModels[0]
  const musicModel = musicModels.find((item) => item.id === (musicId || catalog.value?.defaults.musicModel)) || musicModels[0]
  const characters = p.visuals.filter((visual) => visual.kind === 'Персонаж')
  const [speed, setSpeed] = useState(initialSynthesis?.speed ?? 1)
  const [pause, setPause] = useState(initialSynthesis?.pause ?? 0)
  const [emotion, setEmotion] = useState(initialSynthesis?.emotion || '')
  const [speech, setSpeech] = useState(lane !== 'effects')
  const [ambience, setAmbience] = useState(lane === 'effects' || (!lane && !p.dubOf))
  const [musicChoice, setMusic] = useState<boolean>()
  const music = !p.musicBed && (musicChoice ?? (!lane && !p.dubOf && !!catalog.value?.defaults.musicModel))
  const aceScore = music && musicModel?.role === 'film-music'
  const [listening, setListening] = useState<AudioLane | ''>('')
  const [replaceMusic, setReplaceMusic] = useState(false)
  const [ambiencePrompt, setAmbiencePrompt] = useState('')
  const [replaceVoiceChoice, setReplaceVoice] = useState<boolean>()
  const [replaceAmbienceChoice, setReplaceAmbience] = useState<boolean>()
  const [preview, setPreview] = useState<{ key: string; scopeKey: string; plan?: SoundPlan; error?: string }>()
  const [busy, setBusy] = useState(false)
  const effectOptions = useAudioModelOptions(ambience ? effectsModel : undefined, busy)
  const musicOptions = useAudioModelOptions(music ? musicModel : undefined, busy)
  const [error, setError] = useState('')
  const lock = useRef(false)
  const activeScene = single || scope === 'scene' ? s : undefined
  const timelineAudio = !single && scope === 'all'
  const replaceVoice = replaceVoiceChoice ?? !!(p.dubOf || (activeScene && activeScene.mix.voice.url))
  const replaceAmbience = replaceAmbienceChoice ?? !p.dubOf
  const models = catalog.value?.catalog.audio.filter((m) => m.speechFirst && m.configured) || []
  const available = models.filter((m) => language === 'original' || !m.languages || m.languages.includes(language))
  const savedModel = initialSynthesis?.profileId || initialSynthesis?.model
  const selected = models.find((m) => m.id === modelId) || (!modelId ? available.find((m) => m.id === savedModel) : undefined)
  const body = JSON.stringify({
    kind: 'voiceover',
    operation: 'batch',
    speechFirst: true,
    timelineAudio,
    lipSync: false,
    projectId: p.id,
    sceneIds: activeScene ? [activeScene.id] : undefined,
    speech,
    ...(speech && {
      targetLanguage: language,
      speechSource: lane === 'voice' ? speechSource : undefined,
      speechCharacter: lane === 'voice' && speechSource === 'mounted' && character ? character : undefined,
      speechProvider: selected?.provider,
      speechModel: selected?.id,
      speechSpeed: speed,
      speechPause: pause,
      speechEmotion: !selected || selected.emotion ? emotion : '',
      replaceVoice,
    }),
    ambience,
    music,
    replaceMusic,
    effectsModel: ambience ? effectsModel?.id : undefined,
    musicModel: music ? musicModel?.id : undefined,
    ...musicOptions.params,
    ...effectOptions.params,
    ambiencePrompt: ambience ? ambiencePrompt : '',
    replaceAmbience,
  })
  const revision = JSON.stringify([
    p.scenes.map((scene) => scene.folderSounds),
    p.scenes.map((scene) => [scene.id, scene.revision, scene.mix.voice, scene.mix.ambience, scene.mix.music, scene.voiceover, scene.bindings, scene.dialogue, scene.audioReset, scene.takeId, scene.takes.find((take) => take.id === scene.takeId)?.duration]),
    p.visuals.map((visual) => [visual.id, visual.name, visual.voice, visual.looks.map((look) => [look.id, look.voice])]),
    w.jobs.filter((job) => job.projectId === p.id && (job.spec.kind === 'audio'))
      .map((job) => [job.id, job.status, job.blocksGeneration, job.submissionState]),
  ])
  const key = body + revision
  const scopeKey = JSON.stringify([p.id, activeScene?.id, speech, ambience, music])
  const timelineReady = !timelineAudio || !!catalog.value?.timelineAudio
  const enabled = !!catalog.value && timelineReady && (!!(speech && models.length) || ambience || music)
  const current = enabled && preview?.key === key ? preview : undefined
  const plan = current?.plan
  const displayedPlan = enabled && preview?.scopeKey === scopeKey ? preview.plan : undefined
  const plannedModel = plan?.rows.find((row) => row.stage === 'voice')?.modelId
  const model = selected || models.find((m) => m.id === plannedModel)
    || available.find((m) => m.id === catalog.value?.defaults.speechModel) || available[0] || models[0]
  const languages = (catalog.value?.voiceLanguages || []).filter((code) => !selected?.languages || selected.languages.includes(code))
  const ready = catalog.value?.rolesReady
  const speechIssue = speech && catalog.value && !models.length ? tr('Подключите модель синтеза речи')
    : plan?.rows.find((row) => row.stage === 'voice' && row.reason.startsWith('Подключите '))?.reason
  const missingSound = ready && ((ambience && !effectsModel) || (music && !musicModel)
    || ((ambience && !ambiencePrompt.trim() || music) && !ready['sound-director']))
  const connectionIssue = systemMessage(speechIssue) || (missingSound ? tr('Подключите назначенную модель звука') : '')

  useEffect(() => {
    if (!enabled) return
    const request = new AbortController()
    const timer = window.setTimeout(() => {
      api<SoundPlan>('plan', JSON.parse(body), undefined, request.signal).then(
        (plan) => { if (!request.signal.aborted) setPreview({ key, scopeKey, plan }) },
        (e: Error) => { if (!request.signal.aborted) setPreview({ key, scopeKey, error: e.message }) },
      )
    }, 250)
    return () => {
      window.clearTimeout(timer)
      request.abort()
    }
  }, [body, enabled, key, scopeKey])

  async function send() {
    if (!plan?.count || lock.current) return
    lock.current = true
    setBusy(true)
    setError('')
    try {
      const receipt = await submitJobs({ ...JSON.parse(body), planToken: plan.token })
      await generationQueued(receipt)
    } catch (e) {
      setError((e as Error).message)
    } finally {
      lock.current = false
      setBusy(false)
    }
  }

  async function createEdition() {
    if (lock.current) return
    lock.current = true
    setBusy(true)
    setError('')
    const id = uid()
    try {
      await commit((workspace) => {
        if (workspace.projects.some((project) => project.id === id)) return workspace
        const source = workspace.projects.find((project) => project.id === p.id)
        if (!source) throw Error(tr('Проект уже удалён.'))
        const edition = languageEdition(source, id, language, languageName(language))
        return { ...workspace, projects: [...workspace.projects, edition] }
      })
      const synthesis = model && { model: model.id, speed, pause, emotion: model.emotion ? emotion : '' }
      navigate({ projectId: id, detail: { kind: 'batchVoice', synthesis } })
    } catch (e) {
      setError((e as Error).message)
    } finally {
      lock.current = false
      setBusy(false)
    }
  }

  const byScene = new Map<string, Stage[]>()
  for (const row of displayedPlan?.rows || []) {
    const entries = byScene.get(row.sceneId)
    if (entries) entries.push(row)
    else byScene.set(row.sceneId, [row])
  }
  const queued = plan?.rows.filter((row) => !row.reason) || []
  const cost = queued.reduce((sum, row) => sum + (row.quote?.amount || 0), 0)
  const partial = queued.some((row) => !row.sharedTrack && row.quote?.amount == null)
  return (
    <Dialog
      drawer={single}
      wide={!single}
      title={title}
      sub={sub}
      close={close}
      footer={
        <>
          <Button icon={ListVideo} onClick={() => open({ kind: 'queue' })}>{tr('Очередь')}</Button>
          {activeScene && <Button icon={AudioLines} onClick={() => open({ kind: 'audio', audioLane: lane })}>
            {lane ? audioLaneNames[lane] : tr('Готовое аудио')}
          </Button>}
          {activeScene && lane !== 'effects' && <Button onClick={() => open({ kind: 'generate' })}>{tr('К генерации видео')}</Button>}
        </>
      }
    >
      <div className="generation-toolbar">

        <Button primary icon={Sparkles} disabled={busy || !plan?.count || !musicOptions.valid} onClick={() => void send()}>
          {busy ? tr('Добавляем…') : lane === 'voice' ? tr('Сгенерировать речь') : lane === 'effects' ? tr('Сгенерировать эффекты') : tr('Сгенерировать аудио')}
        </Button>
      </div>
      {!single && plan && <p role="status" className="note">
        {plan.count ? [
          partial ? (cost ? tr('Оценка от ') + usd(cost) : tr('Стоимость зависит от разбора сценария')) : tr('Оценка ') + usd(cost),
          tr('Заданий к запуску · ') + plan.count,
        ].join(' · ') : tr('Нет новых заданий к запуску')}
      </p>}
      {!single && enabled && !current && <p role="status" className="note">{tr('Рассчитываем стоимость…')}</p>}
      {(error || current?.error || catalog.error) && (
        <p role="alert" className="error">{systemMessage(error || current?.error || catalog.error)}</p>
      )}
      {catalog.value && !timelineReady &&
        <p role="status" className="note">{tr('Для новой генерации аудио перезапустите сервер студии.')}</p>}
      {!single && <Field label={tr('Область запуска')}>
        <select disabled={busy} value={scope} onChange={(e) => setScope(e.target.value)}>
          <option value="all">{tr('Весь таймлайн · ')}{p.scenes.length}</option>
          {s && <option value="scene">{tr('Текущая сцена · ')}{s.name}</option>}
        </select>
      </Field>}
      {!lane && <p className="note">{p.dubOf ? tr('Озвучка на выбранном языке поверх музыки и шумов исходного монтажа.') :
        tr('Студия читает весь сюжет. Музыка и фон продолжаются через склейки, а реплики и отдельные шумы вступают по действию.')}</p>}
      {timelineAudio && p.scenes.length > 0 && (p.musicBed || p.scenes.some((scene) =>
        scene.source || scene.takeId || scene.folderSounds?.length || Object.values(scene.mix).some((layer) => layer.url))) &&
        <section className="panel-section ready-audio-player" aria-label={tr('Звук всего фильма')}>
          <div className="row-tools" role="group" aria-label={tr('Дорожка для прослушивания')}>
            {(p.musicBed ? ['', 'voice', 'effects', 'model', 'music'] as const : ['', 'voice', 'effects', 'model'] as const).map((option) => (
              <Button key={option} aria-pressed={listening === option} primary={listening === option}
                onClick={() => setListening(option)}>{option ? audioLaneNames[option] : tr('Весь микс')}</Button>
            ))}
          </div>
          <audio key={listening} aria-label={(listening ? audioLaneNames[listening] : tr('Микс')) + tr(' всего фильма')}
            src={soundtrackUrl(p, 'result', listening || undefined)} controls preload="none" />
        </section>}
      {folder && <details className="studio-card wizard-source" onToggle={(event) => setShowFolder(event.currentTarget.open)}>
        <summary>{tr('Звуки папки')} · {folder.content?.sounds.length ?? 0}</summary>
        {showFolder && <FolderSounds folder={folder} embedded />}
      </details>}
      <div className="soundtrack-fields">
        {lane !== 'effects' && <section className="panel-section soundtrack-options">
          {!lane && <label className="checkline">
            <input type="checkbox" checked={speech} disabled={busy} onChange={(e) => setSpeech(e.target.checked)} />
            {tr('Сгенерировать реплики')}
          </label>}
          {speech && <>
            {lane === 'voice' && <Field label={tr('Источник речи')}>
              <select value={speechSource} disabled={busy} onChange={(e) => setSpeechSource(e.target.value)}>
                <option value="mounted" disabled={!activeScene?.mix.voice.url}>{tr('Переозвучить текущую дорожку')}</option>
                <option value="dialogue">{tr('Создать по репликам')}</option>
              </select>
            </Field>}
            {lane === 'voice' && speechSource === 'dialogue' && activeScene && (
              <Button disabled={busy} onClick={() => open({ kind: 'script', scriptTab: 'dialogue' })}>{tr('Редактировать реплики')}</Button>
            )}
            {lane === 'voice' && speechSource === 'mounted' && activeScene &&
              !(activeScene.voiceover?.track === activeScene.mix.voice.url && activeScene.voiceover?.lines.length) &&
              !!characters.length && <Field label={tr('Кто говорит в записи')}>
                <select value={character} disabled={busy} onChange={(e) => setCharacter(e.target.value)}>
                  <option value="">{tr('Определить по сцене')}</option>
                  {characters.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
                </select>
              </Field>}
            <ProviderModelFields models={models} model={model} label={tr('Модель озвучки')} disabled={busy} onChange={(next) => {
              setModelId(next.id)
              if (next.languages && language !== 'original' && !next.languages.includes(language)) {
                setLanguage(next.languages.includes('ru') ? 'ru' : 'original')
              }
            }} />
            {!single && model?.per1000 != null && <p className="note">
              {tr('Тариф модели · ')}{usd(model.per1000)}{tr(' за 1 000 символов')}
            </p>}
            <VoiceLanguageField language={language} languages={languages} disabled={busy} choose={setLanguage} />
            {language !== 'original' && language !== (p.voiceLanguage || 'ru') && p.scenes.some((scene) => scene.takeId) &&
              <div>
                <Button disabled={busy} onClick={() => void createEdition()}>{tr('Создать языковую версию проекта')}</Button>
                <p className="note">{tr('В отдельном проекте сохранятся готовые видеодубли, музыка и монтаж.')}</p>
              </div>}
            <div className="fields-2">
              <Field label={tr('Темп речи')}>
                <select disabled={busy} value={speed} onChange={(e) => setSpeed(+e.target.value)}>
                  {[.7, .8, .9, 1, 1.1, 1.2].map((value) => <option key={value} value={value}>{value.toLocaleString(locale)}×</option>)}
                </select>
              </Field>
              <Field label={tr('Пауза между репликами')}>
                <select disabled={busy} value={pause} onChange={(e) => setPause(+e.target.value)}>
                  {[0, .2, .4, .6, 1, 2].map((value) => <option key={value} value={value}>{value ? secondsText(value) : tr('По сценарию')}</option>)}
                </select>
              </Field>
            </div>
            {model?.emotion && <Field label={tr('Эмоция')}>
              <select disabled={busy} value={emotion} onChange={(e) => setEmotion(e.target.value)}>
                {Object.entries(emotions).map(([value, name]) => <option key={value} value={value}>{name}</option>)}
              </select>
            </Field>}
            {!single && (!activeScene || activeScene.mix.voice.url) && <label className="checkline">
              <input type="checkbox" checked={replaceVoice} disabled={busy} onChange={(e) => setReplaceVoice(e.target.checked)} />
              {tr('Сгенерировать новую версию речи')}
            </label>}
          </>}
        </section>}
        {lane !== 'voice' && <><section className="panel-section soundtrack-options">
          <label className="checkline">
            <input type="checkbox" checked={ambience} disabled={busy} onChange={(e) => setAmbience(e.target.checked)} />
            {tr('Сгенерировать атмосферу и шумы')}
          </label>
          {ambience && <>
            <ProviderModelFields models={effectsModels} model={effectsModel} label={tr('Модель эффектов')}
              disabled={busy} onChange={(item) => setEffectsId(item.id)} />
            {effectOptions.field}
            <Field label={tr('Описание звука')}>
              <textarea disabled={busy} rows={2} maxLength={450} value={ambiencePrompt}
                onChange={(e) => setAmbiencePrompt(e.target.value)} placeholder={timelineAudio ? tr('По сценарию всего фильма') : tr('По сценарию сцены')} />
            </Field>
            {(!activeScene || activeScene.mix.ambience.url) && <label className="checkline">
              <input type="checkbox" checked={replaceAmbience} disabled={busy} onChange={(e) => setReplaceAmbience(e.target.checked)} />
              {tr('Сгенерировать новую версию атмосферы')}
            </label>}
          </>}
        </section>
        <section className="panel-section soundtrack-options">
          <label className="checkline">
            <input type="checkbox" checked={music} disabled={busy || !!p.musicBed} onChange={(e) => setMusic(e.target.checked)} />
            {tr('Сгенерировать музыку по сюжету')}
          </label>
          {p.musicBed && <p className="note">{tr('Музыка фильма заменяет музыку сцен. Чтобы записать музыку по сюжету, уберите общий трек.')}</p>}
          {music && <ProviderModelFields models={musicModels} model={musicModel} label={tr('Модель музыки по сюжету')}
            disabled={busy} onChange={(item) => setMusicId(item.id)} />}
          {musicOptions.field}
          {aceScore && <p className="note">{tr('Каждый новый музыкальный фрагмент запускает отдельное задание RunPod. Оплата за время работы GPU.')}</p>}
          {music && (!activeScene || activeScene.mix.music.url) && <label className="checkline">
            <input type="checkbox" checked={replaceMusic} disabled={busy} onChange={(e) => setReplaceMusic(e.target.checked)} />
            {tr('Сгенерировать новую версию музыки')}
          </label>}
        </section></>}
      </div>
      {connectionIssue && <div className="row-tools" role="status"><span>{connectionIssue}</span>
        <Button onClick={() => open({ kind: 'settings' })}>{tr('Настройки моделей')}</Button>
      </div>}
      {(!single || !connectionIssue) && displayedPlan && <div className="batch-list" aria-busy={!current}>
        {(activeScene ? [activeScene] : p.scenes).map((scene) => {
          const rows = byScene.get(scene.id)
          if (!rows || single && !rows.some((row) => row.reason)) return null
          return <div key={scene.id} className="batch-row soundtrack-row">
            {!single && <span>{scene.name}<small>{secondsText(scene.seconds)}</small></span>}
            <ul className="soundtrack-steps">
              {rows.filter((row) => !single || row.reason).map((row) => <li key={row.stage}>
                <span>{stages[row.stage]}</span>
                <span className={row.reason ? 'muted' : 'soundtrack-ready'}>
                  {systemMessage(row.reason) || (row.plannedSilence ? tr('Пауза по сценарию') : row.sharedTrack ? tr('Из общей дорожки') : row.quote?.amount == null ? tr('По сценарию') : usd(row.quote.amount))}
                </span>
              </li>)}
            </ul>
          </div>
        })}
      </div>}
      {!single && displayedPlan?.rows.some((row) => row.stage === 'voice' && !row.reason) && <p className="note">{tr('Оценка синтеза рассчитана по тексту реплик. Разбор текста и повторные записи оплачиваются отдельно.')}</p>}
    </Dialog>
  )
}
