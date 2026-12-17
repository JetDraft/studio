import { tr } from '../i18n.ts'
import {
  cloneElement,
  isValidElement,
  useEffect,
  useId,
  useRef,
  type MouseEvent,
  type ReactNode,
  type ComponentProps,
} from 'react'
import { X, Image as ImageIcon, type LucideIcon } from 'lucide-react'
import { useMedia } from '../storage'

export function Glyph({ icon: Icon, size = 17 }: { icon: LucideIcon; size?: number }) {
  return <Icon size={size} strokeWidth={1.7} aria-hidden="true" />
}
export function Button({
  icon: Icon,
  children,
  primary = false,
  className = '',
  ...props
}: ComponentProps<'button'> & { icon?: LucideIcon; primary?: boolean }) {
  return (
    <button type="button" className={'btn ' + (primary ? 'primary ' : '') + className} {...props}>
      {Icon && <Glyph icon={Icon} />} {children}
    </button>
  )
}
export function IconButton({
  icon,
  label,
  active = false,
  className = '',
  ...props
}: ComponentProps<'button'> & { icon: LucideIcon; label: string; active?: boolean }) {
  return (
    <button
      type="button"
      title={label}
      aria-label={label}
      className={'icon-btn ' + (active ? 'active ' : '') + className}
      {...props}
    >
      <Glyph icon={icon} />
    </button>
  )
}
export function Picture({
  asset,
  alt = '',
  className = '',
  ...props
}: { asset?: string; alt?: string; className?: string } & Omit<ComponentProps<'img'>, 'src'>) {
  const src = useMedia(asset)
  return src ? (
    <img className={className} src={src} alt={alt} draggable="false" {...props} />
  ) : (
    <span className={'no-image ' + className}>
      <Glyph icon={ImageIcon} />
    </span>
  )
}
function isDialogBackdrop({ target, currentTarget, clientX, clientY }: MouseEvent<HTMLDialogElement>) {
  if (target !== currentTarget) return false
  const { left, top, right, bottom } = currentTarget.getBoundingClientRect()
  return clientX < left || clientX > right || clientY < top || clientY > bottom
}

export function Dialog({
  title,
  sub,
  children,
  footer,
  close,
  wide = false,
  drawer = false,
  className = '',
  onPaste,
}: {
  title: string
  sub?: string
  children: ReactNode
  footer?: ReactNode
  close: () => void
  wide?: boolean
  drawer?: boolean
  className?: string
  onPaste?: ComponentProps<'dialog'>['onPaste']
}) {
  const ref = useRef<HTMLDialogElement>(null),
    id = useId()
  const pressedBackdrop = useRef(false)
  useEffect(() => {
    const dialog = ref.current!
    dialog.showModal()
    return () => dialog.close()
  }, [])
  return (
    <dialog
      ref={ref}
      className={'dialog ' + (wide ? 'wide ' : '') + (drawer ? 'drawer ' : '') + className}
      aria-labelledby={id}
      onPaste={onPaste && ((event) => {
        if (!event.defaultPrevented && event.target instanceof Element &&
            event.target.closest('dialog') === event.currentTarget) onPaste(event)
      })}
      onCancel={(e) => {
        if (e.target !== e.currentTarget) return
        e.preventDefault()
        close()
      }}
      onPointerDownCapture={(e) => {
        pressedBackdrop.current = e.isPrimary && e.button === 0 && isDialogBackdrop(e)
      }}
      onPointerCancelCapture={() => {
        pressedBackdrop.current = false
      }}
      onClick={(e) => {
        // A selection dragged out of the dialog can deliver its click to the dialog itself.
        const shouldClose = pressedBackdrop.current && isDialogBackdrop(e)
        pressedBackdrop.current = false
        if (shouldClose) close()
      }}
    >
      <header className="dialog-head">
        <div>
          <h2 id={id}>{title}</h2>
          {sub && <p>{sub}</p>}
        </div>
        <IconButton icon={X} label={tr('Закрыть')} onClick={close} />
      </header>
      <div className="dialog-body">{children}</div>
      {footer && <footer className="dialog-footer">{footer}</footer>}
    </dialog>
  )
}
export function Field({ label, children }: { label: string; children: ReactNode }) {
  const id = useId()
  return (
    <div className="field">
      <label htmlFor={id}>{label}</label>
      {isValidElement<{ id?: string }>(children) ? cloneElement(children, { id }) : children}
    </div>
  )
}
export function Empty({
  icon: Icon = ImageIcon,
  title,
  children,
}: {
  icon?: LucideIcon
  title: string
  children?: ReactNode
}) {
  return (
    <div className="empty">
      <Glyph icon={Icon} size={27} />
      <strong>{title}</strong>
      {children}
    </div>
  )
}
export function FilePick({
  accept,
  children,
  onPick,
  disabled = false,
}: {
  accept: string
  children: ReactNode
  onPick: (file: File) => void
  disabled?: boolean
}) {
  const r = useRef<HTMLInputElement>(null)
  return (
    <>
      <button className="btn" type="button" disabled={disabled} onClick={() => r.current?.click()}>
        {children}
      </button>
      <input
        ref={r}
        hidden
        type="file"
        accept={accept}
        onChange={(e) => {
          const f = e.target.files?.[0]
          if (f) onPick(f)
          e.target.value = ''
        }}
      />
    </>
  )
}
