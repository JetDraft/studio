import { locale, localized, tr } from '../i18n.ts'
import { useMemo, useRef, useState } from 'react'
import { AudioLines, Check, Download, Mic, RotateCw, SlidersHorizontal, Sparkles, Trash2 } from 'lucide-react'
import { api, notifyWorkspace } from '../api'
import { AudioPreview } from '../components/AudioPreview'
import { GenerationStatus } from '../components/GenerationStatus'
import { Button, Empty, Glyph, IconButton } from '../components/UI'
import { retryableAudioJobs, sceneAudioJob } from '../generationActivity'
import { audioLanes, audioLaneMuted, audioLaneNames, previewTake, sceneSoundLayers, secondsText, spans, type AudioLane, type Job, type Scene } from '../model'
import { useStudio } from '../session'
import { downloadMedia, useMedia } from '../storage'
import { sceneAudioUrl } from './Playback'
import { SceneVoiceLines } from './Voiceover'
import { FilmMusicMixer, SceneAudioMixer } from './AudioMix'

const titles = localized({ voice: 'Речь', ambience: 'Атмосфера', music: 'Музыка' })
type Role = keyof typeof titles
type Version = { role: Role; asset: string; id: string; label: string; seconds: number; job?: Job }

function versionsFor(jobs: Job[], projectId: string, scene: Scene) {
  const count = { voice: 0, ambience: 0, music: 0 }
  const versions: Version[] = []
  for (const job of jobs.toReversed()) {
    if (job.projectId !== projectId || job.sceneId !== scene.id || (!job.output && !job.audioVersionDeletedAt) ||
        (job.kind !== 'voiceover' && job.kind !== 'audio') || (job.status !== 'done' && job.status !== 'stale')) continue
    const role = job.kind === 'voiceover' ? 'voice' : job.spec.audioRole === 'music' ? 'music' : 'ambience'
    const number = ++count[role]
    if (!job.output || job.audioVersionDeletedAt) continue
    const label = titles[role] + tr(' · версия ') + number
    versions.push({ role, asset: job.output, id: job.id, label, seconds: job.duration ?? job.spec.seconds, job })
  }
  versions.reverse()
  for (const role of ['music', 'ambience', 'voice'] as const) {
    const layer = scene.mix[role]
    if (layer.url && !versions.some((version) => version.role === role && version.asset === layer.url)) {
      const seconds = role === 'voice' && scene.voiceover?.track === layer.url ? scene.voiceover.seconds : scene.seconds
      versions.unshift({ role, asset: layer.url, id: role + ':' + layer.url, label: layer.name || titles[role] + tr(' в монтаже'), seconds })
    }
  }
  return versions
}

export function ReadyAudio({ scene, lane }: { scene: Scene; lane?: AudioLane }) {
  const { p, w, open, catalog, panel, audioAttempts, retryAudio, isSubmitting, manualOnly, refresh, toast, selectAudioVersion } = useStudio()
  const [previewId, setPreviewId] = useState(panel?.jobId || '')
  const [removeId, setRemoveId] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const savingRef = useRef(false)
  const versions = useMemo(() => lane === 'music' || lane === 'model' ? [] : versionsFor(w.jobs, p.id, scene).filter((v) =>
    !lane || (v.role === 'voice') === (lane === 'voice')), [w.jobs, p.id, scene, lane])
  const mounted = versions.find((version) => scene.mix[version.role].url === version.asset)
  const selected = versions.find((version) => version.id === previewId) || (lane === 'voice' ? mounted || versions[0] : undefined)
  const removing = versions.find((version) => version.id === removeId)
  const selectionInCut = selected && scene.mix[selected.role].url === selected.asset
  const audition = selected && (!selectionInCut || previewId === selected.id) ? selected : undefined
  const take = previewTake(scene)
  const length = take?.duration ?? Math.max(scene.seconds, scene.voiceover?.track === scene.mix.voice.url ? scene.voiceover.seconds : 0)
  const names = lane ? [lane] : audioLanes
  const musicStart = p.musicBed ? spans(p.scenes, 'result').slice(0, p.scenes.indexOf(scene))
    .reduce((frames, cut) => frames + Math.max(1, Math.round(cut.length * 24)), 0) / 24 : 0
  const layers = names.flatMap((name) => {
    const muted = !lane && audioLaneMuted(p.audioMuted, name)
    return sceneSoundLayers(scene, length, p.audioMuted?.source, name, p.musicBed, musicStart)
      .map((l) => muted ? { ...l, gain: 0 } : l)
  })
  const muted = names.every((name) => audioLaneMuted(p.audioMuted, name))
  const selectedUrl = useMedia(audition?.asset)
  const mixUrl = sceneAudioUrl(p.id, scene.id, 'result', undefined, lane) + '&v=' + (p.updatedAt || 0)
  const url = audition ? selectedUrl : layers.length ? mixUrl : ''
  const laneLabel = lane ? audioLaneNames[lane] : tr('Микс сцены')
  const label = audition?.label || laneLabel
  const attempts = audioAttempts.get(scene.id)
  const job = lane === 'model' ? undefined : sceneAudioJob(attempts, scene.revision, lane)
  const retryable = lane !== 'model' && catalog.value?.canRetryAudio && retryableAudioJobs(attempts, scene.revision, lane).length > 0

  function preview(id: string) {
    setPreviewId(id)
    setError('')
  }

  async function changeVersion(version: Version, deleting = false) {
    if (savingRef.current) return
    savingRef.current = true
    setSaving(true)
    setError('')
    try {
      const previous = scene.mix[version.role].url
      if (deleting) {
        await api('v1/actions/delete_audio_version', {
          projectId: p.id, sceneId: scene.id, revision: scene.revision, ...(version.job ? { jobId: version.id } : { role: version.role }), previous: version.job ? previous : version.asset,
        })
        notifyWorkspace()
        await refresh()
      } else await selectAudioVersion(scene, version.id, previous)
      setRemoveId('')
      if (!deleting || previewId === version.id) preview('')
      toast(deleting ? tr('Версия аудио удалена') : version.label + tr(' в монтаже'))
    } catch (e) {
      setError((e as Error).message)
      await refresh()
    } finally {
      savingRef.current = false
      setSaving(false)
    }
  }

  return <div className="take-review ready-audio">
    <div className="take-review-scroll">
      {lane === 'music' && <FilmMusicMixer />}
      {job && <GenerationStatus job={job} />}
      {retryable && <div className="row-tools">
        <Button icon={RotateCw} disabled={isSubmitting(scene.id, 'audio')} onClick={() => void retryAudio(scene, lane)}>
          {tr('Повторить аудиозадание')}
        </Button>
      </div>}
      {layers.length || selected ? <AudioPreview label={label} url={url}
        layers={audition ? [{ asset: audition.asset, offset: 0, length: audition.seconds, gain: 1 }] : layers}
        muted={!audition && !lane && muted}
        actions={audition && <Button icon={AudioLines} onClick={() => preview('')}>{laneLabel}</Button>}>
        {!audition && lane && muted && <p className="note">{tr('Дорожка выключена в общем миксе.')}</p>}
      </AudioPreview> : lane !== 'music' && <Empty title={tr('Пока нет готового аудио')} />}
      {lane === 'voice' && <div className="row-tools"><Button icon={SlidersHorizontal} onClick={() => open({ kind: 'mixTracks', audioLane: lane })}>{tr('Сведение дорожек')}</Button></div>}
      {names.map((name) => <SceneAudioMixer key={name} scene={scene} lane={name} />)}
      {!!versions.length && <>
        <div className="take-heading">
          <h3>{tr('Версии аудио ')}<small>{versions.length}</small></h3>
          {selected?.job && <span>{selected.job.spec.model.replace('elevenlabs/sound-effects/v3', 'ElevenLabs SFX v3')}
            {' · ' + new Date(selected.job.finishedAt ?? selected.job.time).toLocaleString(locale, {
              day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit',
            })}</span>}
        </div>
        <div className="take-strip" role="group" aria-label={tr('Версии аудио')}>
          {versions.map((version) => {
            const active = scene.mix[version.role].url === version.asset
            const highlighted = selected?.id === version.id
            return <div key={version.id} className={'take-card' + (highlighted ? ' selected' : '')}>
              <button type="button" className="take-choice" aria-pressed={highlighted} onClick={() => preview(version.id)}>
                <span className="take-thumb audio-thumb">
                  <Glyph icon={version.role === 'voice' ? Mic : AudioLines} size={23} />
                  {active && <span className="take-mounted">{tr('В монтаже')}</span>}
                  <small>{secondsText(version.seconds)}</small>
                </span>
                <span className="take-label">
                  {highlighted && <Glyph icon={Check} size={13} />}
                  {version.label}
                </span>
              </button>
              <IconButton icon={Trash2} label={tr('Удалить «') + version.label + '»'} className="take-remove"
                disabled={saving} onClick={() => { setRemoveId(version.id); setError('') }} />
            </div>
          })}
        </div>
      </>}
      {(!lane || lane === 'voice') && (!selected || selectionInCut && selected.role === 'voice') &&
        <SceneVoiceLines key={scene.mix.voice.url} scene={scene} />}
    </div>
    {error && <p className="take-error error" role="alert">{error}</p>}
    {removing ? <div className="take-actions take-confirm" role="group" aria-label={tr('Удаление версии аудио')}>
      <span>{tr('Удалить «')}{removing.label}»?{scene.mix[removing.role].url === removing.asset && tr(' Дорожка будет снята с монтажа.')}</span>
      <Button disabled={saving} onClick={() => setRemoveId('')}>{tr('Отмена')}</Button>
      <Button className="danger" icon={Trash2} disabled={saving} onClick={() => void changeVersion(removing, true)}>{tr('Удалить')}</Button>
    </div> : <div className="take-actions">
      {lane !== 'music' && lane !== 'voice' && <Button icon={SlidersHorizontal} onClick={() => open({ kind: 'mixTracks', audioLane: lane })}>{tr('Сведение дорожек')}</Button>}
      {!manualOnly && lane !== 'music' && lane !== 'model' && <Button primary icon={Sparkles} className="take-generate"
        onClick={() => open({ kind: 'generateAudio', audioLane: lane })}>{tr('Сгенерировать')}</Button>}
      {audition ? <Button icon={Download} disabled={!url} onClick={() => void downloadMedia(audition.asset, scene.name + ' · ' + label)
        .catch(() => setError(tr('Не удалось скачать аудио.')))}>{tr('Скачать аудио')}</Button> : url &&
        <a className="btn" href={url} download={scene.name + ' · ' + laneLabel + '.m4a'}><Download size={17} />{tr(' Скачать аудио')}</a>}
      {selected && <Button primary icon={Check} disabled={saving || selectionInCut || !selected.job}
        onClick={() => void changeVersion(selected)}>{selectionInCut ? tr('В монтаже') : tr('В монтаж')}</Button>}
    </div>}
  </div>
}
