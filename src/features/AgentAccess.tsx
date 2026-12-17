import { locale, tr } from '../i18n.ts'
import { useEffect, useRef, useState } from 'react'
import { Copy, KeyRound } from 'lucide-react'
import { api } from '../api'
import { Button, Field, Glyph } from '../components/UI'

type Token = { id: string; name: string; expires: number }

export function AgentAccess() {
  const [tokens, setTokens] = useState<Token[]>([])
  const [label, setLabel] = useState('')
  const [issued, setIssued] = useState<{ id: string; token: string }>()
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const secret = useRef<HTMLInputElement>(null)

  useEffect(() => {
    const controller = new AbortController()
    api<{ tokens: Token[] }>('production-tokens', undefined, undefined, controller.signal)
      .then((result) => setTokens(result.tokens))
      .catch((failure: Error) => {
        if (!controller.signal.aborted) setError(failure.message)
      })
    return () => controller.abort()
  }, [])

  return (
    <section className="studio-card agent-access">
      <h2 className="studio-icon-title"><Glyph icon={KeyRound} size={16} />{tr('Доступ внешних агентов')}</h2>
      <p className="note">
        {tr('Токен даёт доступ к проектам, медиа и очереди JetDraft на 30 дней.')}{' '}
        <a href="/openapi.json" target="_blank" rel="noreferrer">
          {tr('Схема OpenAPI')}
        </a>
      </p>
      <form
        onSubmit={async (e) => {
          e.preventDefault()
          setBusy(true)
          setError('')
          setNotice('')
          try {
            const result = await api<Token & { token: string }>('production-tokens', {
              name: label.trim(),
            })
            setIssued({ id: result.id, token: result.token })
            setTokens((entries) => [
              { id: result.id, name: result.name, expires: result.expires },
              ...entries,
            ])
            setLabel('')
          } catch (failure) {
            setError((failure as Error).message)
          } finally {
            setBusy(false)
          }
        }}
      >
        <Field label={tr('Название токена')}>
          <input
            value={label}
            onChange={(e) => setLabel(e.target.value)}
            maxLength={100}
            placeholder={tr('Например, агент на рабочем компьютере')}
          />
        </Field>
        <Button icon={KeyRound} type="submit" disabled={busy || !label.trim()}>
          {tr('Выпустить токен')}
        </Button>
      </form>
      {issued && (
        <div className="agent-secret">
          <Field label={tr('Скопируйте токен. Он показывается один раз.')}>
            <input
              ref={secret}
              readOnly
              value={issued.token}
              autoComplete="off"
              spellCheck={false}
            />
          </Field>
          <Button
            icon={Copy}
            onClick={async () => {
              try {
                await navigator.clipboard.writeText(issued.token)
                setNotice(tr('Токен скопирован'))
              } catch {
                secret.current?.focus()
                secret.current?.select()
                setNotice(tr('Токен выделен для копирования'))
              }
            }}
          >
            {tr('Копировать')}
          </Button>
        </div>
      )}
      {tokens.map((token) => (
        <div className="settings-row" key={token.id}>
          <span>
            <strong>{token.name}</strong>
            <small>
              {token.expires < Date.now()
                ? tr('Срок истёк')
                : tr('До ') + new Date(token.expires).toLocaleDateString(locale)}
            </small>
          </span>
          <Button
            disabled={busy}
            onClick={async () => {
              setBusy(true)
              setError('')
              setNotice('')
              try {
                await api('production-tokens/' + token.id, undefined, 'DELETE')
                setTokens((entries) => entries.filter((entry) => entry.id !== token.id))
                setIssued((current) => (current?.id === token.id ? undefined : current))
                setNotice(tr('Токен отозван'))
              } catch (failure) {
                setError((failure as Error).message)
              } finally {
                setBusy(false)
              }
            }}
          >
            {tr('Отозвать')}
          </Button>
        </div>
      ))}
      {(notice || error) && (
        <p role="status" className={error ? 'error' : 'note'}>
          {error || notice}
        </p>
      )}
    </section>
  )
}
