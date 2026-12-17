import { readFileSync, readdirSync, writeFileSync, copyFileSync } from 'node:fs'
import { join } from 'node:path'

const notices = []
for (const name of ['react','react-dom','scheduler','lucide-react','@fontsource-variable/inter','@babylonjs/core']) {
  const path = join('node_modules', name)
  const {version} = JSON.parse(readFileSync(join(path, 'package.json'), 'utf8'))
  const licenses = readdirSync(path).filter(f => /^(licen[cs]e|ofl|notice)(\..+)?$/i.test(f))
  if (!licenses.length) throw Error('Missing license for ' + name)
  notices.push(name + ' ' + version, 'https://www.npmjs.com/package/' + name + '/v/' + version)
  for (const file of licenses.sort()) notices.push(readFileSync(join(path, file), 'utf8'))
}
writeFileSync('dist/THIRD-PARTY-NOTICES.txt', notices.join('\n\n'))
copyFileSync('public/mark.svg','dist/mark.svg')
for (const file of ['LICENSE','NOTICE']) copyFileSync(file,'dist/' + file + '.txt')
