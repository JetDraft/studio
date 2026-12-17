// The interactive viewport and the server's fixed-frame render use this same entry point.
import { Engine } from '@babylonjs/core/Engines/engine'
import { Scene } from '@babylonjs/core/scene'
import { FreeCamera } from '@babylonjs/core/Cameras/freeCamera'
import { ArcRotateCamera } from '@babylonjs/core/Cameras/arcRotateCamera'
import { Vector3 } from '@babylonjs/core/Maths/math.vector'
import { Color3, Color4 } from '@babylonjs/core/Maths/math.color'
import { HemisphericLight } from '@babylonjs/core/Lights/hemisphericLight'
import { DirectionalLight } from '@babylonjs/core/Lights/directionalLight'
import { StandardMaterial } from '@babylonjs/core/Materials/standardMaterial'
import { TransformNode } from '@babylonjs/core/Meshes/transformNode'
import { Mesh } from '@babylonjs/core/Meshes/mesh'
import { VertexData } from '@babylonjs/core/Meshes/mesh.vertexData'
import { CreateBox } from '@babylonjs/core/Meshes/Builders/boxBuilder'
import { CreateSphere } from '@babylonjs/core/Meshes/Builders/sphereBuilder'
import { CreateCylinder } from '@babylonjs/core/Meshes/Builders/cylinderBuilder'
import { CreateTorus } from '@babylonjs/core/Meshes/Builders/torusBuilder'
import type { StagePlan, StagePlayer, Vec } from './motionTypes'
import { startLanguage, subscribeLanguage, tr } from './i18n'

const canvas = document.querySelector('canvas')!
if (window.parent !== window) {
  subscribeLanguage(() => {
    document.title = tr('Площадка схемы движения')
    canvas.setAttribute('aria-label', tr('Трёхмерная площадка'))
  })
  void startLanguage()
}
const engine = new Engine(canvas, true, { preserveDrawingBuffer: true, stencil: true })
const radians = Math.PI / 180
const zero: Vec = [0, 0, 0]
let scene: Scene, camera: FreeCamera, orbit: ArcRotateCamera, plan: StagePlan
const nodes = new Map<string, TransformNode>()
const initial = new Map<string, { position: Vec; rotation: Vec }>()
const materials = new Map<number, StandardMaterial>()

function matte(shade: number) {
  const existing = materials.get(shade)
  if (existing) return existing
  const mat = new StandardMaterial(String(shade), scene)
  mat.diffuseColor = new Color3(shade, shade, shade)
  mat.specularColor = new Color3(0.035, 0.035, 0.035)
  mat.backFaceCulling = false
  materials.set(shade, mat)
  return mat
}

function node(name: string, parent: TransformNode | null, position: Vec) {
  const root = new TransformNode(name, scene)
  root.parent = parent
  root.position.set(...position)
  return root
}

function oval(parent: TransformNode, pos: Vec, size: Vec, shade: number) {
  const mesh = CreateSphere('volume', { diameter: 1, segments: 12 }, scene)
  mesh.parent = parent
  mesh.material = matte(shade)
  mesh.position.set(...pos)
  mesh.scaling.set(...size)
  return mesh
}

function hand(parent: TransformNode, shade: number) {
  oval(parent, [0, -0.1, 0], [0.67, 0.55, 0.56], shade)
  for (let i = 0; i < 4; i++) {
    const finger = oval(
      parent,
      [(i - 1.5) * 0.168, 0.19, 0],
      [0.145, 0.49 - Math.abs(i - 1.6) * 0.074, 0.29],
      shade,
    )
    finger.rotation.z = (1.5 - i) * 0.058
  }
  oval(parent, [0.36, -0.08, 0.015], [0.17, 0.37, 0.27], shade).rotation.z = -0.52
}

function person(root: TransformNode, id: string, shade: number) {
  function joint(name: string, parent: TransformNode, pos: Vec) {
    const part = node(id + '.' + name, parent, pos)
    nodes.set(part.name, part)
    return part
  }
  const torso = joint('torso', root, [0, 0.51, 0])
  oval(torso, [0, 0.144, 0], [0.8, 0.32, 0.81], shade)
  oval(torso, [0, 0.025, 0], [0.72, 0.16, 0.77], shade * 0.93)
  oval(torso, [0, 0.305, 0], [0.27, 0.077, 0.42], shade * 1.02)
  const head = joint('head', torso, [0, 0.325, 0])
  oval(head, [0, 0.07, 0], [0.43, 0.142, 0.61], shade * 1.04)
  oval(head, [0, 0.092, -0.018], [0.445, 0.107, 0.62], shade * 0.83)
  oval(head, [0, 0.063, 0.285], [0.08, 0.03, 0.115], shade)
  for (const [side, sign] of [
    ['left', 1],
    ['right', -1],
  ] as const) {
    const arm = joint(side + 'Arm', torso, [sign * 0.392, 0.253, 0])
    oval(arm, [0, -0.079, 0], [0.215, 0.18, 0.48], shade)
    const forearm = joint(side + 'Forearm', arm, [0, -0.162, 0])
    oval(forearm, [0, -0.066, 0.018], [0.161, 0.151, 0.36], shade * 0.98)
    oval(forearm, [0, -0.165, 0.025], [0.143, 0.084, 0.28], shade * 1.04)
    const thigh = joint(side + 'Thigh', root, [sign * 0.175, 0.5, 0])
    oval(thigh, [0, -0.108, 0], [0.31, 0.244, 0.66], shade * 0.9)
    const shin = joint(side + 'Shin', thigh, [0, -0.226, 0])
    oval(shin, [0, -0.104, 0], [0.213, 0.23, 0.48], shade * 0.88)
    oval(shin, [0, -0.241, 0.116], [0.25, 0.06, 0.75], shade * 0.72)
  }
}

function paperStar() {
  const mesh = new Mesh('star', scene),
    data = new VertexData()
  const p = [0, 0, 0],
    indices: number[] = []
  for (let i = 0; i < 10; i++) {
    const phi = Math.PI / 2 + (i * Math.PI) / 5,
      r = i % 2 ? 0.206 : 0.5
    p.push(r * Math.cos(phi), r * Math.sin(phi), 0)
    indices.push(0, ((i + 1) % 10) + 1, i + 1)
  }
  const normals: number[] = []
  VertexData.ComputeNormals(p, indices, normals)
  data.positions = p
  data.indices = indices
  data.normals = normals
  data.applyToMesh(mesh)
  return mesh
}

function interpolate<T extends { at: number }>(keys: T[], at: number, read: (k: T) => Vec): Vec {
  if (at <= keys[0].at) return read(keys[0])
  const end = keys.findIndex((k) => k.at >= at)
  if (end < 0) return read(keys[keys.length - 1])
  const a = keys[end - 1],
    b = keys[end],
    t = (at - a.at) / (b.at - a.at)
  const mix = t * t * (3 - 2 * t),
    start = read(a),
    finish = read(b)
  return start.map((n, i) => n + (finish[i] - n) * mix) as Vec
}

function frame(at: number, capture = false) {
  for (const track of plan.tracks) {
    const obj = nodes.get(track.target)!,
      base = initial.get(track.target)!
    for (const field of ['position', 'rotation'] as const) {
      const keys = track.keys.filter((k) => k[field])
      if (!keys.length) continue
      if (keys[0].at > 0) keys.unshift({ at: 0, [field]: base[field] })
      const v = interpolate(keys, at, (k) => k[field]!)
      obj[field].set(...v)
      if (field === 'rotation') obj.rotation.scaleInPlace(radians)
    }
  }
  camera.position.set(...interpolate(plan.camera, at, (k) => k.eye))
  camera.setTarget(Vector3.FromArray(interpolate(plan.camera, at, (k) => k.target)))
  camera.fov = interpolate(plan.camera, at, (k) => [k.fov, 0, 0])[0] * radians
  scene.render()
  if (capture) return canvas.toDataURL('image/png').split(',')[1]
}

const player: StagePlayer = {
  async load(value, width, height) {
    engine.stopRenderLoop()
    scene?.dispose()
    nodes.clear()
    initial.clear()
    materials.clear()
    scene = new Scene(engine)
    plan = value
    scene.clearColor = new Color4(0.73, 0.73, 0.73, 1)
    engine.setSize(width, height)
    camera = new FreeCamera('camera', Vector3.Zero(), scene)
    camera.minZ = 0.012
    orbit = new ArcRotateCamera('orbit', 0, 1.2, 4, Vector3.Zero(), scene)
    orbit.minZ = 0.012
    scene.activeCamera = camera
    const fill = new HemisphericLight('fill', new Vector3(0.25, 1, -0.55), scene)
    fill.intensity = 0.84
    fill.groundColor = new Color3(0.45, 0.45, 0.45)
    new DirectionalLight('key', new Vector3(0.65, -0.8, 0.82), scene).intensity = 0.65
    for (const obj of plan.objects) nodes.set(obj.id, node(obj.id, null, obj.position))
    for (const obj of plan.objects) {
      const group = nodes.get(obj.id)!,
        tone = obj.shade ?? 0.55
      group.parent = obj.parent ? nodes.get(obj.parent)! : null
      group.rotation.set(...(obj.rotation || zero)).scaleInPlace(radians)
      if (obj.kind === 'group') continue
      const geometry = node('geometry', group, zero)
      geometry.scaling.set(...obj.size)
      if (obj.kind === 'person') person(geometry, obj.id, tone)
      else if (obj.kind === 'hand') hand(geometry, tone)
      else {
        const mesh =
          obj.kind === 'box'
            ? CreateBox(obj.id, { size: 1 }, scene)
            : obj.kind === 'sphere'
              ? CreateSphere(obj.id, { diameter: 1, segments: 16 }, scene)
              : obj.kind === 'cylinder'
                ? CreateCylinder(obj.id, { height: 1, diameter: 1, tessellation: 24 }, scene)
                : obj.kind === 'torus'
                  ? CreateTorus(obj.id, { diameter: 0.8, thickness: 0.2, tessellation: 32 }, scene)
                  : paperStar()
        mesh.parent = geometry
        mesh.material = matte(tone)
      }
    }
    for (const [id, n] of nodes)
      initial.set(id, {
        position: n.position.asArray() as Vec,
        rotation: n.rotation.scale(1 / radians).asArray() as Vec,
      })
    frame(0)
    await scene.whenReadyAsync()
  },
  frame,
  orbit(enabled) {
    engine.stopRenderLoop()
    if (enabled) {
      orbit.setTarget(camera.getTarget())
      orbit.setPosition(camera.position)
      orbit.attachControl(canvas, true)
      scene.activeCamera = orbit
      engine.runRenderLoop(() => scene.render())
    } else {
      orbit.detachControl()
      scene.activeCamera = camera
      scene.render()
    }
  },
}
Object.assign(window, { kontrplanStage: player })
