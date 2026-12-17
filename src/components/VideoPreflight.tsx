import { modelLabel, systemMessage, tr } from '../i18n.ts'
import { useEffect, useState } from 'react'
import { api, type Plan, type QuoteRow } from '../api'
import { secondsText } from '../model'
import { useStudio } from '../session'
import { Button } from './UI'
import { FrameReview } from './FrameReview'

function price(quote: QuoteRow['quote']) {
  return quote?.amount == null
    ? quote?.note || tr('По тарифу провайдера')
    : tr('Оценка {0} {1}', quote.amount, quote.unit === 'credits' ? tr('кр.') : quote.unit)
}

export function PromptPreview({ row }: { row: QuoteRow }) {
  if (!row.promptPreview && !row.promptWarnings?.length) return null
  return (
    <div className="prompt-preview">
      {row.promptWarnings?.map((warning) => (
        <p key={warning} className="note" role="status">{warning}</p>
      ))}
      {row.promptPreview && (
        <details>
          <summary>{tr('Текст запроса к модели')}</summary>
          <pre tabIndex={0}>{row.promptPreview}</pre>
        </details>
      )}
    </div>
  )
}

function ReviewOpening({ row }: { row: QuoteRow }) {
  const { p, open, follow } = useStudio()
  const [view, setView] = useState(false)
  const scene = p.scenes.find((s) => s.id === row.sceneId)
  const image = scene?.keys.first.image
  if (!scene || !image) return null
  return (
    <div className="row-tools">
      <Button onClick={() => setView(true)}>{tr('Проверить начальный кадр')}</Button>
      <Button onClick={() => {
        follow(row.sceneId)
        open({ kind: 'frame', slot: 'first' })
      }}>{tr('Изменить кадр')}</Button>
      {view && <FrameReview projectId={p.id} scene={scene} opening
        frame={{ slot: 'first', image, ready: true }} close={() => setView(false)} />}
    </div>
  )
}

export function VideoPlanDetails({ row }: { row: QuoteRow }) {
  const isTooLong =
    row.sceneSeconds !== undefined &&
    row.maxSeconds !== undefined &&
    row.sceneSeconds > row.maxSeconds
  return (
    <div className="video-preflight-details">
      {row.characterOpening === 'review' && <ReviewOpening row={row} />}
      {row.characterOpening === 'reviewed' && <p className="note">{tr('Начальный кадр с персонажами проверен')}</p>}
      {!row.reason && !!row.keyframeCount && <p className="note">{tr('Ключевые кадры · ')}{row.keyframeCount}</p>}
      {!row.reason && row.sourceMotion && <p className="note">{tr('Камера и тайминг · исходный отрывок')}</p>}
      {!row.reason && !!row.optionalGuidesSkipped &&
        <p className="note">{tr('Отклонённые вспомогательные опоры · ')}{row.optionalGuidesSkipped}</p>}
      {!row.reason && row.visualDelivery && <p className="note" role="status">
        {row.visualDelivery === 'references' ? tr('Отдельные изображения-референсы') : tr('Референсы в ключевых кадрах')}
        {' · '}{(row.visualReferenceCount || 0) - (row.separateReferenceCount || 0)}
        {!!row.separateReferenceCount && tr(' · отдельно ') + row.separateReferenceCount}
        {row.visualSubjects?.length ? ' · ' + row.visualSubjects.join(', ') : ''}
      </p>}
      {!row.reason && row.visualStyle && <p className="note">{tr('Визуальный стиль · ')}{row.visualStyle}</p>}
      {isTooLong && !row.voiceSeconds && (
        <p className="note">
          {row.cutAt != null
            ? tr('Можно поставить склейку на {0} от начала сцены, вне реплик.', secondsText(row.cutAt))
            : tr('Склейку вне размеченных реплик предложить не удалось.')}
        </p>
      )}
      {isTooLong && !row.alternatives?.length && (
        <p className="note">{tr('Других подключённых моделей для этой длительности нет.')}</p>
      )}
      {!row.reason && (
        <p className="note">
          {tr('Запуск на ')}{secondsText(row.seconds)} · {price(row.quote)}
          {row.voiceSeconds ? tr(' · Озвучка ') + secondsText(row.voiceSeconds) : ''}
        </p>
      )}
      {row.motionGuideView && <p className="note">{tr('Источник движения H3 · ')}{row.motionGuideView === 'outline' ? tr('контуры') : tr('серые объёмы')}</p>}
      {!row.reason && row.speechDelivery && <p className="note" role="status">
        {row.speechDelivery === 'recording'
          ? tr('Модель создаст движения губ по записи речи.')
          : row.speechDelivery === 'reference'
            ? tr('Модель получит запись речи как аудиореференс.')
            : row.speechDelivery === 'timings'
            ? tr('В модель отправятся текст и таймкоды реплик. Запись прозвучит в монтаже. Для совпадения губ с речью в кадре нужен отдельный Sync-3.')
            : tr('Длительность берётся из дорожки речи. Запись прозвучит в монтаже.')}
      </p>}
      <PromptPreview row={row} />
      {!!row.alternatives?.length && (
        <details open={isTooLong || undefined}>
          <summary>{tr('Другие подключённые модели по длительности')}</summary>
          <ul>
            {row.alternatives.map((model) => (
              <li key={model.id}>
                {modelLabel(model.label)} · {model.resolution} · {secondsText(model.seconds)} ·{' '}
                {systemMessage(model.reason) || price(model.quote || undefined)}
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  )
}

export function useGenerationPlan(body: string, enabled: boolean, revision: string) {
  const [result, setResult] = useState<{ body: string; revision: string; plan?: Plan; error?: string }>()
  useEffect(() => {
    if (!enabled) return
    const controller = new AbortController()
    api<Plan>('plan', JSON.parse(body), undefined, controller.signal)
      .then((plan) => { if (!controller.signal.aborted) setResult({ body, revision, plan }) })
      .catch((error: Error) => {
        if (!controller.signal.aborted) setResult({ body, revision, error: error.message })
      })
    return () => controller.abort()
  }, [body, enabled, revision])
  return enabled && result?.body === body && result.revision === revision ? result : undefined
}
