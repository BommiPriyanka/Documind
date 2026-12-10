import { useRef, useState, type FormEvent } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import { api, message, RequestError } from './api'
import { fieldLabels, type Extraction } from './extraction'

type Version = { version_id: number; version: number; filename: string; created_at: string; status: string }
type Activity = {
  id: number; action: string; created_at: string; actor_email: string; version: number; request_id: string;
}
export type Correction = {
  id: number; field: string; previous_value: string | null; corrected_value: string | null;
  original_evidence?: { position?: number }; line_key?: string;
  reason: string; actor_email: string; created_at: string;
}

const actions: Record<string, string> = {
  document_uploaded: 'Uploaded document',
  revision_uploaded: 'Uploaded revision',
  field_corrected: 'Corrected field',
  line_item_corrected: 'Corrected line item',
  extraction_refreshed: 'Refreshed extraction',
  processing_retried: 'Retried processing',
  comparison_saved: 'Saved comparison',
  review_requested: 'Requested finance review',
  review_decided: 'Recorded finance decision',
  search_reindexed: 'Refreshed search index',
}

const time = (value: string) => new Date(value).toLocaleString()

export function DocumentHistory({ documentId, versionId, writable }: {
  documentId: number; versionId: number; writable: boolean;
}) {
  const base = '/documents/' + documentId
  const [open, setOpen] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const cache = useQueryClient()
  const navigate = useNavigate()
  const { state } = useLocation()
  const versions = useQuery({
    queryKey: ['versions', documentId], queryFn: () => api<{items: Version[]}>(base + '/versions'), enabled: open,
  })
  const activity = useQuery({
    queryKey: ['activity', documentId], queryFn: () => api<{items: Activity[]}>(base + '/activity'), enabled: open,
  })

  async function upload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = event.currentTarget
    const data = new FormData(form)
    setSaving(true)
    setError(null)
    try {
      await api(base + '/versions', { method: 'POST', body: data })
      form.reset()
      await Promise.all([
        cache.invalidateQueries({ queryKey: ['documents'] }),
        cache.invalidateQueries({ queryKey: ['document', String(documentId)] }),
        cache.invalidateQueries({ queryKey: ['versions', documentId] }),
        cache.invalidateQueries({ queryKey: ['activity', documentId] }),
      ])
      navigate(base, { replace: true, state })
    } catch (failure) {
      setError(failure)
    } finally {
      setSaving(false)
    }
  }

  return <details className="panel document-history" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>Versions and activity</summary>
    {open && <div className="version-grid">
      <section>
        <h2>Document versions</h2>
        {versions.isPending && <p role="status">Loading versions…</p>}
        {versions.error && <p className="error" role="alert">{message(versions.error)}</p>}
        <ul>{versions.data?.items.map((version, index) => <li key={version.version_id}>
          <Link replace state={state} to={base + (index === 0 ? '' : '?version=' + version.version_id)}>
            Version {version.version} · {version.filename}
          </Link>
          {version.version_id === versionId && <span> (open)</span>}
          <small>{time(version.created_at)} · {version.status}</small>
        </li>)}</ul>
        {writable && <form className="integrity-form" onSubmit={upload}>
          <label>New document revision<input name="file" type="file"
            accept=".pdf,.jpg,.jpeg,.png,application/pdf,image/jpeg,image/png" multiple required /></label>
          {error != null && <p role="alert" className="error">{message(error)}</p>}
          {error instanceof RequestError && error.documentId && <Link to={'/documents/' + error.documentId +
            (error.versionId ? '?version=' + error.versionId : '')}>Open the existing document version</Link>}
          <button disabled={saving}>{saving ? 'Uploading…' : 'Upload revision'}</button>
        </form>}
      </section>
      <section>
        <h2>Recent activity</h2>
        {activity.isPending && <p role="status">Loading activity…</p>}
        {activity.error && <p className="error" role="alert">{message(activity.error)}</p>}
        {activity.data?.items.length === 0 && <p>No activity recorded yet.</p>}
        <ul>{activity.data?.items.map(item => <li key={item.id} title={'Request ' + item.request_id}>
          <span>{actions[item.action] ?? item.action} · version {item.version}</span>
          <small>{item.actor_email} · {time(item.created_at)}</small>
        </li>)}</ul>
      </section>
    </div>}
  </details>
}

export function CorrectionControls({ documentId, versionId, kind, extraction, corrections, writable }: {
  documentId: number; versionId: number; kind: string; extraction: Extraction;
  corrections: Correction[]; writable: boolean;
}) {
  const lines = extraction.effective_items ?? []
  const [position, setPosition] = useState(0)
  const line = lines.find(item => item.position === position)
  const headerLabels = fieldLabels(kind).filter(([key]) => key !== 'calculated_total')
  const lineLabels = [['quantity', 'Quantity'], ['sku', 'SKU'], ['unit_price', 'Unit price']] as const
  const labels = line ? lineLabels : headerLabels
  const [field, setField] = useState(labels[0][0])
  const [clear, setClear] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const [saved, setSaved] = useState(false)
  const operation = useRef<{ payload: string; id: string } | null>(null)
  const cache = useQueryClient()
  if (!writable && corrections.length === 0) return null
  const selectedField = labels.some(([key]) => key === field) ? field : labels[0][0]
  const currentValue = (line ? line[selectedField as 'quantity' | 'sku' | 'unit_price'] :
    (extraction.effective_fields ?? extraction.fields)[selectedField]) ?? ''

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const data = new FormData(event.currentTarget)
    const values = { field: selectedField, value: clear ? null : data.get('value'), reason: data.get('reason'),
      ...(line && { line_position: line.position, expected_line_key: line.line_key }) }
    const payload = JSON.stringify(values)
    if (operation.current?.payload !== payload) {
      operation.current = { payload, id: crypto.randomUUID() }
    }
    setSaving(true)
    setSaved(false)
    setError(null)
    try {
      await api('/documents/' + documentId + '/versions/' + versionId + '/corrections', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...values, operation_id: operation.current.id }),
      })
      await Promise.all([
        cache.invalidateQueries({ queryKey: ['document', String(documentId)] }),
        cache.invalidateQueries({ queryKey: ['activity', documentId] }),
        cache.invalidateQueries({ queryKey: ['po-candidates'] }),
      ])
      setSaved(true)
    } catch (failure) {
      setError(failure)
    } finally {
      setSaving(false)
    }
  }

  return <details className="correction-history">
    <summary>{writable ? 'Correct extracted data or view history' : 'Field correction history'}</summary>
    {writable && <form className="integrity-form" onSubmit={submit}>
      {!!lines.length && <label>Correction target<select value={position} onChange={event => {
        setPosition(Number(event.target.value))
        setSaved(false)
      }}>
        <option value={0}>Document header</option>
        {lines.map(item => <option key={item.position} value={item.position}>Line {item.position} · {item.description}</option>)}
      </select></label>}
      <label>Field<select aria-label="Field" value={selectedField} onChange={event => { setField(event.target.value); setSaved(false) }}>
        {labels.map(([key, label]) => <option key={key} value={key}>{label}</option>)}
      </select></label>
      <label>Corrected value<input key={position + selectedField + currentValue} name="value" defaultValue={currentValue}
        maxLength={256} required={!clear} disabled={clear} /></label>
      <label className="clear-field"><input type="checkbox" checked={clear} onChange={event => setClear(event.target.checked)} /> Clear value</label>
      <label>Reason<textarea name="reason" maxLength={500} required rows={2} /></label>
      {error != null && <p role="alert" className="error">{message(error)}</p>}
      {saved && <p role="status">Correction saved.</p>}
      <button disabled={saving}>{saving ? 'Saving…' : 'Save correction'}</button>
    </form>}
    <h3>Correction history</h3>
    {corrections.length === 0 && <p>No corrections recorded.</p>}
    <ul>{corrections.map(item => <li key={item.id}>
      <strong>{item.line_key && 'Line ' + item.original_evidence?.position + ' · '}
        {[...headerLabels, ...lineLabels].find(([key]) => key === item.field)?.[1] ?? item.field}</strong>
      <p>{item.previous_value ?? '—'} → {item.corrected_value ?? '—'}</p>
      <p>{item.reason}</p>
      <small>{item.actor_email} · {time(item.created_at)}</small>
    </li>)}</ul>
  </details>
}
