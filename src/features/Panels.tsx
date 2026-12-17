import { tr } from '../i18n.ts'
import { Batch } from './Batch'
import { SoundtrackBatch } from './SoundtrackBatch'
import { ReadyAudio } from './ReadyAudio'
import { useEffect, useRef, type ReactNode } from 'react'
import { ArrowLeft } from 'lucide-react'
import { isStudioSection, panelTitle, StudioContext, useStudio, type Panel, type PanelName } from '../session'
import { Director } from './Director'
import { CutReview } from './CutReview'
import '../director.css'
import { ContactSheet } from './ContactSheet'
import { MotionGuidePanel } from './MotionGuide'
import { number } from '../model'
import { Button, Dialog, Empty } from '../components/UI'
import { FramePanel } from './Frames'
import { SourceBrowser } from './SourceBrowser'
import { Continuity } from './Continuity'
import { FullMonitor } from './Playback'
import { NewProject, Projects, SceneForm } from './Projects'
import { SceneScript } from './SceneScript'
import { StyleLibrary, VisualLibrary } from './Library'
import { Generation, Queue, ResetSceneSound, TrackMixer } from './Generation'
import { ReadyClip } from './ReadyClip'
import { Balances, ExportPanel, Settings } from './Services'
import { Journal } from './Journal'
import { SystemInfo } from './SystemInfo'
import { ProjectWizardReview, ProjectWizardRun, ProjectWizardStart } from './ProjectWizard'
import { PromptEditor } from './PromptEditor'

function StudioSection({
  kind,
  title,
  sub,
  children,
  back,
}: {
  kind: PanelName
  title: string
  sub?: string
  children: ReactNode
  back?: string
}) {
  const { close } = useStudio()
  const heading = useRef<HTMLHeadingElement>(null)
  useEffect(() => {
    const opener = document.activeElement
    heading.current?.focus({ preventScroll: true })
    return () => {
      if (opener instanceof HTMLElement && opener.isConnected) opener.focus({ preventScroll: true })
    }
  }, [])
  useEffect(() => {
    const key = (event: KeyboardEvent) => {
      if (
        event.key === 'Escape' &&
        back &&
        !event.defaultPrevented &&
        !document.querySelector('dialog[open]')
      ) {
        event.preventDefault()
        close()
      }
    }
    window.addEventListener('keydown', key)
    return () => window.removeEventListener('keydown', key)
  }, [back, close])
  return (
    <main className="dialog studio-section" data-section={kind} aria-labelledby="section-title">
      <header className="dialog-head">
        <div>
          <h1 id="section-title" ref={heading} tabIndex={-1}>
            {title}
          </h1>
          {sub && <p>{sub}</p>}
        </div>
        {back && (
          <Button icon={ArrowLeft} onClick={close}>
            {back}
          </Button>
        )}
      </header>
      <div className="dialog-body">{children}</div>
    </main>
  )
}

export function Panels({ panel }: { panel: Panel }) {
  const session = useStudio()
  const { p, s, close, generationJobs } = session
  const kind = panel.kind,
    slot = panel.slot || 'first'
  const audioLane = panel.audioLane
  const videoJob = s && generationJobs.get(s.id)?.video
  const title = panelTitle(panel, s, session.manualOnly)
  const sceneKinds = [
      'scene',
      'script',
      'sources',
    'sketch',
      'frame',
      'generate',
      'generateAudio',
      'mixTracks',
      'review',
      'ready',
      'audio',
      'monitor',
    ],
    isScene = sceneKinds.includes(kind)
  const sub =
    isScene && s
      ? tr('Сцена ') + number(p.scenes.indexOf(s)) + ' · ' + s.name
      : ['styles', 'visuals'].includes(kind) && panel.scope === 'scene' && s
        ? tr('Для сцены «') + s.name + '»'
        : ['system', 'projects', 'new', 'wizardStart', 'balances', 'settings', 'prompts', 'queue'].includes(kind)
          ? undefined
          : p.name
  const body = () => {
    if (isScene && !s) return <Empty title={tr('Добавьте сцену в проект')} />
    switch (kind) {
      case 'projects':
        return <Projects />
      case 'new':
      case 'add':
        return <NewProject add={kind === 'add'} />
      case 'wizardStart':
        return <ProjectWizardStart />
      case 'wizard':
        return p.wizard ? <ProjectWizardReview key={p.id} draft={p.wizard} runId={p.wizard.turnId || panel.jobId} />
          : panel.jobId && <ProjectWizardRun key={panel.jobId} runId={panel.jobId} />
      case 'prompts':
        return <PromptEditor />
      case 'scene':
        return <SceneForm />
      case 'sources':
        return s && <SourceBrowser key={s.id} scene={s} />
      case 'continuity':
        return <Continuity key={p.id} />
      case 'motion':
        return <MotionGuidePanel key={p.id + (panel.scope === 'scene' ? s?.id : '')} scope={panel.scope || 'project'} />
      case 'director':
        return <Director key={p.id} />
      case 'review':
        return s && <CutReview scene={s} />
      case 'contactSheet':
        return <ContactSheet key={p.id} />
      case 'visuals':
        return <VisualLibrary />
      case 'styles':
        return <StyleLibrary />
      case 'batchImages':
        return <Batch key={panel.openingSceneIds ? 'openings' : 'images'} kind="image" continuityOnly={panel.continuityOnly} openingSceneIds={panel.openingSceneIds} />
      case 'batchVideos':
        return <Batch kind="video" />
      case 'generate':
        return videoJob ? <ReadyClip /> : <Generation />
      case 'ready':
        return <ReadyClip />
      case 'queue':
        return <Queue key={panel.jobId || panel.queueTab || 'queue'} />
      case 'balances':
        return <Balances />
      case 'log':
        return <Journal />
      case 'system':
        return <SystemInfo />
      case 'settings':
        return <Settings />
      case 'export':
        return <ExportPanel />
      case 'mixTracks':
        return <TrackMixer lane={audioLane} />
      case 'audio':
        return s && <ReadyAudio scene={s} lane={audioLane} />
      case 'monitor':
        return <FullMonitor side={panel.side || 'source'} />
    }
  }
  if (kind === 'script' && s)
    return <SceneScript key={s.id} scene={s} sub={sub} />
  if ((kind === 'sketch' || kind === 'frame') && s)
    return <FramePanel key={`${kind}-${slot}-${s.id}`} slot={slot} title={title} sub={sub} startDrawing={kind === 'sketch'} />
  if (kind === 'batchVoice' || (kind === 'generateAudio' && !session.manualOnly && s))
    return <SoundtrackBatch key={(kind === 'generateAudio' ? s?.id : p.id) + ':' + (audioLane || '')}
      title={title} sub={sub || p.name} single={kind === 'generateAudio'} lane={audioLane} />
  if (isStudioSection(kind))
    return (
      <StudioSection
        key={kind}
        kind={kind}
        title={title}
        sub={sub}
        back={
          kind === 'wizardStart' ? tr('К созданию проекта')
            : kind === 'prompts' ? tr('К настройкам')
            : kind === 'new' || (kind === 'wizard' && !p.wizard?.approvedAt) || (!p.id && kind !== 'projects')
            ? tr('К проектам')
            : p.id
              ? tr('К монтажу')
              : undefined
        }
      >
        <StudioContext.Provider value={session.panel === panel ? session : { ...session, panel }}>
          {body()}
        </StudioContext.Provider>
      </StudioSection>
    )
  return (
    <Dialog
      key={kind + '-' + (panel.slot || audioLane || '') + '-' + (isScene ? s?.id : '')}
      title={title}
      sub={sub}
      close={close}
      className={kind === 'review' ? 'cut-dialog' : ''}
      wide={['sketch', 'frame', 'review', 'ready', 'audio', 'monitor', 'sources', 'continuity'].includes(kind)}
      drawer={['scene', 'script', 'generate', 'mixTracks'].includes(kind)}
      footer={kind === 'mixTracks' && s && !audioLane ? <ResetSceneSound /> : undefined}
    >
      {body()}
    </Dialog>
  )
}
