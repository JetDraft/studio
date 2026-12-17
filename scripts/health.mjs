import { readFileSync } from 'node:fs'
import { strict as assert } from 'node:assert'
const port = process.env.JETDRAFT_PORT || '5210'
assert(/^\d+$/.test(port) && +port >= 1024 && +port <= 65535)
const base = 'http://127.0.0.1:' + port
async function read(path) {
  const response = await fetch(base + path, {signal: AbortSignal.timeout(10000), redirect: 'error'})
  assert.equal(response.status, 200, path)
  return response
}
const { version } = JSON.parse(readFileSync(new URL('../package.json', import.meta.url)))
const state = await (await read('/api/health')).json()
assert(state.ok && state.local && state.storage === 'sqlite' && state.worker && state.videoImport)
assert.equal(state.version, version)
assert.equal(state.manualOnly, !process.argv.includes('--studio'))
const html = await (await read('/')).text()
assert.match(html, /<title>JetDraft/)
const entry = html.match(/src="(\/assets\/[^"]+\.js)"/)?.[1]
assert(entry)
assert.match((await read(entry)).headers.get('content-type'), /javascript/)
console.log('Verified JetDraft ' + version + ' at ' + base + '/ with local import enabled. Mode: ' + (state.manualOnly ? 'editing' : 'studio'))
