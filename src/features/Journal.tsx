import { byLocale, locale, localized, systemMessage, tr } from '../i18n.ts'
import { useMemo, useState } from 'react'
import { AudioLines, Download, Eye, Film, Search } from 'lucide-react'
import { serverUrl } from '../api'
import { Button, Dialog, Empty, Glyph, Picture } from '../components/UI'
import { journalMedia, projectJournalFiles, type JournalFile } from '../journal'
import { useStudio } from '../session'
import { downloadMedia, useMedia } from '../storage'

const mediaLabels = localized({ image: 'Изображение', video: 'Видео', audio: 'Звук' })
const journalTime = byLocale(() => new Intl.DateTimeFormat(locale, {
  day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit',
}))

function JournalDownload({ media }: { media: JournalFile }) {
  const { toast } = useStudio()
  const url = serverUrl(media.output)
  return url ? (
    <a className="btn journal-download" href={url + '?download=1'} download>
      <Glyph icon={Download} />{tr(' Скачать')}
    </a>
  ) : (
    <Button icon={Download} onClick={() => void downloadMedia(media.output, media.name)
      .catch(() => toast(tr('Не удалось скачать результат')))}>
      {tr('Скачать')}
    </Button>
  )
}

function JournalPreview({ media, close }: { media: JournalFile; close: () => void }) {
  const src = useMedia(media.output)
  const poster = useMedia(media.poster)
  const [error, setError] = useState(false)
  const failed = () => setError(true)
  return (
    <Dialog title={media.name} sub={mediaLabels[media.type]} wide={media.type !== 'audio'}
      close={close} footer={<JournalDownload media={media} />}>
      <div className="journal-preview">
        {error ? <p className="error" role="alert">{tr('Не удалось открыть файл')}</p>
          : !src ? <p className="note">{tr('Открываем файл…')}</p>
          : media.type === 'image' ? <img src={src} alt={media.name} onError={failed} />
          : media.type === 'video' ? <video src={src} poster={poster || undefined} controls playsInline preload="metadata" onError={failed} />
          : <audio src={src} controls preload="metadata" onError={failed} />}
      </div>
    </Dialog>
  )
}

function JournalResult({ media, view, showName = false }: {
  media: JournalFile
  view: () => void
  showName?: boolean
}) {
  const poster = media.poster || (media.type === 'image' ? media.output : undefined)
  return (
    <div className="journal-result">
      <button type="button" className="journal-thumbnail" aria-label={tr('Просмотреть · ') + media.name} onClick={view}>
        {poster ? <Picture asset={poster} loading="lazy" />
          : <Glyph icon={media.type === 'audio' ? AudioLines : Film} size={23} />}
        <span aria-hidden="true"><Glyph icon={Eye} /></span>
      </button>
      <div>
        <button type="button" className="journal-view" onClick={view}>
          {showName ? media.name : tr('Просмотреть')}
        </button>
        <small>{mediaLabels[media.type]}</small>
      </div>
      <JournalDownload media={media} />
    </div>
  )
}

export function Journal() {
  const { w, p } = useStudio()
  const [query, setQuery] = useState('')
  const [all, setAll] = useState(!p.id)
  const [preview, setPreview] = useState<JournalFile>()
  const mediaByEntry = useMemo(() => journalMedia(w), [w])
  const recorded = new Set([...mediaByEntry.values()].map((media) => media.job.projectId + '/' + media.output))
  const search = query.trim().toLowerCase()
  const results = w.log.filter((entry) => {
    if (!all && (entry.projectId ? entry.projectId !== p.id : entry.project !== p.name)) return false
    const media = mediaByEntry.get(entry.id)
    return [systemMessage(entry.text), entry.text, entry.detail, entry.project, media && mediaLabels[media.type], media?.job.spec.model]
      .join(' ').toLowerCase().includes(search)
  })
  const projects = all ? w.projects : p.id ? [p] : []
  const galleries = projects.map((project) => ({
    project,
    files: projectJournalFiles(project).filter((file) => !recorded.has(project.id + '/' + file.output) &&
      [project.name, file.name, mediaLabels[file.type]].join(' ').toLowerCase().includes(search)),
  })).filter((group) => group.files.length)
  return (
    <div className="journal-cards">
      <div className="studio-card row-tools journal-filters">
        <label className="search">
          <Glyph icon={Search} />
          <input placeholder={tr('Найти действие')} aria-label={tr('Найти действие')} value={query}
            onChange={(e) => setQuery(e.target.value)} />
        </label>
        {p.id && (
          <label className="checkline">
            <input type="checkbox" checked={all} onChange={(e) => setAll(e.target.checked)} />
            {tr('Все проекты')}
          </label>
        )}
        <p className="note">{tr('Записей · ')}{results.length}</p>
      </div>
      {galleries.map(({ project, files }) => (
        <details className="studio-card journal-gallery" open={!all || galleries.length === 1} key={project.id}>
          <summary>
            <strong>{tr('Материалы проекта')}{all ? ' · ' + project.name : ''}</strong><small>{files.length}</small>
          </summary>
          <div className="journal-files">
            {files.map((file) => <JournalResult media={file} showName key={file.output} view={() => setPreview(file)} />)}
          </div>
        </details>
      ))}
      {results.map((entry) => {
        const media = mediaByEntry.get(entry.id)
        return (
          <article className="studio-card journal-row" key={entry.id}>
            <div>
              <strong>{systemMessage(entry.text)}</strong>
              <small>{entry.project}</small>
              {entry.detail && (
                <details>
                  <summary>{tr('Подробности')}</summary>
                  <p>{entry.detail}</p>
                </details>
              )}
              {media && <JournalResult media={media} view={() => setPreview(media)} />}
            </div>
            <time dateTime={new Date(entry.time).toISOString()}>{journalTime().format(entry.time)}</time>
          </article>
        )
      })}
      {!results.length && <div className="studio-card"><Empty title={tr('Записей не найдено')} /></div>}
      {preview && <JournalPreview key={preview.output} media={preview} close={() => setPreview(undefined)} />}
    </div>
  )
}
