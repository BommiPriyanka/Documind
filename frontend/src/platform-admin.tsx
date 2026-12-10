import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Search } from 'lucide-react'
import { api, message } from './api'

type Summary = {
  registered_users: number
  registrations_30d: number
  users_without_registration_date: number
  uploads: number
  corrections: number
  processing_outcomes: Record<string, number>
}
type UserRow = {
  account: string
  contact_email: string | null
  registered_at: string | null
  uploads: number
  queued: number
  processing: number
  ready: number
  partial: number
  failed: number
  corrections: number
}
type UploadRow = {
  version_id: number
  filename: string
  uploaded_at: string
  page_count: number
  kind: 'invoice' | 'purchase_order'
  status: string
  account: string
  contact_email: string | null
}
type Page<T> = { items: T[]; has_more: boolean }

const dateTime = (value: string | null) => value ? new Date(value).toLocaleString() : 'Not tracked'
const outcomeLabels: Record<string, string> = {
  queued: 'Queued', processing: 'Processing', ready: 'Ready', partial: 'Partial', failed: 'Failed',
}
const kindLabels = { invoice: 'Invoice', purchase_order: 'Purchase order' }

export function PlatformDashboard() {
  const [query, setQuery] = useState('')
  const [userOffset, setUserOffset] = useState(0)
  const [uploadOffset, setUploadOffset] = useState(0)
  const summary = useQuery({
    queryKey: ['platform-admin', 'summary'],
    queryFn: () => api<Summary>('/platform-admin/summary'),
  })
  const users = useQuery({
    queryKey: ['platform-admin', 'users', query, userOffset],
    queryFn: () => api<Page<UserRow>>('/platform-admin/users?' + new URLSearchParams({
      limit: '50', offset: String(userOffset), query,
    })),
  })
  const uploads = useQuery({
    queryKey: ['platform-admin', 'uploads', query, uploadOffset],
    queryFn: () => api<Page<UploadRow>>('/platform-admin/uploads?' + new URLSearchParams({
      limit: '50', offset: String(uploadOffset), query,
    })),
  })
  const metrics = [
    { label: 'Registered users', value: summary.data?.registered_users },
    { label: 'New registrations · 30 days', value: summary.data?.registrations_30d },
    { label: 'PDF uploads', value: summary.data?.uploads },
    { label: 'Recorded corrections', value: summary.data?.corrections },
  ]

  function updateSearch(value: string) {
    setQuery(value)
    setUserOffset(0)
    setUploadOffset(0)
  }

  return <>
    <header><div><h1>Platform administration</h1>
      <p>Account, upload, processing, and correction metadata across workspaces.</p></div></header>
    {summary.isPending && <p role="status">Loading platform statistics…</p>}
    {summary.error && <p role="alert" className="error">{message(summary.error)}</p>}
    {summary.data && <div className="overview-metrics">
      {metrics.map(({ label, value }) => <div key={label} className="panel overview-metric">
        <span className="metric-label">{label}</span>
        <strong>{value?.toLocaleString() ?? '—'}</strong>
      </div>)}
    </div>}

    {summary.data && <section className="panel overview-section">
      <div className="section-title"><h2>Processing outcomes</h2></div>
      <div className="table-wrap"><table>
        <thead><tr><th>Status</th><th>Jobs</th></tr></thead>
        <tbody>{Object.entries(summary.data.processing_outcomes).map(([status, count]) =>
          <tr key={status}><td>{outcomeLabels[status] ?? status}</td><td>{count.toLocaleString()}</td></tr>)}</tbody>
      </table></div>
      {summary.data.users_without_registration_date > 0 &&
        <p className="overview-note">{summary.data.users_without_registration_date.toLocaleString()} existing accounts
          predate registration-date tracking.</p>}
    </section>}

    <div className="panel library-controls">
      <label>Search accounts or filenames<span className="search-control"><Search size={17} aria-hidden="true" />
        <input value={query} maxLength={160} placeholder="Username, email, or filename"
          onChange={event => updateSearch(event.target.value)} />
      </span></label>
      <p>Metadata only: document contents and PDFs are not shown here.</p>
    </div>

    <section className="panel library-table">
      <div className="section-title"><h2>Registered users</h2></div>
      {users.isPending && <p role="status">Loading accounts…</p>}
      {users.error && <p role="alert" className="error">{message(users.error)}</p>}
      {users.data && (users.data.items.length === 0
        ? <p>{query ? 'No accounts match this search.' : 'No registered users yet.'}</p>
        : <div className="table-wrap"><table>
          <thead><tr><th>Account</th><th>Contact email</th><th>Registered</th><th>Uploads</th>
            <th>Queued</th><th>Processing</th><th>Ready</th><th>Partial</th><th>Failed</th><th>Corrections</th></tr></thead>
          <tbody>{users.data.items.map(user => <tr key={user.account}>
            <td>{user.account}</td><td>{user.contact_email ?? '—'}</td>
            <td className="table-date">{dateTime(user.registered_at)}</td>
            <td>{user.uploads.toLocaleString()}</td><td>{user.queued.toLocaleString()}</td>
            <td>{user.processing.toLocaleString()}</td><td>{user.ready.toLocaleString()}</td>
            <td>{user.partial.toLocaleString()}</td><td>{user.failed.toLocaleString()}</td>
            <td>{user.corrections.toLocaleString()}</td>
          </tr>)}</tbody>
        </table></div>)}
      {(userOffset > 0 || users.data?.has_more) && <div className="pager">
        {userOffset > 0 && <button onClick={() => setUserOffset(Math.max(0, userOffset - 50))}>Previous</button>}
        {users.data?.has_more && <button onClick={() => setUserOffset(userOffset + 50)}>Next</button>}
      </div>}
    </section>

    <section className="panel library-table">
      <div className="section-title"><h2>Recent uploads</h2></div>
      {uploads.isPending && <p role="status">Loading uploads…</p>}
      {uploads.error && <p role="alert" className="error">{message(uploads.error)}</p>}
      {uploads.data && (uploads.data.items.length === 0
        ? <p>{query ? 'No uploads match this search.' : 'No PDFs have been uploaded yet.'}</p>
        : <div className="table-wrap"><table>
          <thead><tr><th>Filename</th><th>Type</th><th>Uploaded by</th><th>Contact email</th>
            <th>Uploaded</th><th>Pages</th><th>Status</th></tr></thead>
          <tbody>{uploads.data.items.map(upload => <tr key={upload.version_id}>
            <td>{upload.filename}</td><td>{kindLabels[upload.kind]}</td><td>{upload.account}</td>
            <td>{upload.contact_email ?? '—'}</td><td className="table-date">{dateTime(upload.uploaded_at)}</td>
            <td>{upload.page_count.toLocaleString()}</td><td>{outcomeLabels[upload.status] ?? upload.status}</td>
          </tr>)}</tbody>
        </table></div>)}
      {(uploadOffset > 0 || uploads.data?.has_more) && <div className="pager">
        {uploadOffset > 0 && <button onClick={() => setUploadOffset(Math.max(0, uploadOffset - 50))}>Previous</button>}
        {uploads.data?.has_more && <button onClick={() => setUploadOffset(uploadOffset + 50)}>Next</button>}
      </div>}
    </section>
  </>
}
