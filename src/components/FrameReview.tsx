import { tr } from '../i18n.ts'
import { useState } from 'react'
import { api, notifyWorkspace } from '../api'
import { frameLabel, type FrameTarget, type Keyframe } from '../model'
import { Button, Dialog, Picture } from './UI'

type ReviewTarget = {
  projectId: string
  scene: { id: string; name: string; revision: number }
  frame: { image: string; slot: FrameTarget; ready: boolean; review?: Keyframe['review'] | null }
  opening?: boolean
  close: () => void
}

export function FrameReview({ projectId, scene, frame, opening, close }: ReviewTarget) {
  const [loaded, setLoaded] = useState('')
  const [busy, setBusy] = useState(false)
  const [failure, setFailure] = useState('')
  const { image, slot, review } = frame
  async function mark() {
    setBusy(true)
    setFailure('')
    try {
      await api('v1/actions/review_frame', {
        projectId, sceneId: scene.id, revision: scene.revision, image, slot, checked: !review,
      })
      close()
      notifyWorkspace()
    } catch (error) {
      setFailure((error as Error).message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <Dialog title={opening ? tr('Проверка перед генерацией') : frameLabel(slot)} sub={scene.name} close={close} wide
      footer={frame.ready && <>
        <Button onClick={close}>{tr('Назад')}</Button>
        <Button primary disabled={busy || (!review && loaded !== image)} onClick={() => void mark()}>
          {review ? tr('Снять отметку проверки') : opening ? tr('Кадр проверен') : tr('Отметить просмотренным')}
        </Button>
      </>}>
      <div className="contact-enlarged">
        <Picture key={image} asset={image} alt={scene.name} onLoad={() => setLoaded(image)}
          onError={() => setFailure(tr('Не удалось загрузить кадр.'))} />
      </div>
      {frame.ready && slot === 'first' && !review && <p className="note">
        {tr('Сверьте место действия и свет. Если в кадре есть люди, проверьте черты лица, фактуру кожи, взгляд и одежду.')}
      </p>}
      {failure && <p className="error" role="alert">{failure}</p>}
    </Dialog>
  )
}
