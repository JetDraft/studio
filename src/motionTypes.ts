export type Vec = [number, number, number]
export type MotionView = 'outline' | 'clay'
export type MotionObject = {
  id: string
  kind: 'group' | 'box' | 'sphere' | 'cylinder' | 'torus' | 'person' | 'hand' | 'star'
  position: Vec
  size: Vec
  rotation?: Vec
  shade?: number
  parent?: string
  fixed?: boolean
}
export type StagePlan = {
  location: string
  description: string
  objects: MotionObject[]
  camera: { at: number; eye: Vec; target: Vec; fov: number }[]
  tracks: { target: string; keys: { at: number; position?: Vec; rotation?: Vec }[] }[]
}
export type MotionGuide = {
  sourceKey: string
  seconds: number
  aspect: '16:9' | '9:16'
  plan?: StagePlan
  poster?: string
} & Record<MotionView, { url: string; start: number; duration: number; hasAudio: false; poster?: string }>
export type StagePlayer = {
  load: (plan: StagePlan, width: number, height: number) => Promise<void>
  frame: (at: number, capture?: boolean) => string | undefined
  orbit: (enabled: boolean) => void
}
