import { tr } from './i18n.ts'
import { activeTake, previewTake, type Project, type Scene, type Take } from './model.ts'

export const frameTime = (seconds: number) => Math.round(seconds * 24) / 24
export const localClock = (time: number) => {
  const rounded = Math.round(Math.abs(time) * 100)
  return (
    (time < 0 ? '−' : '') +
    String(Math.floor(rounded / 6000)).padStart(2, '0') +
    ':' +
    String(Math.floor(rounded / 100) % 60).padStart(2, '0') +
    ',' +
    String(rounded % 100).padStart(2, '0')
  )
}

export function sceneApi(project: Project, scene: Scene) {
  return 'projects/' + encodeURIComponent(project.id) + '/scenes/' + encodeURIComponent(scene.id)
}
export function filmUrl(p: Project, s: Scene, take: Take, context = false) {
  return (
    '/api/' +
    sceneApi(p, s) +
    (context ? '/review-window' : '/preview-film') +
    '?takeId=' +
    encodeURIComponent(take.id) +
    '&v=' +
    (p.updatedAt || 0)
  )
}

export function thumbnail(s: Scene) {
  return (
    activeTake(s)?.poster ||
    previewTake(s)?.poster ||
    s.keys.first.image ||
    s.source?.poster ||
    s.frames[0]?.image ||
    s.sketch ||
    s.middleKeys?.find((key) => key.image)?.image ||
    s.keys.last.image
  )
}
export function filmStatus(p: Project) {
  const mounted = p.scenes.filter(activeTake)
  const total = p.scenes.length
  const locked = mounted.filter((s) => s.takeLocked)
  const seconds = p.scenes.reduce(
    (sum, s) => sum + frameTime(activeTake(s)?.duration ?? s.seconds),
    0,
  )
  return {
    total,
    mounted: mounted.length,
    locked: locked.length,
    seconds,
    ready: total > 0 && mounted.length === total,
  }
}
export function pilotCandidate(p: Project) {
  const cast = p.visuals.filter((v) => v.kind === 'Персонаж')
  const candidates = p.scenes.filter((s) => !s.takeLocked && !activeTake(s))
  return candidates
    .map((scene) => {
      const reasons = []
      if (cast.filter((v) => scene.bindings[v.id]).length > 1) reasons.push(tr('несколько героев'))
      if (scene.dialogue?.cues.some((cue) => cue.kind === 'speech' && cue.speaker !== 'off'))
        reasons.push(tr('речь в кадре'))
      if (scene.direction?.at != null && scene.direction.sound)
        reasons.push(tr('совпадение жеста и звука'))
      if (scene.middleKeys?.length) reasons.push(tr('смена поз'))
      if (scene.seconds >= 10) reasons.push(tr('длинный план'))
      return { scene, reasons }
    })
    .filter((entry) => entry.reasons.length)
    .sort((a, b) => b.reasons.length - a.reasons.length)[0]
}

export function sceneFlags(s: Scene) {
  const take = activeTake(s)
  const items: string[] = []
  if (!take) items.push(s.takes.length ? tr('Выберите дубль') : tr('Нет видео'))
  if (take && s.previewTakeId && take.id !== s.previewTakeId)
    items.push(tr('В просмотре другая версия'))
  if (s.direction?.at != null && s.direction.at >= (take?.duration ?? s.seconds))
    items.push(tr('Акцент за границей плана'))
  if (
    s.dialogue?.cues.some(
      (cue) =>
        cue.end + (s.voiceShift ?? 0) > (take?.duration ?? s.seconds) + 1 / 24 ||
        cue.start + (s.voiceShift ?? 0) < 0,
    )
  )
    items.push(tr('Реплика выходит за границу плана'))
  if (s.dialogue?.cues.length && !s.mix.voice.url && !take?.hasAudio && !s.source?.hasAudio)
    items.push(tr('Проверьте наличие речи'))
  return items
}
export function reviewPrompt(p: Project, s: Scene, take: Take, time?: number) {
  return (
    'Review the edit of the film «' +
    p.name +
    '» (' +
    p.id +
    '), shot «' +
    s.name +
    '» (' +
    s.id +
    '), take ' +
    take.id +
    (time === undefined ? '' : ', focus at ' + time.toFixed(3) + ' s') +
    '. Use inspect_cut to compare this shot and adjacent cuts with the creative intent and opening and closing poses. Check who appears, eye lines, hands, wardrobe for this shot, facial expressions and motion. Open the assigned references with inspect_images when comparing them. For every visible mismatch give its timestamp and suggest an edit. Do not change anything or start generation.'
  )
}
