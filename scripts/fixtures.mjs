// Integration tests use local FFmpeg patterns. Do not add sample films to Git.
import { mkdirSync, existsSync, lstatSync } from 'node:fs'
import { execFileSync } from 'node:child_process'
import { join } from 'node:path'

const dir = 'public/media'
mkdirSync(dir, { recursive: true })
if (lstatSync(dir).isSymbolicLink()) throw Error('Refusing to create fixtures in a link')
function make(file, ...args) {
  const path = join(dir, file)
  if (existsSync(path)) return
  execFileSync('ffmpeg', ['-nostdin', '-v', 'error', '-n', ...args, path], { stdio: 'inherit' })
}
const pattern = ['-f', 'lavfi', '-i', 'testsrc2=size=960x540:rate=24']
const tone = ['-f', 'lavfi', '-i', 'sine=frequency=330:sample_rate=22050']
for (const [name, length, audio] of [['s1-a', 6, true], ['s2-a', 10, true], ['s1-b', 5, false]]) {
  make(name + '.mp4', ...pattern, ...(audio ? tone : []), '-t', String(length),
    '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '28', '-pix_fmt', 'yuv420p', '-c:a', 'aac')
}
for (const [index, name] of ['s1-a', 's1-b', 's2-a', 's2-b', 's2-b-end', 's3-a', 's4-a'].entries()) {
  make(name + '.webp', ...pattern, '-ss', String(index / 3), '-vf', 'scale=1120:630',
    '-frames:v', '1', '-c:v', 'libwebp')
}
make('station.wav', ...tone, '-t', '12', '-c:a', 'pcm_s16le')
