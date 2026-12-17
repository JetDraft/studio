import { tr } from '../i18n.ts'
import { useCallback, useEffect } from 'react'
import { Redo2, Undo2 } from 'lucide-react'
import type { HistoryDirection } from '../projectHistory'
import type { ProjectHistory } from '../useProjectHistory'
import { IconButton } from './UI'

export function HistoryToolbar({
  undo,
  redo,
  busy,
  replay,
  shortcuts,
  onError,
}: Pick<ProjectHistory, 'undo' | 'redo' | 'busy' | 'replay'> & {
  shortcuts: boolean
  onError: (error: string) => void
}) {
  const run = useCallback(
    (direction: HistoryDirection) => {
      void replay(direction).catch((error: Error) => onError(error.message))
    },
    [replay, onError],
  )

  useEffect(() => {
    if (!shortcuts) return
    const keydown = (event: KeyboardEvent) => {
      if (
        event.defaultPrevented ||
        event.isComposing ||
        event.altKey ||
        !(event.ctrlKey || event.metaKey) ||
        (event.target instanceof Element &&
          event.target.closest('input, textarea, select, [contenteditable]')) ||
        document.querySelector('dialog[open]')
      )
        return
      const z = event.code === 'KeyZ' || event.key.toLowerCase() === 'z'
      const y = event.code === 'KeyY' || event.key.toLowerCase() === 'y'
      const r = event.code === 'KeyR' || event.key.toLowerCase() === 'r'
      const browserRedo = r && event.ctrlKey && !!redo
      const direction =
        z && !event.shiftKey ? 'undo' : (event.shiftKey ? z : y || browserRedo) ? 'redo' : undefined
      if (!direction) return
      event.preventDefault()
      if (!event.repeat && !busy && (direction === 'undo' ? undo : redo)) run(direction)
    }
    window.addEventListener('keydown', keydown)
    return () => window.removeEventListener('keydown', keydown)
  }, [shortcuts, undo, redo, busy, run])

  return (
    <div className="edit-history" role="group" aria-label={tr('История монтажа')} aria-busy={busy}>
      <IconButton
        icon={Undo2}
        label={tr('Отменить правку')}
        disabled={busy || !undo}
        title={undo ? tr('Отменить ({0}) · Ctrl+Z', undo) : tr('Отменить · Ctrl+Z')}
        aria-keyshortcuts="Control+Z Meta+Z"
        onClick={() => run('undo')}
      />
      <IconButton
        icon={Redo2}
        label={tr('Повторить правку')}
        disabled={busy || !redo}
        title={
          redo
            ? tr('Повторить ({0}) · Ctrl+Shift+Z, Ctrl+Y или Ctrl+R', redo)
            : tr('Повторить · Ctrl+Shift+Z')
        }
        aria-keyshortcuts="Control+Shift+Z Control+Y Meta+Shift+Z Control+R"
        onClick={() => run('redo')}
      />
    </div>
  )
}
