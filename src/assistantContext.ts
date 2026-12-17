import type { Project } from './model'
import type { PanelName } from './session'

export type AssistantCard =
  | { kind: 'block' | 'scene' | 'visual' | 'voice'; id: string; title: string }
  | { kind: 'look'; id: string; visualId: string; title: string }

export type AssistantPage = { kind: PanelName | 'editor'; title: string }

export type AssistantViewContext = {
  page: AssistantPage
  dialog?: AssistantPage
  card?: AssistantCard
}

// Display labels change with the UI. Supply stable context to the assistant in every language.
export function productionContext(view: AssistantViewContext): AssistantViewContext {
  const page = ({ kind }: AssistantPage) => ({ kind, title: kind.replace(/([A-Z])/g, ' $1').toLowerCase() })
  let card = view.card
  if (card?.kind === 'block') {
    const groups: Record<string, string> = { Персонаж: 'Characters', Фон: 'Locations', Реквизит: 'Props' }
    card = { ...card, title: groups[card.id] ?? card.id.replaceAll('-', ' ') }
  } else if (card?.kind === 'voice') {
    card = { ...card, title: card.title.replace(/ · Голос$/, ' · Voice') }
  }
  return { page: page(view.page), dialog: view.dialog && page(view.dialog), card }
}

export function sameAssistantCard(first: AssistantCard | undefined, second: AssistantCard) {
  return first?.kind === second.kind && first.id === second.id &&
    (first.kind !== 'look' || second.kind !== 'look' || first.visualId === second.visualId)
}

export function currentAssistantCard(project: Project, card?: AssistantCard): AssistantCard | undefined {
  if (!card || card.kind === 'block') return card
  if (card.kind === 'scene') {
    const scene = project.scenes.find((item) => item.id === card.id)
    return scene && { ...card, title: scene.name }
  }
  const visual = project.visuals.find((item) => item.id === (card.kind === 'look' ? card.visualId : card.id))
  if (!visual) return
  if (card.kind === 'look') {
    const look = visual.looks.find((item) => item.id === card.id)
    return look && { ...card, title: `${visual.name} · ${look.name}` }
  }
  return { ...card, title: card.kind === 'voice' ? `${visual.name} · Голос` : visual.name }
}

export function assistantCardProps(card: AssistantCard, active: AssistantCard | undefined,
  select: (card: AssistantCard) => void) {
  return {
    'data-assistant-card-selected': sameAssistantCard(active, card) || undefined,
    onClickCapture: () => select(card),
  }
}
