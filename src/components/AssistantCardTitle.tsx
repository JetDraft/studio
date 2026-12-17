import { tr } from '../i18n.ts'
import type { ReactNode } from 'react'
import { sameAssistantCard, type AssistantCard } from '../assistantContext'
import { useStudio } from '../session'

export function AssistantCardTitle({ card, children }: { card: AssistantCard; children?: ReactNode }) {
  const { manualOnly, assistantCard, selectAssistantCard } = useStudio()
  if (manualOnly) return <>{children ?? (card.kind === 'block' ? tr(card.title) : card.title)}</>
  return <button type="button" className="assistant-card-title" aria-pressed={sameAssistantCard(assistantCard, card)}
    title={tr('Выбрать карточку для ИИ-помощника')} onClick={() => selectAssistantCard(card)}>
    {children ?? (card.kind === 'block' ? tr(card.title) : card.title)}
  </button>
}
