import { useEffect, useMemo, useState } from 'react'
import { api, serverUrl } from '../api'
import { type Scene } from '../model'
import { sceneFrames, type FrameIndex, type SceneFrame } from '../sourceFrames'
import { Picture } from '../components/UI'

type IndexState = { index?: FrameIndex; error?: string }
const loaded = new Map<string, FrameIndex>()
const requests = new Map<string, Promise<FrameIndex>>()

export function useSceneFrames(scene: Scene) {
  const url = serverUrl(scene.source?.url || '')
  const [state, setState] = useState<IndexState & { url?: string }>({})
  const [retry, setRetry] = useState(0)
  useEffect(() => {
    if (!url || loaded.has(url)) return
    let active = true
    let req = requests.get(url)
    if (!req) {
      req = api<FrameIndex>(url.slice(5) + '/frames/index')
        .then((index) => {
          if (loaded.size >= 32) loaded.delete(loaded.keys().next().value!)
          loaded.set(url, index)
          return index
        })
        .finally(() => requests.delete(url))
      requests.set(url, req)
    }
    req.then(
      (index) => {
        if (active) setState({ url, index })
      },
      (e: Error) => {
        if (active) setState({ url, error: e.message })
      },
    )
    return () => {
      active = false
    }
  }, [url, retry])
  const index = loaded.get(url) ?? (state.url === url ? state.index : undefined)
  const error = state.url === url ? state.error : undefined
  const all = useMemo(() => sceneFrames(scene, index), [scene, index])
  return {
    all,
    url,
    loading: !!url && !index && !error,
    error,
    retry: () => {
      setState({})
      setRetry((n) => n + 1)
    },
  }
}

export function FramePicture({
  frame,
  url,
  thumb = false,
  alt = '',
}: {
  frame: SceneFrame
  url: string
  thumb?: boolean
  alt?: string
}) {
  const image =
    thumb && url && frame.raw !== undefined ? '' : frame.image || (thumb ? frame.thumb : '')
  if (image)
    return (
      <Picture
        asset={image}
        alt={alt}
        loading={thumb ? 'lazy' : 'eager'}
        decoding={thumb ? 'async' : 'sync'}
      />
    )
  return (
    <img
      src={url + '/frames/' + frame.raw + (thumb ? '?thumb=true' : '')}
      alt={alt}
      loading={thumb ? 'lazy' : 'eager'}
      decoding={thumb ? 'async' : 'sync'}
      draggable={false}
    />
  )
}
