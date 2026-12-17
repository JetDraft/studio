import { localized } from './i18n.ts'
import type { CSSProperties } from 'react'
import type { Project } from './model.ts'

export const transitionNames = localized({
  cut: 'Без эффекта',
  fade: 'Плавное растворение',
  fadeblack: 'Через чёрный',
  fadewhite: 'Через белый',
  wipeleft: 'Шторка влево',
  wiperight: 'Шторка вправо',
  wipeup: 'Шторка вверх',
  wipedown: 'Шторка вниз',
  slideleft: 'Сдвиг влево',
  slideright: 'Сдвиг вправо',
  slideup: 'Сдвиг вверх',
})
export type TransitionKind = keyof typeof transitionNames
export type Transition = { type: TransitionKind; frames: number }
export type SceneEdge = 'start' | 'end'
export type TransitionTarget = { sceneId: string; edge: SceneEdge }
export const noTransition: Transition = { type: 'cut', frames: 12 }

export function validTransition(value: unknown) {
  if (value === undefined) return true
  if (!value || typeof value !== 'object') return false
  const { type, frames } = value as Partial<Transition>
  return typeof type === 'string' && Object.hasOwn(transitionNames, type) &&
    typeof frames === 'number' && Number.isInteger(frames) && frames >= 1 && frames <= 48
}
export function sceneTransitions(p: Project, index: number) {
  const scene = p.scenes[index]
  const next = p.scenes[index + 1]
  return {
    entry: scene.transitionStart ?? (index === 0 ? p.introTransition : scene.transitionIn),
    exit: scene.transitionEnd ?? (next ? undefined : p.outroTransition),
    inheritStart: !!p.fadeCuts && index > 0,
    inheritEnd: !!p.fadeCuts && !!next && !next.transitionIn,
  }
}
export function sceneEffects(p: Project, index: number, count: number) {
  const { entry, exit, inheritStart, inheritEnd } = sceneTransitions(p, index)
  const legacy = Math.max(0, Math.min(3, Math.floor((count - 1) / 2)))
  const legacyIn = !entry && inheritStart ? legacy : 0
  const legacyOut = !exit && inheritEnd ? legacy : 0
  const incoming = entry && entry.type !== 'cut' ? entry.frames : legacyIn
  const outgoing = exit && exit.type !== 'cut' ? exit.frames : legacyOut
  const budget = Math.max(0, count - 1)
  const start = incoming + outgoing > budget ? Math.round(budget * incoming / (incoming + outgoing)) : incoming
  const end = Math.min(budget - start, outgoing)
  return { entry, exit, start, end, legacyIn, legacyOut }
}

export function transitionLayers(type: TransitionKind, progress: number, sceneEdge = false) {
  const pct = 100 * Math.max(0, Math.min(1, progress))
  const from: CSSProperties = {}, to: CSSProperties = {}
  const background = type === 'fadewhite' ? 'white' : 'black'
  const colorFade = type === 'fadeblack' || type === 'fadewhite'
  if (type === 'fade' || (sceneEdge && colorFade)) to.opacity = pct / 100
  if (colorFade && !sceneEdge) {
    from.opacity = Math.max(0, 1 - pct / 50)
    to.opacity = Math.max(0, pct / 50 - 1)
  }
  if (type.startsWith('wipe')) {
    const rest = (100 - pct) + '%'
    const inset = { wipeleft: '0 0 0 ' + rest, wiperight: '0 ' + rest + ' 0 0',
      wipeup: rest + ' 0 0 0', wipedown: '0 0 ' + rest + ' 0' }
    to.clipPath = 'inset(' + inset[type as keyof typeof inset] + ')'
  }
  if (type.startsWith('slide')) {
    const axis = type === 'slideup' ? 'Y' : 'X'
    const sign = type === 'slideright' ? 1 : -1
    from.transform = 'translate' + axis + '(' + sign * pct + '%)'
    to.transform = 'translate' + axis + '(' + -sign * (100 - pct) + '%)'
  }
  return { from, to, background }
}
