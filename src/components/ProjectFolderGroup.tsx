import { ChevronDown, FolderClosed, type LucideIcon } from 'lucide-react'
import { useState, type ReactNode } from 'react'
import { Glyph } from './UI'

export function ProjectFolderGroup({ name, rememberId, children, defaultOpen = true, icon = FolderClosed }: {
  name: string
  rememberId?: string
  children: ReactNode
  defaultOpen?: boolean
  icon?: LucideIcon
}) {
  const key = rememberId && 'kontrplan.project-folder.closed.v1.' + rememberId
  const [open, setOpen] = useState(() => {
    try { return key ? localStorage.getItem(key) !== '1' : defaultOpen }
    catch { return defaultOpen }
  })
  return (
    <details className="project-folder" open={open} onToggle={(event) => {
      const expanded = event.currentTarget.open
      if (open === expanded) return
      setOpen(expanded)
      if (key) try {
        if (expanded) localStorage.removeItem(key)
        else localStorage.setItem(key, '1')
      } catch {}
    }}>
      <summary>
        <Glyph icon={icon} />
        <strong>{name}</strong>
        <Glyph icon={ChevronDown} />
      </summary>
      {open && <div className="project-folder-content">{children}</div>}
    </details>
  )
}
