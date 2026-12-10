import { useRef, useState, type FormEvent } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useSearchParams } from 'react-router-dom'
import { ArrowRight, ClipboardCheck, Clock3, CloudUpload, FileStack, FolderOpen, TriangleAlert } from 'lucide-react'
import { DetailLink } from './back-navigation'
import { api, message } from './api'
import { ReviewCollaboration, type ReviewFinding, type ReviewQuestion } from './review-collaboration'
import { DocumentStatus, FileIcon } from './document-style'

type Counts = { documents: number; processing_jobs: number; discrepancies: number; pending_reviews: number }
type ReviewStatus = 'pending' | 'accepted' | 'rejected' | 'correction_requested'
type Case = {
  id: number; comparison_id: number; status: ReviewStatus; created_at: string;
  invoice_filename: string; po_filename: string; requested_by: string | null;
  assigned_to: number | null; assigned_email: string | null; due_date: string | null;
  outcome: 'exact' | 'within_tolerance' | 'discrepancy' | 'insufficient';
}
type Decision = { id: number; decision: Exclude<ReviewStatus, 'pending'>; reason: string; reviewer_email: string; created_at: string }
type CaseDetail = Case & { decisions: Decision[]; questions: ReviewQuestion[] }

const formatTime = (value: string) => new Date(value).toLocaleString()
const statusLabels: Record<ReviewStatus, string> = {
  pending: 'Pending review', accepted: 'Accepted', rejected: 'Rejected', correction_requested: 'Correction requested',
}
const typeLabels = {
  exact: 'Exact match', within_tolerance: 'Within tolerance',
  discrepancy: 'Discrepancy', insufficient: 'Insufficient information',
}
const metrics = [
  { id: 'documents', label: 'Documents', path: '/documents', icon: FileStack, tone: 'blue' },
  { id: 'processing_jobs', label: 'Processing jobs', path: '/documents', icon: Clock3, tone: 'mint' },
  { id: 'discrepancies', label: 'Discrepant comparisons', path: '/matching', icon: TriangleAlert, tone: 'amber' },
  { id: 'pending_reviews', label: 'Pending reviews', path: '/reviews', icon: ClipboardCheck, tone: 'violet' },
] as const

type RecentDocument = {
  id: number; filename: string; kind: string; status: string; created_at: string;
}

export function Overview({ canUpload }: { canUpload: boolean }) {
  const counts = useQuery({
    queryKey: ['overview'], queryFn: () => api<Counts>('/overview'),
    refetchInterval: query => query.state.data?.processing_jobs ? 2500 : false,
  })
  const documents = useQuery({
    queryKey: ['documents', 'recent'],
    queryFn: () => api<{items: RecentDocument[]}>('/documents'),
    refetchInterval: query => query.state.data?.items.slice(0, 5).some(item =>
      item.status === 'queued' || item.status === 'processing') ? 2500 : false,
  })
  const queue = useQuery({
    queryKey: ['review-queue', 'pending', 'overview'], queryFn: () => api<{items: Case[]}>('/reviews?status=pending'),
  })

  return <>
    <header className="page-heading"><div><h1>Overview</h1><p>Document processing and finance review</p></div>
      {canUpload && <DetailLink to="/upload" className="button"><CloudUpload size={17} aria-hidden="true" />Upload document</DetailLink>}</header>
    {counts.isPending && <p role="status">Loading workspace counts…</p>}
    {counts.error && <p role="alert" className="error">{message(counts.error)}</p>}
    {counts.data && <div className="overview-metrics">
      {metrics.map(({ id, label, path, icon: Icon, tone }) => <Link key={id} to={path} className="panel overview-metric">
        <span className="metric-icon" data-tone={tone}><Icon size={20} strokeWidth={1.9} aria-hidden="true" /></span>
        <ArrowRight className="metric-arrow" size={16} aria-hidden="true" />
        <span className="metric-label">{label}</span>
        <strong>{counts.data?.[id].toLocaleString()}</strong>
      </Link>)}
    </div>}
    <div className="overview-grid">
      <section className="panel overview-section">
        <div className="section-title"><h2>Recent documents</h2><Link className="text-action" to="/documents">
          View library<ArrowRight size={15} aria-hidden="true" />
        </Link></div>
        {documents.isPending && <p role="status">Loading documents…</p>}
        {documents.error && <p role="alert" className="error">{message(documents.error)}</p>}
        {documents.data?.items.length === 0 && <div className="overview-empty">
          <span className="file-icon"><FolderOpen size={19} aria-hidden="true" /></span>
          <p>No documents uploaded yet.</p>
        </div>}
        {!!documents.data?.items.length && <div className="table-wrap"><table>
          <thead><tr><th>Document</th><th>Status</th><th>Uploaded</th></tr></thead>
          <tbody>{documents.data.items.slice(0, 5).map(item => <tr key={item.id}>
            <td><DetailLink className="document-name" to={'/documents/' + item.id}>
              <FileIcon kind={item.kind} /><span>{item.filename}</span>
            </DetailLink></td>
            <td><DocumentStatus state={item.status} /></td>
            <td className="table-date">{new Date(item.created_at).toLocaleDateString()}</td>
          </tr>)}</tbody>
        </table></div>}
      </section>
      <section className="panel overview-section overview-queue">
        <div className="section-title"><h2>Pending reviews</h2><Link className="text-action" to="/reviews">
          View queue<ArrowRight size={15} aria-hidden="true" />
        </Link></div>
        {queue.isPending && <p role="status">Loading cases…</p>}
        {queue.error && <p role="alert" className="error">{message(queue.error)}</p>}
        {queue.data?.items.length === 0 && <div className="overview-empty">
          <span className="file-icon review-empty-icon"><ClipboardCheck size={19} aria-hidden="true" /></span>
          <p>No cases awaiting review.</p>
        </div>}
        {!!queue.data?.items.length && <ul className="overview-review-list">
          {queue.data.items.slice(0, 4).map(item => <li key={item.id}><DetailLink
            to={'/matching/' + item.comparison_id + '?from=reviews'}>
            <span className="review-list-icon"><ClipboardCheck size={18} aria-hidden="true" /></span>
            <span><strong>{item.invoice_filename}</strong><small>{item.po_filename}</small></span>
            <ArrowRight size={15} aria-hidden="true" />
          </DetailLink></li>)}
        </ul>}
      </section>
    </div>
  </>
}

export function ReviewQueue() {
  const [search, setSearch] = useSearchParams()
  const selected = search.get('status')
  const status = selected === 'all' || selected === 'closed' ? selected : 'pending'
  const assignment = search.get('assignment') ?? 'all'
  const calendar = new Date()
  const today = [calendar.getFullYear(), String(calendar.getMonth() + 1).padStart(2, '0'),
    String(calendar.getDate()).padStart(2, '0')].join('-')
  const offset = Math.max(0, Number.parseInt(search.get('offset') ?? '0', 10) || 0)
  const queue = useQuery({
    queryKey: ['review-queue', status, assignment, today, offset],
    queryFn: () => api<{items: Case[]; has_more: boolean}>('/reviews?' + new URLSearchParams({
      status, assignment, today, offset: String(offset),
    })),
  })

  return <>
    <header><div><h1>Review queue</h1><p>Invoice–PO comparisons for finance review</p></div>
      <label>Status<select aria-label="Review status" value={status} onChange={event => setSearch({ status: event.target.value, assignment })}>
        <option value="pending">Pending</option><option value="closed">Decided</option><option value="all">All cases</option>
      </select></label>
      <label>Assignment<select value={assignment} onChange={event => {
        const value = event.target.value
        setSearch({ status: value === 'questions' ? 'all' : value === 'overdue' ? 'pending' : status, assignment: value })
      }}>
        <option value="all">All assignments</option><option value="mine">My cases</option>
        <option value="unassigned">Unassigned</option><option value="overdue">Overdue</option>
        <option value="questions">Questions for me</option>
      </select></label>
    </header>
    <section className="panel">
      {queue.isPending && <p role="status">Loading cases…</p>}
      {queue.error && <p role="alert" className="error">{message(queue.error)}</p>}
      {queue.data?.items.length === 0 && <p>{status === 'pending' ? 'No cases awaiting review.' : 'No cases in this view.'}</p>}
      {!!queue.data?.items.length && <div className="table-wrap"><table>
        <thead><tr><th>Invoice</th><th>Purchase order</th><th>Finding</th><th>Review status</th><th>Decision maker</th><th>Due date</th><th>Queued</th></tr></thead>
        <tbody>{queue.data.items.map(item => <tr key={item.id}>
          <td><DetailLink to={'/matching/' + item.comparison_id + '?from=reviews'}>{item.invoice_filename}</DetailLink></td>
          <td>{item.po_filename}</td><td>{typeLabels[item.outcome]}</td>
          <td><span className="status" data-state={item.status}>{statusLabels[item.status]}</span></td>
          <td>{item.assigned_email ?? 'Unassigned'}</td>
          <td>{item.due_date ?? '—'}{item.status === 'pending' && item.due_date && item.due_date < today &&
            <strong className="match-level">Overdue</strong>}</td>
          <td>{formatTime(item.created_at)}</td>
        </tr>)}</tbody>
      </table></div>}
      {(offset > 0 || queue.data?.has_more) && <div className="pager">
        {offset > 0 && <button onClick={() => setSearch({ status, assignment, offset: String(offset - 50) })}>Previous</button>}
        {queue.data?.has_more && <button onClick={() => setSearch({ status, assignment, offset: String(offset + 50) })}>Next</button>}
      </div>}
    </section>
  </>
}

export function ReviewPanel({ comparisonId, canRequest, canDecide, analystEmail, findings }: {
  comparisonId: number; canRequest: boolean; canDecide: boolean; analystEmail?: string; findings: ReviewFinding[];
}) {
  const cache = useQueryClient()
  const path = '/matching/' + comparisonId + '/review'
  const key = ['comparison-review', comparisonId]
  const review = useQuery({ queryKey: key, queryFn: () => api<CaseDetail | null>(path) })
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const operation = useRef<{ body: string; id: string } | null>(null)
  const caseData = review.data

  async function save(url: string, body?: string, method = 'POST') {
    setBusy(true)
    setError(null)
    try {
      const result = await api<CaseDetail>(url, {
        method, ...(body ? { body, headers: { 'Content-Type': 'application/json' } } : {}),
      })
      cache.setQueryData(key, result)
      await Promise.all([
        cache.invalidateQueries({ queryKey: ['review-queue'] }),
        cache.invalidateQueries({ queryKey: ['overview'] }),
      ])
      return true
    } catch (failure) {
      setError(failure)
      if (failure instanceof Error) await review.refetch()
      return false
    } finally {
      setBusy(false)
    }
  }

  function decide(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!caseData) return
    const data = new FormData(event.currentTarget)
    const values = { decision: data.get('decision'), reason: data.get('reason') }
    const body = JSON.stringify(values)
    if (operation.current?.body !== body) operation.current = { body, id: crypto.randomUUID() }
    void save('/reviews/' + caseData.id + '/decision', JSON.stringify({ ...values, operation_id: operation.current.id }))
  }

  return <section className="panel match-findings review-panel">
    <div className="section-title"><h2>Finance review</h2>
      {caseData && <span className="status" data-state={caseData.status}>{statusLabels[caseData.status]}</span>}</div>
    {review.isPending && <p role="status">Loading review…</p>}
    {review.error && <p role="alert" className="error">{message(review.error)}</p>}
    {error != null && <p role="alert" className="error">{message(error)}</p>}
    {caseData === null && <>
      <p>No review case has been opened for this comparison.</p>
      {canRequest && <button disabled={busy} onClick={() => void save(path)}>Send for review</button>}
    </>}
    {caseData && <>
      <p className="review-meta">Queued {formatTime(caseData.created_at)}
        {caseData.requested_by ? ' by ' + caseData.requested_by : ' automatically'}.</p>
      <ReviewCollaboration item={caseData} canAssign={canRequest} canAsk={canDecide}
        analystEmail={analystEmail} findings={findings} busy={busy} save={save} />
      {caseData.status === 'pending' && (canDecide ? <form className="integrity-form" onSubmit={decide}>
        <label>Decision<select name="decision" aria-label="Decision" required defaultValue="">
          <option value="" disabled>Choose a decision</option>
          <option value="accepted">Accept comparison</option>
          <option value="rejected">Reject comparison</option>
          <option value="correction_requested">Request correction</option>
        </select></label>
        <label>Reason<textarea name="reason" rows={3} maxLength={1000} required /></label>
        <button disabled={busy}>{busy ? 'Recording…' : 'Record decision'}</button>
      </form> : <p>A workspace admin can record a decision after checking the evidence.</p>)}
      {!!caseData.decisions.length && <ul className="decision-history">
        {caseData.decisions.map(decision => <li key={decision.id}>
          <strong>{statusLabels[decision.decision]}</strong>
          <p>{decision.reason}</p>
          <small>{decision.reviewer_email} · {formatTime(decision.created_at)}</small>
        </li>)}
      </ul>}
      {caseData.status === 'correction_requested' &&
        <p>Update the relevant document version, then save a new comparison for review.</p>}
    </>}
  </section>
}
