import { locale, systemMessage, tr } from '../i18n.ts'
import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { Check, Clapperboard, Headphones, Mic, Plus, Square, Trash2 } from 'lucide-react'
import { notifyWorkspace, submitJobs } from '../api'
import { Button, Dialog, Field, IconButton } from '../components/UI'
import { SpeechLanguage } from '../components/SpeechLanguage'
import {
  cueKinds,
  languageName,
  speakerLabels,
  speechStatus,
  type DialogueCue,
  type SceneDialogue,
} from '../dialogue'
import type { Scene } from '../model'
import { useStudio } from '../session'
import { useMedia } from '../storage'
import { currentPage, guardBrowserTraversal, navigate, usePageLayer } from '../navigation'

const empty: SceneDialogue = { language: '', status: 'no_speech', cues: [] }
const clock = (time: number) => Number(time.toFixed(3)).toLocaleString(locale)
export function DialoguePreview({ scene, seconds }: { scene: Scene; seconds: number }) {
  const { open } = useStudio()
  const cues = scene.dialogue?.cues || []
  const scale = seconds / scene.seconds
  return (
    <section className="panel-section">
      <div className="row-tools">
        <h3>{tr('Реплики и артикуляция')}</h3>
        <Button onClick={() => open({ kind: 'script', scriptTab: 'dialogue' })}>
          {tr('Редактировать')}
        </Button>
      </div>
      {cues.length ? (
        <ul className="cue-preview">
          {[...cues]
            .sort((a, b) => a.start - b.start)
            .map((cue, i) => (
              <li key={i}>
                <small>
                  {clock(cue.start * scale)}–{clock(cue.end * scale)}{tr(' с ·')}{' '}
                  {speakerLabels[cue.speaker]}
                  {cue.language && ' · ' + languageName(cue.language)}
                </small>
                <span>
                  {cue.kind === 'speech'
                    ? cue.text
                    : cue.kind === 'vocal'
                      ? cueKinds.vocal
                      : tr('Голос без подтверждённого текста')}
                </span>
              </li>
            ))}
        </ul>
      ) : (
        <p className="note">
          {scene.dialogue
            ? speechStatus[scene.dialogue.status]
            : tr('Реплики для этой сцены ещё не добавлены.')}
        </p>
      )}
    </section>
  )
}

export function SceneScript({ scene, sub }: { scene: Scene; sub?: string }) {
  const { w, p, panel, open, close, toast, changeScene, catalog, manualOnly, videoSettings } = useStudio()
  const [tab, setTab] = useState<'script' | 'dialogue'>(panel?.scriptTab || 'script')
  const [scriptDraft, setScript] = useState<string | null>(null)
  const [draft, setDraft] = useState<SceneDialogue | null>(null)
  const [mode, setMode] = useState(scene.dialogue?.languageMode || 'auto')
  const [error, setError] = useState(''),
    [busy, setBusy] = useState(false)
  const [playing, setPlaying] = useState(false)
  const audio = useRef<HTMLAudioElement>(null),
    stopAt = useRef(0)
  const source = useMedia(scene.source?.url)
  const dialogue = draft || scene.dialogue || empty
  const videoEdit = p.workMode?.includes('video') && videoSettings(scene).model?.referenceFields?.[1] === 'ref_videos'
  const [confirmClose, setConfirmClose] = usePageLayer('confirmScriptClose', false)
  const leaving = useRef(false)
  const browserReturn = useRef(false)
  const dirty = (scriptDraft !== null && scriptDraft !== scene.script) ||
    (!!draft && JSON.stringify(draft.cues) !== JSON.stringify((scene.dialogue || empty).cues))
  useEffect(() => {
    if (!dirty) return
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [dirty])
  useLayoutEffect(() => {
    if (!dirty || confirmClose) return
    const editor = currentPage(), hash = location.hash
    function guardDraft() {
      const next = currentPage()
      if (leaving.current || (next.projectId === p.id && next.sceneId === editor.sceneId && next.detail?.kind === 'script')) return
      // A native Back has already moved to the destination. Keep it underneath the editor and its confirmation.
      navigate(editor, false, hash)
      browserReturn.current = true
      setConfirmClose(true)
    }
    return guardBrowserTraversal(guardDraft)
  }, [dirty, confirmClose, p.id, scene.id, setConfirmClose])
  function leave() {
    leaving.current = true
    if (browserReturn.current && confirmClose) history.go(-2)
    else close()
  }
  const speechJob = w.jobs.find(
    (j) => j.projectId === p.id && j.speechSource === scene.source?.url && !!j.speechSource,
  )
  const recognizing = speechJob?.status === 'running' || speechJob?.status === 'queued'
  useEffect(() => {
    const player = audio.current
    if (!playing || !player) return
    let frame = 0
    function tick() {
      if (!player || player.paused) return
      if (player.currentTime >= stopAt.current) player.pause()
      else frame = requestAnimationFrame(tick)
    }
    frame = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(frame)
  }, [playing])
  useEffect(() => {
    const player = audio.current
    return () => player?.pause()
  }, [])
  async function listen(start = 0, end = scene.seconds) {
    const player = audio.current
    if (!player || !scene.source) return
    try {
      const base = scene.source.start
      stopAt.current = base + end
      player.currentTime = base + start
      await player.play()
    } catch {
      setError(tr('Не удалось воспроизвести звук исходника.'))
    }
  }
  function update(cues: DialogueCue[]) {
    setError('')
    setDraft({ ...dialogue, cues, status: cues.length ? 'ready' : 'no_speech', edited: true })
  }
  function editCue(index: number, patch: Partial<DialogueCue>) {
    update(
      dialogue.cues.map((cue, i) =>
        i === index
          ? {
              ...cue,
              ...patch,
              voiceGender: patch.character !== undefined && patch.character !== cue.character ? undefined : cue.voiceGender,
              words:
                patch.text !== undefined || patch.start !== undefined || patch.end !== undefined
                  ? undefined
                  : cue.words,
            }
          : cue,
      ),
    )
  }
  async function recognize() {
    setBusy(true)
    setError('')
    try {
      await submitJobs({
        kind: 'transcribe',
        projectId: p.id,
        source: scene.source?.url,
        speechLanguage: mode,
      })
      notifyWorkspace()
      toast(tr('Распознавание речи добавлено в очередь'))
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  async function saveDraft() {
    if (
      draft?.cues.some(
        (c) =>
          !(c.end > c.start && c.start >= 0 && c.end <= scene.seconds) ||
          (c.kind === 'speech' && !c.text.trim()),
      )
    ) {
      setTab('dialogue')
      setError(tr('Проверьте границы реплик и заполните текст для каждой строки «Реплика».'))
      return false
    }
    try {
      if (draft || scriptDraft !== null)
        await changeScene(
          scene.id,
          {
            ...(scriptDraft !== null && scriptDraft !== scene.script && { script: scriptDraft, scriptFormat: 'action' }),
            ...(draft && {
              dialogue: { ...draft, cues: [...draft.cues].sort((a, b) => a.start - b.start) },
            }),
          },
          'Изменён сценарий сцены',
        )
      return true
    } catch (e) {
      setError((e as Error).message)
      return false
    }
  }
  return (
    <Dialog title={tr('Сценарий сцены')} sub={sub} drawer close={() => dirty ? setConfirmClose(true) : close()}>
    <form
      className="script-editor"
      onSubmit={async (e) => {
        e.preventDefault()
        if (await saveDraft()) {
          leave()
          toast(tr('Сценарий сохранён'))
        }
      }}
    >
      <nav className="tabs script-tabs" aria-label={tr('Раздел сценария')}>
        <button
          type="button"
          className={tab === 'script' ? 'chosen' : ''}
          aria-pressed={tab === 'script'}
          onClick={() => setTab('script')}
        >
          {tr('Описание сцены')}
        </button>
        <button
          type="button"
          className={tab === 'dialogue' ? 'chosen' : ''}
          aria-pressed={tab === 'dialogue'}
          onClick={() => setTab('dialogue')}
        >
          {tr('Реплики')}{dialogue.cues.length ? ' · ' + dialogue.cues.length : ''}
        </button>
      </nav>
      {tab === 'script' ? (
        <>
          <Field label={videoEdit ? tr('Что изменить в видео') : tr('Действие и движение камеры')}>
            <textarea
              value={scriptDraft ?? scene.script}
              placeholder={videoEdit
                ? tr('Замени внешность человека слева в тёмном свитере по референсу. Сохрани его движения, остальных людей, фон и ракурс камеры.')
                : tr('Кто в кадре, что происходит и как заканчивается сцена?')}
              onChange={(e) => setScript(e.target.value)}
            />
          </Field>
          <p className="note">{videoEdit
            ? tr('Укажите человека по положению в кадре и одежде. Назначьте его новый образ в «Референсах».')
            : p.workMode === 'photo-audio'
            ? tr('Описание используется для ключевых кадров. В режиме «Фото + аудио» движение задают кадры и запись речи.')
            : tr('Это указания для изображения и движения в видео. Слова персонажей запишите во вкладке «Реплики».')}</p>
        </>
      ) : (
        <div className="speech-editor">
          <div className="row-tools">
            <h3>
              {tr('Реплики сцены')}
              {dialogue.language && <small> · {languageName(dialogue.language)}{dialogue.engine && ' · ' + dialogue.engine}</small>}
            </h3>
            {source && dialogue.status !== 'no_audio' && (
              <Button
                icon={playing ? Square : Headphones}
                onClick={() => (playing ? audio.current?.pause() : void listen())}
              >
                {playing ? tr('Остановить') : tr('Послушать план')}
              </Button>
            )}
          </div>
          <p className="note">
            {tr('Здесь задаются слова персонажей и время от начала плана (')}{clock(scene.seconds)}{tr(' с).')}
            {manualOnly ? '' : tr(' По этим репликам можно подготовить озвучку для дорожки «Речь».')}
          </p>
          {!dialogue.cues.length && (
            <p className="note">
              {scene.dialogue || draft
                ? speechStatus[dialogue.status]
                : tr('Реплики ещё не добавлены.')}
            </p>
          )}
          {dialogue.cues.map((cue, i) => (
            <fieldset className="cue-card" key={i}>
              <legend>{tr('Реплика ')}{i + 1}</legend>
              <div className="cue-row">
                <Field label={tr('Начало, с')}>
                  <input
                    type="number"
                    min={0}
                    max={scene.seconds}
                    step="any"
                    required
                    value={cue.start}
                    onChange={(e) => editCue(i, { start: +e.target.value })}
                  />
                </Field>
                <Field label={tr('Конец, с')}>
                  <input
                    type="number"
                    min={0}
                    max={scene.seconds}
                    step="any"
                    required
                    value={cue.end}
                    onChange={(e) => editCue(i, { end: +e.target.value })}
                  />
                </Field>
                <Field label={tr('Содержание')}>
                  <select
                    value={cue.kind}
                    onChange={(e) => editCue(i, { kind: e.target.value as DialogueCue['kind'] })}
                  >
                    {Object.entries(cueKinds).map(([k, v]) => (
                      <option key={k} value={k}>
                        {v}
                      </option>
                    ))}
                  </select>
                </Field>
                <Field label={tr('Источник голоса')}>
                  <select
                    value={cue.speaker}
                    onChange={(e) =>
                      editCue(i, { speaker: e.target.value as DialogueCue['speaker'] })
                    }
                  >
                    {Object.entries(speakerLabels).map(([k, v]) => (
                      <option key={k} value={k}>
                        {v}
                      </option>
                    ))}
                  </select>
                </Field>
                <SpeechLanguage
                  cue
                  value={cue.language || ''}
                  onChange={(language) => editCue(i, { language })}
                />
                {cue.kind === 'speech' && p.visuals.some((v) => v.kind === 'Персонаж') && (
                  <Field label={tr('Персонаж')}>
                    <select value={cue.character || ''} onChange={(e) => editCue(i, { character: e.target.value })}>
                      <option value="">{tr('Подобрать автоматически')}</option>
                      {p.visuals.filter((v) => v.kind === 'Персонаж').map((v) => <option key={v.id} value={v.id}>{v.name}</option>)}
                    </select>
                  </Field>
                )}
              </div>
              {cue.kind !== 'vocal' && (
                <Field
                  label={
                    cue.kind === 'uncertain'
                      ? tr('Предположительный текст')
                      : tr('Текст реплики')
                  }
                >
                  <textarea
                    rows={2}
                    value={cue.text}
                    onChange={(e) => editCue(i, { text: e.target.value })}
                  />
                </Field>
              )}
              {cue.kind === 'uncertain' && cue.alternative && (
                <p className="note">{tr('Вариант ReazonSpeech · ')}{cue.alternative}</p>
              )}
              <div className="cue-tools">
                {source && (
                  <Button icon={Headphones} onClick={() => void listen(cue.start, cue.end)}>
                    {tr('Послушать отрезок')}
                  </Button>
                )}
                {cue.kind === 'uncertain' && cue.text.trim() && (
                  <Button icon={Check} onClick={() => editCue(i, { kind: 'speech' })}>
                    {tr('Подтвердить текст')}
                  </Button>
                )}
                <IconButton
                  icon={Trash2}
                  label={tr('Удалить реплику ') + (i + 1)}
                  onClick={() => update(dialogue.cues.filter((_, j) => j !== i))}
                />
              </div>
            </fieldset>
          ))}
          {!manualOnly && scene.source?.url.startsWith('srv:') && !scene.dialogue?.edited && !draft && (
            <SpeechLanguage value={mode} onChange={setMode} />
          )}
          <div className="row-tools">
            <Button
              icon={Plus}
              onClick={() => {
                const last = dialogue.cues.at(-1)?.end || 0
                update([
                  ...dialogue.cues,
                  {
                    start: last < scene.seconds ? last : 0,
                    end: scene.seconds,
                    text: '',
                    kind: 'speech',
                    speaker: 'unknown',
                  },
                ])
              }}
            >
              {tr('Добавить реплику')}
            </Button>
            {!manualOnly && dialogue.cues.some((cue) => cue.kind === 'speech' && cue.text.trim()) && (
              <Button icon={Mic} onClick={async () => {
                if (await saveDraft()) open({ kind: 'generateAudio', audioLane: 'voice', speechSource: 'dialogue' })
              }}>
                {tr('Подготовить озвучку')}
              </Button>
            )}
            {!manualOnly && scene.source?.url.startsWith('srv:') && !scene.dialogue?.edited && !draft && (
              <Button
                icon={Mic}
                disabled={busy || recognizing || catalog.value?.analysis.speech === false}
                onClick={() => void recognize()}
              >
                {busy || recognizing ? tr('Распознаём речь…') : tr('Распознать речь исходника')}
              </Button>
            )}
          </div>
          {speechJob?.status === 'error' && <p className="error">{systemMessage(speechJob.error)}</p>}
        </div>
      )}
      {source && (
        <audio
          ref={audio}
          src={source}
          preload="metadata"
          onPlay={() => setPlaying(true)}
          onPause={() => setPlaying(false)}
          onEnded={() => setPlaying(false)}
          onTimeUpdate={() => {
            if (
              audio.current &&
              !audio.current.paused &&
              audio.current.currentTime >= stopAt.current
            )
              audio.current.pause()
          }}
        />
      )}
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      <div className="actions">
        <Button
          icon={Clapperboard}
          onClick={async () => {
            if (await saveDraft()) open({ kind: 'scene' })
          }}
        >
          {tr('Параметры сцены')}
        </Button>
        <Button primary icon={Check} type="submit">
          {tr('Сохранить')}
        </Button>
      </div>
    </form>
    {confirmClose && <Dialog title={tr('Сохранить изменения сценария?')} close={() => setConfirmClose(false)}>
      <p>{tr('В описании сцены или репликах есть несохранённые изменения.')}</p>
      <div className="actions">
        <Button autoFocus onClick={() => setConfirmClose(false)}>{tr('Продолжить редактирование')}</Button>
        <Button onClick={leave}>{tr('Закрыть без сохранения')}</Button>
        <Button primary onClick={async () => {
          if (await saveDraft()) { leave(); toast(tr('Сценарий сохранён')) }
          else setConfirmClose(false)
        }}>{tr('Сохранить и закрыть')}</Button>
      </div>
    </Dialog>}
    </Dialog>
  )
}
