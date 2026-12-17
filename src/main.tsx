import { createRoot } from 'react-dom/client'
import { useSyncExternalStore } from 'react'
import { languageSnapshot, startLanguage, subscribeLanguage } from './i18n'
import '@fontsource-variable/inter/wght.css'
import './base.css'
import './editor.css'
import './panels.css'
import './assistant.css'
import { App } from './App'

function StudioRoot() {
  useSyncExternalStore(subscribeLanguage, languageSnapshot)
  return <App />
}

void startLanguage().then(() => {
  createRoot(document.getElementById('root')!).render(<StudioRoot />)
})
