import assert from 'node:assert/strict'
import test from 'node:test'
import { journalMedia, projectJournalFiles } from '../src/journal.ts'
import { blankProject, blankScene } from '../src/model.ts'

const job = (id, options = {}) => ({
  id, projectId: 'film', name: 'Сцена 1', kind: 'image', status: 'done',
  output: 'asset:' + id, finishedAt: 1000, ...options,
})
const entry = (id, options = {}) => ({
  id, projectId: 'film', project: 'Фильм', text: 'Результат сохранён', detail: 'Сцена 1', time: 1010,
  ...options,
})

test('Journal connects new completion entries by job ID and respects the project', () => {
  const tasks = [
    job('image'), job('video', { kind: 'export' }), job('voice', { kind: 'voiceover' }),
    job('failed', { status: 'error' }),
  ]
  const logs = [
    entry('picture', { jobId: 'image' }), entry('movie', { jobId: 'video' }),
    entry('sound', { jobId: 'voice' }), entry('other', { projectId: 'elsewhere', jobId: 'image' }),
    entry('error', { jobId: 'failed' }),
  ]
  assert.deepEqual(
    [...journalMedia({ jobs: tasks, log: logs, projects: [] })].map(([id, media]) => [id, media.type, media.output]),
    [['picture', 'image', 'asset:image'], ['movie', 'video', 'asset:video'], ['sound', 'audio', 'asset:voice']],
  )
})

test('Older completion entries get the nearest unused result from the same project and status', () => {
  const tasks = [
    job('earlier'), job('later', { finishedAt: 1005 }),
    job('stale', { finishedAt: 1008, status: 'stale' }),
    job('other', { finishedAt: 1009, projectId: 'elsewhere' }),
  ]
  const logs = [
    entry('stale', { text: 'Входы изменились · результат в очереди' }),
    entry('later'), entry('earlier', { time: 1004 }),
    entry('queued', { text: 'Добавлено в очередь' }),
  ]
  const linked = journalMedia({ jobs: tasks, log: logs, projects: [] })
  assert.deepEqual([...linked].map(([id, media]) => [id, media.job.id]), [
    ['stale', 'stale'], ['later', 'later'], ['earlier', 'earlier'],
  ])
})

test('Project materials remain available in the journal without generation jobs', () => {
  const project = blankProject('Импорт', 'create')
  const scene = blankScene('Сцена 1')
  project.scenes.push(scene)
  scene.keys.first.image = 'asset:first'
  scene.keys.last.image = 'asset:last'
  scene.takes = [{ url: 'asset:video', poster: 'asset:poster' }]
  project.visuals = [{ name: 'Объект', looks: [
    { name: 'Референс', image: 'asset:look' },
    { name: 'Повтор кадра', image: 'asset:first' },
  ] }]
  assert.deepEqual(projectJournalFiles(project).map(({ output, type }) => [output, type]), [
    ['asset:video', 'video'], ['asset:first', 'image'], ['asset:last', 'image'], ['asset:look', 'image'],
  ])
})
