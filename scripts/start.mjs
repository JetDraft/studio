import { spawn } from 'node:child_process'
import { existsSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'

const root = fileURLToPath(new URL('../', import.meta.url))
const dev = process.argv.includes('--dev')
const studio = process.argv.includes('--studio')
const python = join(root, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
if (!existsSync(python)) throw Error('Create .venv first. See INSTALL.md.')
if (!dev && !existsSync(join(root,'dist','index.html'))) throw Error('Run npm run build first.')
const port = dev ? '5212' : process.env.JETDRAFT_PORT || '5210'
if (!/^\d+$/.test(port) || +port < 1024 || +port > 65535) throw Error('Invalid JETDRAFT_PORT.')
const env = {
  ...process.env,
  JETDRAFT_HOST: '127.0.0.1',
  JETDRAFT_PORT: port,
  JETDRAFT_DATA: join(root, dev ? '.data-dev' : '.data'),
  JETDRAFT_MANUAL_ONLY: studio ? 'false' : 'true',
  JETDRAFT_MANUAL_VIDEO_IMPORT: 'true',
}
delete env.JETDRAFT_CONFIG
console.log('JetDraft ' + (studio ? 'studio' : 'local editing') + ' at http://127.0.0.1:' + (dev ? '5211' : port) + '/')
const options = { cwd: root, env, stdio: 'inherit', windowsHide: true }
const children = [spawn(python, ['-m', 'server'], options)]
if (dev) children.push(spawn(process.execPath, ['node_modules/vite/bin/vite.js', '--mode', 'development'], options))
function stop() { for (const child of children) if (!child.killed && child.exitCode === null) child.kill() }
process.on('SIGINT', stop)
process.on('SIGTERM', stop)
for (const child of children) {
  child.on('error', (error) => { console.error(error.message); stop(); process.exitCode = 1 })
  child.on('exit', (code) => { stop(); if (code) process.exitCode = code })
}
