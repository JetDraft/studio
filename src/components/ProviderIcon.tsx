import { BrainCircuit, Clapperboard, Cpu, MessagesSquare, Plug, Route, Server, Sparkles, Workflow, Zap, type LucideIcon } from 'lucide-react'
import { Glyph } from './UI'

const icons: Record<string, LucideIcon> = {
  openai: BrainCircuit,
  openrouter: Route,
  anthropic: MessagesSquare,
  'openai-chat': Server,
  runware: Zap,
  runpod: Cpu,
  fal: Sparkles,
  vidu: Clapperboard,
  comfyui: Workflow,
  local: Cpu,
}

export function ProviderIcon({ adapter }: { adapter: string }) {
  return <span className="provider-icon"><Glyph icon={icons[adapter] || Plug} size={16} /></span>
}
