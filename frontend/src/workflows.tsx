import { useRef, useState, type FormEvent } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useLocation, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { BackButton, DetailLink } from './back-navigation'
import { api, message } from './api'
import { EvidenceList, type Citation } from './assistant'

const states = {
  CREATED: 'Created', QUEUED: 'Queued', EXTRACTING: 'Extracting', MATCHING: 'Matching',
  INVESTIGATING: 'Investigating', AWAITING_REVIEW: 'Awaiting finance review',
  COMPLETED: 'Completed', FAILED: 'Failed', CANCELLED: 'Cancelled',
}
type State = keyof typeof states
type ListRow = { id: number; state: State; updated_at: string; invoice_filename: string; po_filename: string | null }
type Step = { id: number; state: State; action: string; message: string; created_at: string; actor_email: string | null }
type Decision = { decision: string; reason: string; reviewer_email: string; created_at: string }
type Workflow = ListRow & {
  invoice_document_id: number; invoice_version_id: number; po_document_id: number | null;
  po_version_id: number | null; requested_po_version_id: number | null;
  comparison_id: number | null; retry_count: number; error: string | null; timeline: Step[];
  advisory: { summary: string; findings: string[]; citations: Citation[] } | null;
  review: { status: string; decisions: Decision[] } | null;
}
type DocumentChoice = { id: number; version_id: number; filename: string; status: string }
const stages: State[] = ['QUEUED', 'EXTRACTING', 'MATCHING', 'INVESTIGATING', 'AWAITING_REVIEW', 'COMPLETED']
const active = new Set<State>(stages.slice(0, 4))
const stillRunning = (state: State) => active.has(state) || state === 'AWAITING_REVIEW'
const time = (value: string) => new Date(value).toLocaleString()

export function WorkflowList({ canStart }: { canStart: boolean }) {
  const [search, setSearch] = useSearchParams()
  const state = search.get('state') ?? 'all'
  const offset = Math.max(0, Number.parseInt(search.get('offset') ?? '0', 10) || 0)
  const queue = useQuery({
    queryKey: ['workflows', state, offset],
    queryFn: () => api<{items: ListRow[]; has_more: boolean}>('/workflows?' +
      new URLSearchParams({ state, offset: String(offset) })),
    refetchInterval: query => query.state.data?.items.some(item => stillRunning(item.state)) ? 2000 : false,
  })
  return <>
    <header><div><h1>Workflows</h1><p>Invoice processing, matching, and finance review</p></div>
      {canStart && <DetailLink className="button" to="/workflows/new">Start workflow</DetailLink>}</header>
    <section className="panel">
      <label className="workflow-filter">State<select aria-label="Workflow state" value={state}
        onChange={event => setSearch({ state: event.target.value })}>
        <option value="all">All states</option>
        {Object.entries(states).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select></label>
      {queue.isPending && <p role="status">Loading workflows…</p>}
      {queue.error && <p role="alert" className="error">{message(queue.error)}</p>}
      {queue.data?.items.length === 0 && <p>No workflows in this view.</p>}
      {!!queue.data?.items.length && <div className="table-wrap"><table>
        <thead><tr><th>Invoice</th><th>Purchase order</th><th>State</th><th>Updated</th></tr></thead>
        <tbody>{queue.data.items.map(item => <tr key={item.id}>
          <td><DetailLink to={'/workflows/' + item.id}>{item.invoice_filename}</DetailLink></td>
          <td>{item.po_filename ?? 'Selected during matching'}</td>
          <td><span className="status">{states[item.state]}</span></td>
          <td>{time(item.updated_at)}</td>
        </tr>)}</tbody>
      </table></div>}
      {(offset > 0 || queue.data?.has_more) && <div className="pager">
        {offset > 0 && <button onClick={() => setSearch({ state, offset: String(offset - 50) })}>Previous</button>}
        {queue.data?.has_more && <button onClick={() => setSearch({ state, offset: String(offset + 50) })}>Next</button>}
      </div>}
    </section>
  </>
}

export function NewWorkflow() {
  const [search] = useSearchParams()
  const initialInvoice = search.get('invoice') ?? ''
  const [invoice, setInvoice] = useState(initialInvoice)
  const [po, setPo] = useState('')
  const [invoiceOffset, setInvoiceOffset] = useState(0)
  const [poOffset, setPoOffset] = useState(0)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const operation = useRef<{ payload: string; id: string } | null>(null)
  const navigate = useNavigate()
  const { state } = useLocation()
  const cache = useQueryClient()

  function load(kind: string, offset: number) {
    return api<{items: DocumentChoice[]; has_more: boolean}>('/documents?' +
      new URLSearchParams({ kind, offset: String(offset) }))
  }
  const invoices = useQuery({
    queryKey: ['workflow-choices', 'invoice', invoiceOffset], queryFn: () => load('invoice', invoiceOffset),
  })
  const orders = useQuery({
    queryKey: ['workflow-choices', 'purchase_order', poOffset], queryFn: () => load('purchase_order', poOffset),
  })

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!invoice) return
    const form = new FormData(event.currentTarget)
    const values = { invoice_version_id: Number(invoice), po_version_id: po ? Number(po) : null,
      absolute_tolerance: form.get('absolute'), percentage_tolerance: form.get('percentage') }
    const payload = JSON.stringify(values)
    if (operation.current?.payload !== payload) operation.current = { payload, id: crypto.randomUUID() }
    setBusy(true)
    setError(null)
    try {
      const run = await api<Workflow>('/workflows', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...values, operation_id: operation.current.id }),
      })
      cache.setQueryData(['workflow', String(run.id)], run)
      void cache.invalidateQueries({ queryKey: ['workflows'] })
      navigate('/workflows/' + run.id, { replace: true, state })
    } catch (failure) { setError(failure) }
    finally { setBusy(false) }
  }

  return <>
    <BackButton fallback="/workflows" />
    <header><div><h1>Start workflow</h1><p>Match an invoice to its purchase order and send the comparison to finance review.</p></div></header>
    <form className="panel compare-form" onSubmit={submit}>
      <label>Invoice<select aria-label="Invoice" value={invoice} onChange={event => setInvoice(event.target.value)} required>
        <option value="" disabled>Choose an invoice</option>
        {invoice && !invoices.data?.items.some(item => String(item.version_id) === invoice) &&
          <option value={invoice}>Selected invoice version {invoice}</option>}
        {invoices.data?.items.map(item => <option key={item.version_id} value={item.version_id}>{item.filename}</option>)}
      </select></label>
      {(invoiceOffset > 0 || invoices.data?.has_more) && <div className="pager">
        {invoiceOffset > 0 && <button type="button" onClick={() => setInvoiceOffset(invoiceOffset - 50)}>Previous invoices</button>}
        {invoices.data?.has_more && <button type="button" onClick={() => setInvoiceOffset(invoiceOffset + 50)}>More invoices</button>}
      </div>}
      <label>Purchase order<select aria-label="Purchase order" value={po} onChange={event => setPo(event.target.value)}>
        <option value="">Find a matching PO automatically</option>
        {po && !orders.data?.items.some(item => String(item.version_id) === po) &&
          <option value={po}>Selected PO version {po}</option>}
        {orders.data?.items.map(item => <option key={item.version_id} value={item.version_id}>{item.filename}</option>)}
      </select></label>
      {(poOffset > 0 || orders.data?.has_more) && <div className="pager">
        {poOffset > 0 && <button type="button" onClick={() => setPoOffset(poOffset - 50)}>Previous POs</button>}
        {orders.data?.has_more && <button type="button" onClick={() => setPoOffset(poOffset + 50)}>More POs</button>}
      </div>}
      {po === '' && <p>Automatic selection requires a unique PO reference and compatible vendor information.</p>}
      <div className="compare-settings">
        <label>Absolute tolerance<input name="absolute" type="number" min="0" step="0.0001" defaultValue="0" required /></label>
        <label>Percentage tolerance<input name="percentage" type="number" min="0" max="100" step="0.0001" defaultValue="0" required /></label>
      </div>
      <p className="workflow-help">Use 0 in both fields for an exact match. If you enter both limits, matching permits the larger of the fixed amount and the percentage of the PO value.</p>
      {(error != null || invoices.error || orders.error) && <p role="alert" className="error">
        {message(error ?? invoices.error ?? orders.error)}
      </p>}
      <button disabled={busy || !invoice}>{busy ? 'Starting workflow…' : 'Start workflow'}</button>
    </form>
  </>
}

const decisions: Record<string, string> = {
  accepted: 'Accepted', rejected: 'Rejected', correction_requested: 'Correction requested',
}

export function WorkflowDetail({ canManage }: { canManage: boolean }) {
  const { id } = useParams()
  const cache = useQueryClient()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const operation = useRef<{ action: 'cancel' | 'retry'; id: string } | null>(null)
  const workflow = useQuery({
    queryKey: ['workflow', id], queryFn: () => api<Workflow>('/workflows/' + id),
    refetchInterval: query => query.state.data && stillRunning(query.state.data.state) ? 1300 : false,
  })

  async function command(action: 'cancel' | 'retry') {
    if (operation.current?.action !== action) operation.current = { action, id: crypto.randomUUID() }
    setBusy(true)
    setError(null)
    try {
      const data = await api<Workflow>('/workflows/' + id + '/' + action, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ operation_id: operation.current.id }),
      })
      operation.current = null
      cache.setQueryData(['workflow', id], data)
      void cache.invalidateQueries({ queryKey: ['workflows'] })
    } catch (failure) {
      setError(failure)
      await workflow.refetch()
    } finally { setBusy(false) }
  }

  if (workflow.isPending) return <p role="status">Loading workflow…</p>
  if (!workflow.data) return <p role="alert" className="error">{message(workflow.error)}</p>
  const run = workflow.data
  const poVersion = run.po_version_id ?? run.requested_po_version_id
  const currentStage = stages.indexOf(run.state)
  return <>
    <BackButton fallback="/workflows" />
    <header><div><h1>{run.invoice_filename}</h1><p>Invoice matching workflow</p></div>
      <span role="status" className="status">{states[run.state]}</span></header>
    {currentStage >= 0 && <ol className="panel workflow-progress" aria-label="Workflow progress">
      {stages.map((stage, index) => <li key={stage} aria-current={index === currentStage ? 'step' : undefined}
        className={index < currentStage ? 'workflow-stage-done' : undefined}>
        <span aria-hidden="true">{index < currentStage ? '✓' : index + 1}</span>{states[stage]}
      </li>)}
    </ol>}
    <div className="panel workflow-links">
      <DetailLink to={'/documents/' + run.invoice_document_id + '?version=' + run.invoice_version_id}>Invoice PDF</DetailLink>
      {run.po_document_id && poVersion && <DetailLink to={'/documents/' + run.po_document_id + '?version=' + poVersion}>
        {run.po_filename}
      </DetailLink>}
      {run.comparison_id && <DetailLink className={run.state === 'AWAITING_REVIEW' ? 'button' : undefined} to={'/matching/' + run.comparison_id}>
        {run.review ? 'Open comparison and review' : 'Open saved comparison'}
      </DetailLink>}
      {canManage && active.has(run.state) && <button disabled={busy} onClick={() => void command('cancel')}>Cancel workflow</button>}
      {canManage && run.state === 'FAILED' && run.retry_count < 3 &&
        <button disabled={busy} onClick={() => void command('retry')}>Retry workflow</button>}
    </div>
    {run.error && <p role="alert" className="error">{run.error}</p>}
    {error != null && <p role="alert" className="error">{message(error)}</p>}
    {run.advisory && <section className="panel match-findings">
      <h2>Advisory summary</h2><p>{run.advisory.summary}</p>
      {!!run.advisory.findings.length && <ul className="workflow-findings">
        {run.advisory.findings.map((finding, index) => <li key={index}>{finding}</li>)}
      </ul>}
      <EvidenceList citations={run.advisory.citations} />
    </section>}
    {!!run.review?.decisions.length && <section className="panel match-findings">
      <h2>Finance decision</h2>
      {run.review.decisions.map(entry => <article key={entry.created_at}>
        <p><strong>{decisions[entry.decision] ?? entry.decision}</strong></p>
        <p>{entry.reason}</p><p>{entry.reviewer_email} · {time(entry.created_at)}</p>
      </article>)}
    </section>}
    <section className="panel match-findings">
      <div className="section-title"><h2>Timeline</h2>{run.retry_count > 0 && <p>Retries used: {run.retry_count} of 3</p>}</div>
      <ol className="workflow-timeline">{run.timeline.map(step => <li key={step.id}>
        <strong>{states[step.state]}</strong><p>{step.message}</p>
        <small>{step.actor_email ?? 'System'} · {time(step.created_at)}</small>
      </li>)}</ol>
    </section>
  </>
}
