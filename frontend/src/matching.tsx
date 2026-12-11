import { useState, type FormEvent } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link, useLocation, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { api, message, root } from './api'
import { BackButton, DetailLink } from './back-navigation'
import { ReviewPanel } from './reviews'
import { formatMoney, type Extraction, type Source } from './extraction'

type Outcomes = 'exact' | 'within_tolerance' | 'discrepancy' | 'insufficient'
const outcomes: Record<Outcomes, string> = {
  exact: 'Exact match',
  within_tolerance: 'Within tolerance',
  discrepancy: 'Discrepancy',
  insufficient: 'Insufficient information',
}

type Candidate = {
  id: number; version_id: number; filename: string; document_number: string | null;
  vendor: string | null; reference_matches: boolean; vendor_matches: boolean;
}
type Candidates = {
  items: Candidate[]; has_more: boolean; invoice_version_id: number;
  invoice_filename: string; po_reference: string | null;
}
type History = { id: number; invoice_filename: string; po_filename: string; outcome: Outcomes; created_at: string }
type Snapshot = Extraction & { id: number; version_id: number; filename: string; corrections?: { field: string }[] }
type Finding = {
  position: number; field: string; label: string; po_value: string | null; invoice_value: string | null; delta: string | null;
  severity: Exclude<Outcomes, 'exact'>; explanation: string; po_source: Source | null; invoice_source: Source | null;
}
type POTracking = {
  description: string; ordered: string | null; billed_before: string; billed_now: string | null;
  billed_total: string | null; remaining: string | null; excess: string | null; incomplete: boolean;
}
type Receipt = { reference: string; received_on: string; lines: Array<POTracking & {
  position: number; sku: string | null; received: string; billed_minus_received: string | null;
  received_minus_ordered: string | null;
}> }
type Comparison = {
  id: number; outcome: Outcomes; created_at: string; invoice: Snapshot; purchase_order: Snapshot;
  absolute_tolerance: string; percentage_tolerance: string; findings: Finding[]; po_tracking: POTracking[] | null; goods_receipt: Receipt | null;
}
const monetaryFields = new Set(['printed_total', 'subtotal', 'discount', 'tax', 'shipping', 'unit_price', 'line_total'])

export function NewComparison() {
  const { invoiceId } = useParams()
  const navigate = useNavigate()
  const { state } = useLocation()
  const [query, setQuery] = useState('')
  const [offset, setOffset] = useState(0)
  const [selected, setSelected] = useState<Candidate | null>(null)
  const [includeReceipt, setIncludeReceipt] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const candidates = useQuery({
    queryKey: ['po-candidates', invoiceId, query, offset],
    queryFn: () => api<Candidates>('/matching/candidates/' + invoiceId + '?' + new URLSearchParams({
      q: query, offset: String(offset),
    })),
  })

  const selectedPO = useQuery({
    queryKey: ['comparison-po-lines', selected?.id, selected?.version_id],
    queryFn: () => api<{ extraction: Extraction | null }>('/documents/' + selected?.id + '?version_id=' + selected?.version_id),
    enabled: includeReceipt && selected !== null,
  })
  const poLines = selectedPO.data?.extraction?.effective_items ?? selectedPO.data?.extraction?.items

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!selected || !candidates.data) return
    const values = new FormData(event.currentTarget)
    setSaving(true)
    setError(null)
    try {
      const result = await api<Comparison>('/matching', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          invoice_version_id: candidates.data.invoice_version_id, po_version_id: selected.version_id,
          absolute_tolerance: values.get('absolute'), percentage_tolerance: values.get('percentage'),
          ...(includeReceipt && poLines && { goods_receipt: {
            reference: values.get('receipt_reference'), received_on: values.get('received_on'),
            lines: poLines.map(line => ({
              po_position: line.position, quantity: values.get('received_' + line.position),
            })),
          } }),
        }),
      })
      navigate('/matching/' + result.id, { replace: true, state })
    } catch (failure) {
      setError(failure)
    } finally {
      setSaving(false)
    }
  }

  return <>
    <BackButton fallback={'/documents/' + invoiceId} />
    <header><div><h1>Compare with a purchase order</h1>
      {candidates.data && <p>{candidates.data.invoice_filename}
        {candidates.data.po_reference && ' · PO reference ' + candidates.data.po_reference}</p>}
    </div></header>
    <form className="panel compare-form" onSubmit={submit}>
      <label>Search purchase orders<input value={query} onChange={event => {
        setQuery(event.target.value)
        setOffset(0)
      }} placeholder="PO number, vendor, or filename" /></label>
      {candidates.isPending && <p role="status">Loading purchase orders…</p>}
      {candidates.error && <p role="alert" className="error">{message(candidates.error)}</p>}
      {candidates.data && <>
        <fieldset>
          <legend>Purchase order</legend>
          {candidates.data.items.length === 0 && <p>No processed purchase orders match this search.</p>}
          {candidates.data.items.map(po => <label className="po-option" key={po.version_id}>
            <input type="radio" name="po" checked={selected?.version_id === po.version_id}
              onChange={() => setSelected(po)} />
            <span>{po.document_number ? po.document_number + ' · ' : ''}{po.filename}
              <small>{po.vendor ?? 'Vendor unavailable'}
                {po.reference_matches && ' · Reference matches'}
                {po.vendor_matches && ' · Vendor matches'}</small></span>
          </label>)}
        </fieldset>
        {(offset > 0 || candidates.data.has_more) && <div className="pager">
          {offset > 0 && <button type="button" onClick={() => setOffset(offset - 50)}>Previous</button>}
          {candidates.data.has_more && <button type="button" onClick={() => setOffset(offset + 50)}>Next</button>}
        </div>}
      </>}
      <div className="compare-settings">
        <label className="clear-field"><input type="checkbox" checked={includeReceipt}
          onChange={event => setIncludeReceipt(event.target.checked)} /> Include a goods receipt</label>
        <label>Absolute tolerance<input name="absolute" type="number" min="0" step="0.0001" defaultValue="0" required /></label>
        <label>Percentage tolerance<input name="percentage" type="number" min="0" max="100" step="0.0001" defaultValue="0" required /></label>
      </div>
      {includeReceipt && selected && <fieldset key={selected.version_id}>
        <legend>Goods receipt</legend>
        <p>Enter cumulative quantities received through this receipt. Use zero for PO lines with no delivery.</p>
        {selectedPO.isPending && <p role="status">Loading PO lines…</p>}
        {selectedPO.error && <p role="alert" className="error">{message(selectedPO.error)}</p>}
        {poLines?.length === 0 && <p>The selected purchase order has no extracted lines.</p>}
        <label>Receipt reference<input name="receipt_reference" maxLength={120} required /></label>
        <label>Receipt date<input name="received_on" type="date" required /></label>
        {poLines?.map(line => <label key={line.position}>
          Received for line {line.position} · {line.description}{line.sku && ' (' + line.sku + ')'}
          <input name={'received_' + line.position} type="number" min="0" step="0.0001" required />
        </label>)}
      </fieldset>}
      {selected && <p>Selected PO: {selected.document_number ?? selected.filename}</p>}
      {error != null && <p role="alert" className="error">{message(error)}</p>}
      <button disabled={!selected || !candidates.data || saving || (includeReceipt && !poLines?.length)}>{saving ? 'Comparing…' : 'Compare and save'}</button>
    </form>
  </>
}

export function ComparisonHistory({ canWrite }: { canWrite: boolean }) {
  const [search, setSearch] = useSearchParams()
  const offset = Math.max(0, Number.parseInt(search.get('offset') ?? '0', 10) || 0)
  const results = useQuery({
    queryKey: ['comparisons', offset],
    queryFn: () => api<{items: History[]; has_more: boolean}>('/matching?offset=' + offset),
  })
  return <>
    <header><div><h1>Invoice–PO matching</h1>
      {canWrite && <p>Choose a processed invoice to compare it with a purchase order.</p>}
    </div>
      {canWrite && <Link className="button" to="/documents?kind=invoice">Compare invoice with PO</Link>}
    </header>
    <section className="panel">
      {results.isPending && <p role="status">Loading saved comparisons…</p>}
      {results.error && <p className="error" role="alert">{message(results.error)}</p>}
      {results.data?.items.length === 0 && <p>No saved comparisons yet.</p>}
      {!!results.data?.items.length && <div className="table-wrap"><table>
        <thead><tr><th>Invoice</th><th>Purchase order</th><th>Outcome</th></tr></thead>
        <tbody>{results.data.items.map(row => <tr key={row.id}>
          <td><DetailLink to={'/matching/' + row.id}>{row.invoice_filename}</DetailLink></td>
          <td>{row.po_filename}</td><td>{outcomes[row.outcome]}</td>
        </tr>)}</tbody>
      </table></div>}
      {(offset > 0 || results.data?.has_more) && <div className="pager">
        {offset > 0 && <button onClick={() => setSearch({ offset: String(Math.max(0, offset - 50)) })}>Previous</button>}
        {results.data?.has_more && <button onClick={() => setSearch({ offset: String(offset + 50) })}>Next</button>}
      </div>}
    </section>
  </>
}

function documentLink(document: Snapshot, source?: Source) {
  const query = new URLSearchParams({ version: String(document.version_id) })
  if (source) query.set('page', String(source.page_number))
  return '/documents/' + document.id + '?' + query
}

function Evidence({ document, source, name }: { document: Snapshot; source: Source | null; name: string }) {
  return source && <details className="match-evidence">
    <summary>{name} evidence</summary>
    <DetailLink to={documentLink(document, source)}>{name} page {source.page_number}</DetailLink>
    <pre>{source.source_text}</pre>
  </details>
}

export function ComparisonDetail({ canRequest, canDecide, analystEmail, showTeamTools }: { showTeamTools: boolean; canRequest: boolean; canDecide: boolean; analystEmail?: string }) {
  const { id } = useParams()
  const [search] = useSearchParams()
  const comparison = useQuery({
    queryKey: ['comparison', id], queryFn: () => api<Comparison>('/matching/' + id),
  })
  if (comparison.isPending) return <p role="status">Loading comparison…</p>
  if (!comparison.data) return <p className="error" role="alert">{message(comparison.error)}</p>
  const result = comparison.data
  const po = result.purchase_order
  const invoice = result.invoice
  const currency = po.fields.currency === invoice.fields.currency ? po.fields.currency : null

  return <>
    <BackButton fallback={search.get('from') === 'reviews' ? '/reviews' : '/matching'} />
    <header><div><h1>{result.goods_receipt ? 'Three-way comparison' : 'Invoice–PO comparison'}</h1><p>Saved {new Date(result.created_at).toLocaleString()}</p></div>
      <div className="header-actions">
        <span className="status">{outcomes[result.outcome]}</span>
        <a className="source-link" href={root + '/matching/' + result.id + '/export.csv'} download>Export CSV</a>
        {showTeamTools && <Link className="source-link" to={'/assistant?scope=comparison&comparison=' + result.id}>Ask about invoice and PO</Link>}
      </div></header>
    <div className="match-summary">
      {([[po, 'Purchase order'], [invoice, 'Invoice']] as const).map(([document, label]) => <section key={label} className="panel">
        <h2>{label}</h2>
        <p><DetailLink to={documentLink(document)}>{document.fields.document_number ?? document.filename}</DetailLink></p>
        <p>{document.fields.vendor ?? 'Vendor unavailable'}</p>
        <p>{document.fields.printed_total ? formatMoney(document.fields.printed_total, document.fields.currency) : 'Total unavailable'}</p>
        <p>{document.items.length} extracted line items</p>
        {!!document.corrections?.length && <p>Includes human-corrected fields.</p>}
      </section>)}
    </div>
    <section className="panel match-findings">
      <h2>Findings</h2>
      <p>Saved tolerance: {formatMoney(result.absolute_tolerance, currency)} absolute or {formatMoney(result.percentage_tolerance, null)}%.
        The larger allowance applies to monetary differences.</p>
      {result.findings.length === 0 ? <p>The compared fields and line items match.</p> : <div className="table-wrap"><table>
        <thead><tr><th>Finding</th><th>PO value</th><th>Invoice value</th><th>Difference</th></tr></thead>
        <tbody>{result.findings.map((row, index) => {
          const display = (value: string | null) => value === null ? '—' :
            monetaryFields.has(row.field) ? formatMoney(value, currency) : value
          return <tr key={index}>
            <th scope="row">{row.label}<span className="match-level">{outcomes[row.severity]}</span><p>{row.explanation}</p></th>
            <td>{display(row.po_value)}<Evidence document={po} source={row.po_source} name="PO" /></td>
            <td>{display(row.invoice_value)}<Evidence document={invoice} source={row.invoice_source} name="Invoice" /></td>
            <td>{row.delta && !row.delta.startsWith('-') ? '+' : ''}{display(row.delta)}</td>
          </tr>
        })}</tbody>
      </table></div>}
    </section>
    <section className="panel match-findings">
      <h2>Cumulative PO billing</h2>
      <p>Quantities are based on invoices with saved comparisons against this PO version.</p>
      {!result.po_tracking?.length ? <p>No cumulative line totals were saved for this comparison.</p> :
        <div className="table-wrap"><table>
          <thead><tr><th>PO line</th><th>Ordered</th><th>Billed before</th><th>This invoice</th>
            <th>Total billed</th><th>Remaining</th><th>Excess</th></tr></thead>
          <tbody>{result.po_tracking.map((row, index) => <tr key={index}>
            <th scope="row">{row.description}{row.incomplete && <small className="match-level">Partial data</small>}</th>
            <td>{row.ordered ?? '—'}</td><td>{row.billed_before}</td><td>{row.billed_now ?? '—'}</td>
            <td>{row.billed_total ?? '—'}</td><td>{row.remaining ?? '—'}</td>
            <td>{row.excess && Number(row.excess) > 0 ? <strong className="error">{row.excess}</strong> : row.excess ?? '—'}</td>
          </tr>)}</tbody>
        </table></div>}
    </section>
    {result.goods_receipt && <section className="panel match-findings">
      <h2>Goods receipt</h2>
      <p>{result.goods_receipt.reference} · {result.goods_receipt.received_on}</p>
      <div className="table-wrap"><table>
        <thead><tr><th>PO line</th><th>Ordered</th><th>This invoice</th><th>Total billed</th><th>Received</th>
          <th>Received minus ordered</th><th>Billed minus received</th></tr></thead>
        <tbody>{result.goods_receipt.lines.map(line => <tr key={line.position}>
          <th scope="row">{line.description}{line.sku && ' · ' + line.sku}
            {line.incomplete && <small className="match-level">Partial data</small>}</th>
          <td>{line.ordered ?? '—'}</td><td>{line.billed_now ?? '—'}</td><td>{line.billed_total ?? '—'}</td>
          <td>{line.received}</td><td>{line.received_minus_ordered ?? '—'}</td>
          <td className={Number(line.billed_minus_received) > 0 ? 'error' : undefined}>
            {line.billed_minus_received ?? '—'}</td>
        </tr>)}</tbody>
      </table></div>
    </section>}
    {showTeamTools && <ReviewPanel analystEmail={analystEmail} findings={result.findings} key={result.id} comparisonId={result.id} canRequest={canRequest} canDecide={canDecide} />}
  </>
}
