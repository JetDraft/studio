import { tr } from '../i18n.ts'
import { useLayoutEffect, useRef, useState } from 'react'
import { Check, Columns2, Download, Lock, LockOpen, Sparkles, Trash2 } from 'lucide-react'
import { GenerationStatus } from '../components/GenerationStatus'
import { Button, Empty, Glyph, IconButton, Picture } from '../components/UI'
import { jobErrorMessage } from '../generationActivity'
import {
  previewTake,
  removeTake,
  secondsText,
  takeVersion,
  updateScene,
  audioLaneMuted,
  usesSceneMix,
  type Scene,
  type Take,
} from '../model'
import { useStudio } from '../session'
import { downloadMedia, useMedia } from '../storage'
import { workHasAudio } from '../model'
import { VoiceSync } from './Voiceover'
import { findVideoModel } from '../videoGeneration'

function TakeStrip({
  scene,
  preview,
  select,
  askRemove,
}: {
  scene: Scene
  preview: Take
  select: (id: string) => void
  askRemove: (id: string) => void
}) {
  const rail = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => {
    const el = rail.current
    const card = el?.querySelector<HTMLElement>('.take-card.selected')
    if (!el || !card) return
    const reveal = () => {
      if (!el.clientWidth) return
      const left = card.offsetLeft
      if (left < el.scrollLeft) el.scrollLeft = left
      else if (left + card.offsetWidth > el.scrollLeft + el.clientWidth)
        el.scrollLeft = left + card.offsetWidth - el.clientWidth
    }
    reveal()
    const resize = new ResizeObserver(reveal)
    resize.observe(el)
    return () => resize.disconnect()
  }, [preview.id, scene.takes.length])
  return (
    <div className="take-strip" role="group" aria-label={tr('Версии сцены')} ref={rail}>
      {scene.takes.map((take, i) => {
        const selected = take.id === preview.id
        const mounted = take.id === scene.takeId
        const version = take.version ?? i + 1
        const label = tr('Версия ') + version
        return (
          <div className={'take-card' + (selected ? ' selected' : '')} key={take.id}>
            <button
              className="take-choice"
              aria-pressed={selected}
              aria-label={
                label + ' · ' + secondsText(take.duration) + (mounted ? tr(' · в монтаже') : '')
              }
              onClick={() => select(take.id)}
              onKeyDown={(e) => {
                const positions: Record<string, number> = {
                  ArrowLeft: i - 1,
                  ArrowRight: i + 1,
                  Home: 0,
                  End: scene.takes.length - 1,
                }
                const index = positions[e.key]
                if (index === undefined) return
                e.preventDefault()
                const next = Math.min(scene.takes.length - 1, Math.max(0, index))
                select(scene.takes[next].id)
                rail.current
                  ?.querySelectorAll<HTMLButtonElement>('.take-choice')
                  [next]?.focus({ preventScroll: true })
              }}
            >
              <span className="take-thumb">
                <Picture asset={take.poster} loading="lazy" />
                {mounted && <span className="take-mounted">{tr('В монтаже')}</span>}
                <small>{secondsText(take.duration)}</small>
              </span>
              <span className="take-label">
                {selected && <Glyph icon={Check} size={13} />}
                {label}
              </span>
            </button>
            <IconButton
              icon={Trash2}
              label={tr('Удалить версию ') + version}
              disabled={!!(scene.takeLocked && mounted)}
              className="take-remove"
              onClick={() => askRemove(take.id)}
            />
          </div>
        )
      })}
    </div>
  )
}

export function ReadyClip() {
  const {
    p,
    s,
    changeProject,
    changeScene,
    jump,
    close,
    toast,
    open,
    isSubmitting,
    generationJobs,
    panel,
    w,
    catalog,
    manualOnly,
  } = useStudio()
  const position = useRef({ time: panel?.frameAt ?? 0, play: false })
  const videoRef = useRef<HTMLVideoElement>(null)
  const [previewId, setPreviewId] = useState<string>()
  const [removeId, setRemoveId] = useState<string>()
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const take =
    s &&
    (s.takes.find((t) => t.id === (previewId || panel?.jobId)) || previewTake(s))
  const src = useMedia(take?.url),
    poster = useMedia(take?.poster)
  const job = s && generationJobs.get(s.id)?.video
  const previous = panel?.jobId && w.jobs.find((j) => j.id === panel.jobId)
  const failure = !job && previous && previous.error && <p className="error">{jobErrorMessage(previous)}</p>
  if (!s || !take)
    return job ? (
      <GenerationStatus job={job} />
    ) : (
      <Empty title={tr('Пока нет готового клипа')}>
        {failure}
        {!manualOnly && <Button icon={Sparkles} onClick={() => open({ kind: 'generate' })}>
          {tr('Подготовить генерацию')}
        </Button>}
      </Empty>
    )
  const removing = s.takes.find((t) => t.id === removeId)
  const label = tr('Версия ') + takeVersion(s, take)
  const model = findVideoModel(catalog.value?.catalog.video || [], take.model)
  const mixedUrl = p.finish || p.musicBed || usesSceneMix(s, take) ? '/api/projects/' + encodeURIComponent(p.id) + '/scenes/' + encodeURIComponent(s.id) +
    '/preview-film?takeId=' + encodeURIComponent(take.id) + '&v=' + (p.updatedAt || 0) : undefined
  async function apply(scene: Scene, choice: Take, approvePilot = false) {
    setSaving(true)
    try {
      await changeProject(
        (project) => {
          const current = project.scenes.find((v) => v.id === scene.id)
          if (!current?.takes.some((t) => t.id === choice.id))
            throw Error(tr('Эту версию уже удалили. Выберите другую.'))
          if (approvePilot && current.revision !== choice.reshootRevision)
            throw Error(tr('Входы изменились. Сгенерируйте и проверьте актуальную пробу.'))
          const next = updateScene(project, scene.id, { takeId: choice.id, previewTakeId: undefined }, false)
          return approvePilot && project.reshoot && choice.reshootResolution
            ? { ...next, reshoot: { approvedTakeId: choice.id } } : next
        },
        approvePilot ? 'Утверждён пробный дубль' : 'Выбрана версия видео',
        scene.name + ' · ' + label,
      )
      jump(scene.id, Math.min(1, position.current.time / choice.duration), 'result')
      close()
      toast(approvePilot ? tr('Пробный дубль утверждён') : label + tr(' в монтаже'))
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setSaving(false)
    }
  }
  async function remove(scene: Scene, choice: Take) {
    setSaving(true)
    try {
      await changeProject(
        (project) => removeTake(project, scene.id, choice.id),
        'Удалена версия видео',
        scene.name + tr(' · Версия ') + takeVersion(scene, choice),
      )
      setRemoveId(undefined)
      toast(tr('Версия удалена из сцены'))
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setSaving(false)
    }
  }
  return (
    <div className="take-review">
      <div className="take-review-scroll">
        {job && <GenerationStatus job={job} />}
        {failure}
        {take.id === s.previewTakeId && take.id !== s.takeId && (
          <p className="note">{take.syncedVoice
            ? tr('Нажмите «В монтаж», чтобы использовать синхронизированный дубль в фильме.')
            : tr('Сценарий или входы сцены изменились во время генерации. Нажмите «В монтаж», чтобы использовать этот дубль.')}</p>
        )}
        <div className="full-media take-player">
          <video
            ref={videoRef}
            key={mixedUrl || take.id}
            src={mixedUrl || src || undefined}
            poster={poster || undefined}
            aria-label={s.name + ' · ' + label}
            controls
            muted={!mixedUrl && audioLaneMuted(p.audioMuted, 'model')}
            playsInline
            preload="metadata"
            onLoadedMetadata={(e) => {
              const at = Math.max(0, Math.min(position.current.time, take.duration - 1/24))
              e.currentTarget.currentTime = mixedUrl ? at : take.start + at
              if (position.current.play) void e.currentTarget.play().catch(() => {})
            }}
            onTimeUpdate={({ currentTarget: video }) => {
              position.current.time = Math.max(0, video.currentTime - (mixedUrl ? 0 : take.start))
              if (mixedUrl) return
              const end = take.start + take.duration
              if (video.currentTime < take.start - 0.02) video.currentTime = take.start
              if (end < video.duration - 0.002 && video.currentTime >= end) {
                video.pause()
                video.currentTime = take.start
              }
            }}
          />
        </div>
        <div className="chips take-review-tools">
          <Button icon={Columns2} onClick={() => open({kind: 'review', jobId: take.id, frameAt: Math.max(0,(videoRef.current?.currentTime ?? 0) - (mixedUrl ? 0 : take.start))})}>
            {tr('Сравнить и поправить')}
          </Button>
          {s.takeId && <Button icon={s.takeLocked ? Lock : LockOpen} onClick={() =>
            void changeScene(s.id, { takeLocked: !s.takeLocked, previewTakeId: undefined }, s.takeLocked ? 'Снято утверждение' : tr('Утверждён дубль'), false)}>
            {s.takeLocked ? tr('Снять утверждение') : tr('Утвердить дубль в монтаже')}
          </Button>}
          {take.review && <small>{tr('Мест для проверки · ')}{take.review.points.length}</small>}
        </div>
        <div className="take-heading">
          <h3>
            {tr('Версии сцены ')}<small>{s.takes.length}</small>
          </h3>
          <span>
            {model?.label.split(' · ')[0] || take.model} · {secondsText(take.duration)}
            {take.parentVersion && tr(' · из версии ') + take.parentVersion}
          </span>
        </div>
        <TakeStrip
          scene={s}
          preview={take}
          select={(id) => {
            const video = videoRef.current
            if (video) position.current = { time: Math.max(0, video.currentTime - (mixedUrl ? 0 : take.start)), play: !video.paused }
            setPreviewId(id)
            setRemoveId(undefined)
            setError('')
          }}
          askRemove={(id) => {
            setRemoveId(id)
            setError('')
          }}
        />
        {!manualOnly && workHasAudio(p.workMode) && <VoiceSync scene={s} take={take} />}
      </div>
      {error && (
        <p className="take-error error" role="alert">
          {error}
        </p>
      )}
      {removing ? (
        <div className="take-actions take-confirm" role="group" aria-label={tr('Удаление версии')}>
          <span>
            {tr('Удалить версию ')}{takeVersion(s, removing)}{tr(' из сцены?')}
            {removing.id === s.takeId && tr(' Её клип будет снят с монтажа.')}
          </span>
          <Button disabled={saving} onClick={() => setRemoveId(undefined)}>
            {tr('Отмена')}
          </Button>
          <Button
            className="danger"
            icon={Trash2}
            disabled={saving}
            onClick={() => void remove(s, removing)}
          >
            {tr('Удалить')}
          </Button>
        </div>
      ) : (
        <div className="take-actions">
          {!manualOnly && <Button
            primary
            className="take-generate"
            icon={Sparkles}
            disabled={!!job || isSubmitting(s.id, 'video') || saving}
            title={tr('Выбрать модель и параметры новой версии')}
            onClick={() => open({ kind: 'generate' })}
          >
            {tr('Сгенерировать')}
          </Button>}
          {mixedUrl ? <a className="btn" href={mixedUrl} download={s.name + ' · ' + label + '.mp4'}>
            <Download size={17} />{tr(' Скачать клип')}
          </a> : <Button
            icon={Download}
            onClick={() =>
              void downloadMedia(take.url, s.name + ' · ' + label).catch(() =>
                setError(tr('Не удалось скачать клип.')),
              )
            }
          >
            {tr('Скачать клип')}
          </Button>}
          <Button primary icon={Check} disabled={saving || (!!s.takeLocked && take.id !== s.takeId) || (take.id === s.takeId && !s.previewTakeId)} onClick={() => void apply(s, take)}>
            {take.id !== s.takeId ? tr('В монтаж') : s.previewTakeId ? tr('Вернуться к выбранному дублю') : tr('В монтаже')}
          </Button>
          {p.reshoot && take.reshootResolution && take.reshootRevision === s.revision && p.reshoot.approvedTakeId !== take.id &&
            <Button icon={Check} disabled={saving || (!!s.takeLocked && take.id !== s.takeId)} onClick={() => void apply(s, take, true)}>{tr('Утвердить пробный дубль')}</Button>}
        </div>
      )}
    </div>
  )
}
