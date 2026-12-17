import { tr } from '../i18n.ts'
import { useEffect, useRef, useState, type PointerEvent } from 'react'
import {
  ArrowRight,
  Check,
  Circle,
  Download,
  Eraser,
  Expand,
  ImagePlus,
  Minus,
  Pencil,
  Redo2,
  Square,
  Trash2,
  Type,
  Undo2,
} from 'lucide-react'
import { captureCanvas, clipboardFiles } from '../ingest'
import { download, mediaBlob } from '../storage'
import { Button, Dialog, Field, FilePick, Glyph, IconButton } from './UI'

type Tool = 'pen' | 'eraser' | 'line' | 'arrow' | 'rect' | 'ellipse' | 'text'
type Pt = { x: number; y: number }
export function SketchPad({
  title,
  portrait = false,
  initial,
  base,
  onSave,
  cancel,
}: {
  title: string
  portrait?: boolean
  initial?: string
  base?: string
  onSave: (drawing: Blob) => Promise<void>
  cancel: () => void
}) {
  const canvas = useRef<HTMLCanvasElement>(null),
    wrap = useRef<HTMLDivElement>(null)
  const undo = useRef<ImageData[]>([]),
    redo = useRef<ImageData[]>([]),
    stroke = useRef<{ from: Pt; last: Pt; base: ImageData } | null>(null)
  const [loading, setLoading] = useState(!!initial)
  const [tool, setTool] = useState<Tool>('pen'),
    [color, setColor] = useState('#242a32'),
    [size, setSize] = useState(6),
    [text, setText] = useState(tr('Герой')),
    [, setRev] = useState(0),
    [busy, setBusy] = useState(false),
    [err, setErr] = useState('')
  const context = () => canvas.current!.getContext('2d', { willReadFrequently: true })!
  const w = portrait ? 540 : 960, h = portrait ? 960 : 540
  const snapshot = () => context().getImageData(0, 0, w, h)
  const remember = () => {
    undo.current.push(snapshot())
    if (undo.current.length > 18) undo.current.shift()
    redo.current = []
    setRev((x) => x + 1)
  }
  function stamp(image: CanvasImageSource, width: number, height: number) {
    const ctx = context(),
      scale = Math.min(w / width, h / height)
    ctx.drawImage(
      image,
      (w - width * scale) / 2,
      (h - height * scale) / 2,
      width * scale,
      height * scale,
    )
  }
  async function put(blob: Blob) {
    try {
      const bmp = await createImageBitmap(blob)
      if (canvas.current) {
        remember()
        stamp(bmp, bmp.width, bmp.height)
      }
      bmp.close()
    } catch {
      setErr(tr('Файл не удалось открыть как изображение.'))
    }
  }
  useEffect(() => {
    let mounted = true
    const ctx = context()
    ctx.fillStyle = '#fff'
    ctx.fillRect(0, 0, w, h)
    if (initial)
      void mediaBlob(initial)
        .then((b) => createImageBitmap(b))
        .then((b) => {
          if (mounted) {
            stamp(b, b.width, b.height)
            setLoading(false)
          }
          b.close()
        })
        .catch(() => {
          if (mounted) setErr(tr('Не удалось открыть сохранённый эскиз.'))
        })
    return () => {
      mounted = false
    }
  }, [initial, portrait])
  const point = (e: PointerEvent<HTMLCanvasElement>): Pt => {
    const r = e.currentTarget.getBoundingClientRect()
    return { x: ((e.clientX - r.left) / r.width) * w, y: ((e.clientY - r.top) / r.height) * h }
  }
  const line = (a: Pt, b: Pt) => {
    const ctx = context()
    ctx.beginPath()
    ctx.moveTo(a.x, a.y)
    ctx.lineTo(b.x, b.y)
    ctx.stroke()
  }
  function down(e: PointerEvent<HTMLCanvasElement>) {
    if (loading || busy || e.button !== 0 || stroke.current) return
    e.currentTarget.setPointerCapture(e.pointerId)
    const pt = point(e),
      ctx = context()
    remember()
    ctx.strokeStyle = tool === 'eraser' ? '#ffffff' : color
    ctx.fillStyle = ctx.strokeStyle
    ctx.lineWidth = size
    ctx.lineCap = 'round'
    ctx.lineJoin = 'round'
    if (tool === 'text') {
      ctx.font = '600 ' + Math.max(18, size * 4) + 'px sans-serif'
      ctx.fillText(text, pt.x, pt.y)
      return
    }
    stroke.current = { from: pt, last: pt, base: snapshot() }
    if (tool === 'pen' || tool === 'eraser') {
      ctx.beginPath()
      ctx.arc(pt.x, pt.y, size / 2, 0, Math.PI * 2)
      ctx.fill()
    }
  }
  function move(e: PointerEvent<HTMLCanvasElement>) {
    const st = stroke.current
    if (!st || !e.currentTarget.hasPointerCapture(e.pointerId)) return
    const to = point(e),
      from = st.from,
      ctx = context()
    if (tool === 'pen' || tool === 'eraser') {
      ctx.lineWidth = size * (e.pointerType === 'pen' && e.pressure ? 0.4 + e.pressure : 1)
      line(st.last, to)
      st.last = to
      return
    }
    ctx.putImageData(st.base, 0, 0)
    if (tool === 'rect') ctx.strokeRect(from.x, from.y, to.x - from.x, to.y - from.y)
    else if (tool === 'ellipse') {
      ctx.beginPath()
      ctx.ellipse(
        (to.x + from.x) / 2,
        (to.y + from.y) / 2,
        Math.abs(to.x - from.x) / 2,
        Math.abs(to.y - from.y) / 2,
        0,
        0,
        Math.PI * 2,
      )
      ctx.stroke()
    } else {
      line(from, to)
      if (tool === 'arrow') {
        const a = Math.atan2(to.y - from.y, to.x - from.x)
        for (const delta of [-0.55, 0.55])
          line(to, {
            x: to.x - Math.cos(a + delta) * (12 + size),
            y: to.y - Math.sin(a + delta) * (12 + size),
          })
      }
    }
  }
  function history(back: boolean) {
    const from = back ? undo : redo,
      to = back ? redo : undo
    const image = from.current.pop()
    if (!image) return
    to.current.push(snapshot())
    context().putImageData(image, 0, 0)
    setRev((r) => r + 1)
  }
  async function save() {
    if (loading || busy) return
    setBusy(true)
    try {
      await onSave(await captureCanvas(canvas.current!))
    } catch (e) {
      setErr((e as Error).message || tr('Не удалось сохранить эскиз.'))
    } finally {
      setBusy(false)
    }
  }
  const tools = [
    ['pen', tr('Кисть'), Pencil],
    ['eraser', tr('Ластик'), Eraser],
    ['line', tr('Линия'), Minus],
    ['arrow', tr('Стрелка'), ArrowRight],
    ['rect', tr('Прямоугольник'), Square],
    ['ellipse', tr('Эллипс'), Circle],
    ['text', tr('Текст'), Type],
  ] as const
  return (
    <Dialog
      wide
      title={title}
      close={cancel}
      onPaste={(e) => {
        const image = clipboardFiles(e.clipboardData).find((file) => file.type.startsWith('image/'))
        if (!image) return
        e.preventDefault()
        if (!busy && !loading) void put(image)
      }}
      footer={
        <>
          {err && <p className="error sketch-error" role="alert">{err}</p>}
          <Button onClick={cancel}>{tr('Назад')}</Button>
          <Button primary disabled={busy || loading} icon={Check} onClick={() => void save()}>
            {tr('Сохранить эскиз')}
          </Button>
        </>
      }
    >
      <div className="sketch-toolbar">
        {tools.map(([id, n, Icon]) => (
          <IconButton
            key={id}
            label={n}
            icon={Icon}
            active={tool === id}
            onClick={() => setTool(id)}
          />
        ))}
        <i />
        <input
          aria-label={tr('Цвет кисти')}
          type="color"
          value={color}
          onChange={(e) => setColor(e.target.value)}
        />
        <input
          aria-label={tr('Толщина кисти')}
          type="range"
          min={1}
          max={34}
          value={size}
          onChange={(e) => setSize(+e.target.value)}
        />
        <small>{size} px</small>
        <i />
        <IconButton
          label={tr('Отменить штрих')}
          icon={Undo2}
          disabled={!undo.current.length}
          onClick={() => history(true)}
        />
        <IconButton
          label={tr('Вернуть штрих')}
          icon={Redo2}
          disabled={!redo.current.length}
          onClick={() => history(false)}
        />
        <IconButton
          label={tr('Очистить холст')}
          icon={Trash2}
          onClick={() => {
            remember()
            const c = context()
            c.fillStyle = '#fff'
            c.fillRect(0, 0, w, h)
          }}
        />
      </div>
      {tool === 'text' && (
        <Field label={tr('Надпись')}>
          <input value={text} onChange={(e) => setText(e.target.value)} />
        </Field>
      )}
      <div ref={wrap} className={'sketch-wrap' + (portrait ? ' portrait' : '')}>
        <canvas
          ref={canvas}
          width={w}
          height={h}
          aria-label={tr('Холст для эскиза')}
          onPointerDown={down}
          onPointerMove={move}
          onPointerUp={() => {
            stroke.current = null
          }}
          onPointerCancel={() => {
            stroke.current = null
          }}
        />
      </div>
      <div className="row-tools sketch-files">
        <FilePick accept="image/*" onPick={put}>
          <Glyph icon={ImagePlus} />
          {tr('Из файла')}
        </FilePick>
        {base && (
          <Button
            onClick={async () => {
              try {
                await put(await mediaBlob(base))
              } catch {
                setErr(tr('Кадр недоступен.'))
              }
            }}
          >
            {tr('Подложить изображение')}
          </Button>
        )}
        <IconButton
          label={tr('Скачать PNG')}
          icon={Download}
          onClick={async () => download(await captureCanvas(canvas.current!), tr('Эскиз.png'))}
        />
        <IconButton
          label={tr('Развернуть холст')}
          icon={Expand}
          onClick={() => void wrap.current?.requestFullscreen?.()}
        />
      </div>
      <p className="note">{tr('Мышь или перо · Ctrl+V вставляет изображение.')}</p>
    </Dialog>
  )
}
