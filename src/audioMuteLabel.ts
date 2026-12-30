import { tr } from './i18n.ts'

// These are audio actions, not the generic provider/model activation commands.
export function timelineAudioMuteLabel(muted: boolean, track: string, sceneName?: string) {
  if (sceneName !== undefined)
    return muted
      ? tr('Включить звук дорожки «{0}» в сцене «{1}»', track, sceneName)
      : tr('Заглушить дорожку «{0}» в сцене «{1}»', track, sceneName)
  return muted
    ? tr('Включить звук дорожки «{0}» во всём фильме', track)
    : tr('Заглушить дорожку «{0}» во всём фильме', track)
}
