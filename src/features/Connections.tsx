import { locale, systemMessage, tr } from '../i18n.ts'
import { useState } from 'react'
import { KeyRound, RefreshCw } from 'lucide-react'
import { api, type BalanceProvider } from '../api'
import { useStudio } from '../session'
import { Button, Glyph } from '../components/UI'
import { ProviderIcon } from '../components/ProviderIcon'

export function ProviderBalances() {
  const {
    catalog: { value, error },
  } = useStudio()
  const [items, setItems] = useState<BalanceProvider[]>()
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const rows = items ?? value?.balanceProviders

  async function requestBalances() {
    setBusy(true)
    setMessage('')
    try {
      const result = await api<{ items: BalanceProvider[] }>('balances')
      setItems(result.items)
    } catch (e) {
      setMessage((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="studio-card provider-balances" aria-labelledby="provider-balances-title">
      <div className="row-tools provider-balances-head">
        <h2 id="provider-balances-title">
          <Glyph icon={KeyRound} />
          {tr('Подключения сервера')}
        </h2>
        <Button icon={RefreshCw} disabled={busy} onClick={requestBalances}>
          {busy ? tr('Запрашиваем…') : tr('Запросить балансы')}
        </Button>
      </div>
      <div aria-live="polite" aria-busy={busy}>
        {rows?.map((info) => {
          const { id, label, adapter, configured, remaining, unit, status } = info
          return (
            <div className="settings-row" key={id}>
              <span>
                <strong className="provider-name"><ProviderIcon adapter={adapter || id} />{label || id}</strong>
                {info?.error && <small>{systemMessage(info.error)}</small>}
              </span>
              <span>
                {!configured ? (
                  tr('Не подключено')
                ) : remaining != null ? (
                  <strong className="provider-balance-value">
                    {Number(remaining).toLocaleString(locale, unit === 'USD'
                      ? { style: 'currency', currency: 'USD' } : { maximumFractionDigits: 2 })}
                    {unit === 'credits' && tr(' кр.')}
                  </strong>
                ) : (
                  status || (items ? tr('Баланс недоступен') : tr('Подключён'))
                )}
              </span>
            </div>
          )
        })}
        {rows?.length === 0 && <p className="note">{tr('Нет включённых провайдеров с балансом.')}</p>}
        {!rows && !error && !message && <p role="status">{tr('Загружаем подключения…')}</p>}
      </div>
      {(error || message) && (
        <p className="error" role="alert">
          {error || message}
        </p>
      )}
    </section>
  )
}
