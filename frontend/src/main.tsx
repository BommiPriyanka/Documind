import { useRef, useState, type FormEvent, type ReactNode } from 'react'
import { createRoot } from 'react-dom/client'
import { BrowserRouter, Link, NavLink, Navigate, Route, Routes, useNavigate, useLocation, useParams, useSearchParams } from 'react-router-dom'
import { QueryClient, QueryClientProvider, useQuery, useQueryClient } from '@tanstack/react-query'
import { ExtractedFields, type Extraction, type Source } from './extraction'
import {
  ChevronRight, ClipboardCheck, CloudUpload, FileStack, FileText, GitCompareArrows,
  Eye, EyeOff, LayoutDashboard, LogOut, Menu, Search, ShieldCheck, Sparkles, UploadCloud, Workflow, X,
} from 'lucide-react'
import { ActivateAccount, roles, WorkspaceAccess } from './access'
import { api, message, RequestError, root } from './api'
import { DocumentStatus, FileIcon } from './document-style'
import { ComparisonDetail, ComparisonHistory, NewComparison } from './matching'
import { BackButton, DetailLink } from './back-navigation'
import { DocumentHistory, CorrectionControls, type Correction } from './integrity'
import { Assistant } from './assistant'
import { Overview, ReviewQueue } from './reviews'
import { NewWorkflow, WorkflowDetail, WorkflowList } from './workflows'
import '@fontsource-variable/geist'
import './style.css'

const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
type Account = { email: string; personal?: boolean; role: keyof typeof roles }
type AuthOptions = { public_signup: boolean; upload_limit_mib: number; upload_page_limit: number; digital_only: boolean }
type LoginStart = { stage: 'collect_email' | 'verify_code'; challenge: string; email_hint?: string }
const authOptions = { queryKey: ['auth-options'], queryFn: () => api<AuthOptions>('/auth/options') }

type Page = { page_number: number; text: string; method: string; warning: string | null }
type Doc = {
  id: number; filename: string; kind: string; status: string; version_id: number;
  version: number; created_at: string; corrections?: Correction[]; page_count: number; attempts: number; error: string | null; pages: Page[]; extraction: Extraction | null;
}
type Catalog = { items: Doc[]; has_more: boolean }

const canWrite = (account: Account) => ['admin', 'analyst'].includes(account.role)
const navigation = [
  { path: '/', label: 'Overview', icon: LayoutDashboard },
  { path: '/documents', label: 'Document library', icon: FileStack },
  { path: '/upload', label: 'Upload PDF', icon: CloudUpload, write: true },
  { path: '/matching', label: 'Matching', icon: GitCompareArrows },
  { path: '/reviews', label: 'Review queue', icon: ClipboardCheck, team: true },
  { path: '/workflows', label: 'Workflows', icon: Workflow, team: true },
  { path: '/assistant', label: 'Assistant', icon: Sparkles },
  { path: '/admin', label: 'Users & roles', icon: ShieldCheck, admin: true },
]

function Brand() {
  return <span className="brand">
    <span className="brand-mark" aria-hidden="true"><FileText size={20} strokeWidth={2.2} /></span>
    <span>DocuMind <span className="brand-ai">AI</span></span>
  </span>
}

function ErrorMessage({ error }: { error: unknown }) {
  return error ? <p role="alert" className="error">{message(error)}</p> : null
}

function SignIn() {
  const cache = useQueryClient()
  const options = useQuery(authOptions)
  const [signingUp, setSigningUp] = useState(false)
  const [creatingAccount, setCreatingAccount] = useState(false)
  const [showPassword, setShowPassword] = useState(false)
  const [step, setStep] = useState<'credentials' | 'email' | 'code'>('credentials')
  const [challenge, setChallenge] = useState('')
  const [emailHint, setEmailHint] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  async function submitCredentials(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setBusy(true)
    setShowPassword(false)
    setError(null)
    try {
      const fields = Object.fromEntries(new FormData(event.currentTarget))
      let identity = String(fields.email ?? '')
      if (signingUp) {
        await api('/auth/sign-up', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            username: fields.username, email: fields.contact_email, password: fields.password,
          }),
        })
        setSigningUp(false)
        setCreatingAccount(true)
        identity = String(fields.username ?? '')
      }
      const result = await api<LoginStart>('/auth/sign-in', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email: identity, password: fields.password }),
      })
      setChallenge(result.challenge)
      setEmailHint(result.email_hint ?? '')
      setStep(result.stage === 'collect_email' ? 'email' : 'code')
    } catch (failure) { setError(failure) }
    finally { setBusy(false) }
  }
  async function submitEmail(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setBusy(true)
    setError(null)
    try {
      const fields = Object.fromEntries(new FormData(event.currentTarget))
      const result = await api<LoginStart>('/auth/email/enroll', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ challenge, email: fields.email }),
      })
      setChallenge(result.challenge)
      setEmailHint(result.email_hint ?? '')
      setStep('code')
    } catch (failure) { setError(failure) }
    finally { setBusy(false) }
  }
  async function submitCode(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setBusy(true)
    setError(null)
    try {
      const fields = Object.fromEntries(new FormData(event.currentTarget))
      await api('/auth/verify-login', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ challenge, code: fields.code }),
      })
      setCreatingAccount(false)
      await cache.invalidateQueries({ queryKey: ['session'] })
    } catch (failure) { setError(failure) }
    finally { setBusy(false) }
  }
  function backToCredentials() {
    setStep('credentials')
    setChallenge('')
    setEmailHint('')
    setCreatingAccount(false)
    setError(null)
  }
  return <main className="login">
    <div className="login-shell">
      <section className="login-brand">
        <Brand />
        <div className="login-preview" aria-hidden="true">
          <div className="login-sheet login-sheet-back" />
          <div className="login-sheet">
            <div className="login-file"><FileText size={25} strokeWidth={1.7} /></div>
            <i /><i /><i /><i />
            <div className="login-sheet-table"><span /><span /><span /></div>
          </div>
          <span className="login-verification"><ClipboardCheck size={25} /></span>
        </div>
        <div className="login-copy">
          <span className="login-kicker">DOCUMENT INTELLIGENCE</span>
          <h2>Make every document <span>work smarter.</span></h2>
          <p>One clear workspace for invoices, purchase orders, and finance reviews.</p>
          <div className="login-features" aria-label="Workspace features">
            <span>Smart extraction</span><span>Traceable review</span>
          </div>
        </div>
      </section>
      {step === 'credentials' && <form onSubmit={submitCredentials}>
        <h1>{signingUp ? 'Create an account' : 'Sign in'}</h1>
        <p>{signingUp ? 'Get a private workspace for invoices and purchase orders.' : 'Access your DocuMind workspace.'}</p>
        <label>{signingUp ? 'Username' : options.data?.public_signup ? 'Email or username' : 'Email'}
          <input name={signingUp ? 'username' : 'email'}
            type={signingUp ? 'text' : options.data?.public_signup ? 'text' : 'email'}
            autoComplete="username" maxLength={signingUp ? 32 : 254}
            placeholder={signingUp ? 'e.g. bommi_123' : undefined}
            aria-describedby={signingUp ? 'username-format' : undefined}
            title={signingUp ? 'Start with a letter or digit. Use 3–32 letters, digits, hyphens or underscores.' : undefined}
            pattern={signingUp ? '[a-zA-Z0-9][a-zA-Z0-9_\\-]{2,31}' : undefined} required />
        </label>
        {signingUp && <small id="username-format">Start with a letter or number. Use 3–32 letters, numbers, hyphens, or underscores.</small>}
        {signingUp && <label>Email for sign-in codes<input name="contact_email" type="email"
          autoComplete="email" maxLength={254} required /></label>}
        <label>Password<span className="password-input">
          <input name="password" type={showPassword ? 'text' : 'password'}
            autoComplete={signingUp ? 'new-password' : 'current-password'}
            minLength={signingUp ? 12 : undefined} maxLength={256} required />
          <button type="button" className="password-visibility" aria-label={showPassword ? 'Hide password' : 'Show password'}
            aria-pressed={showPassword} onClick={() => setShowPassword(!showPassword)}>
            {showPassword ? <EyeOff size={18} aria-hidden="true" /> : <Eye size={18} aria-hidden="true" />}
          </button>
        </span></label>
        {signingUp && <small>Use at least 12 characters and save your password.</small>}
        <ErrorMessage error={error} />
        <button disabled={busy}>{signingUp ? (busy ? 'Creating account…' : 'Create account') : (busy ? 'Signing in…' : 'Sign in')}</button>
        {options.data?.public_signup && <button type="button" className="source-link" disabled={busy} onClick={() => {
          setSigningUp(!signingUp)
          setShowPassword(false)
          setError(null)
        }}>{signingUp ? 'Back to sign in' : 'Create a personal account'}</button>}
      </form>}
      {step === 'email' && <form onSubmit={submitEmail}>
        <h1>Add a sign-in email</h1>
        <p>Enter an email address where we can send your verification code.</p>
        <label>Email address<input name="email" type="email" autoComplete="email" maxLength={254} required /></label>
        <ErrorMessage error={error} />
        <button disabled={busy}>{busy ? 'Sending code…' : 'Send verification code'}</button>
        <button type="button" className="source-link" disabled={busy} onClick={backToCredentials}>Back to sign in</button>
      </form>}
      {step === 'code' && <form onSubmit={submitCode}>
        <h1>{creatingAccount ? 'Verify your email' : 'Check your email'}</h1>
        <p>{creatingAccount
          ? <>Enter the 6-digit code sent to <strong>{emailHint}</strong> to finish creating your account. It expires in 10 minutes.</>
          : <>Enter the 6-digit code sent to <strong>{emailHint}</strong>. It expires in 10 minutes.</>}</p>
        <label>Verification code<input name="code" type="text" inputMode="numeric" autoComplete="one-time-code"
          pattern="[0-9]{6}" minLength={6} maxLength={6} required /></label>
        <ErrorMessage error={error} />
        <button disabled={busy}>{busy ? 'Verifying…' : creatingAccount ? 'Verify email and create account' : 'Verify and sign in'}</button>
        <button type="button" className="source-link" disabled={busy} onClick={backToCredentials}>
          Back to sign in
        </button>
      </form>}
    </div>
  </main>
}

function Workspace({ account, children }: { account: Account; children: ReactNode }) {
  const cache = useQueryClient()
  const { pathname } = useLocation()
  const [menuOpen, setMenuOpen] = useState(false)
  const topLevel = '/' + (pathname.split('/')[1] ?? '')
  const identity = account.personal ? account.email.split('@')[0] : account.email
  const currentPage = navigation.find(item => item.path === topLevel)?.label ?? 'Overview'
  const navigate = useNavigate()
  const [error, setError] = useState<unknown>(null)
  async function signOut() {
    try {
      await api('/auth/sign-out', { method: 'POST' })
      cache.removeQueries({ predicate: query => query.queryKey[0] !== 'session' })
      cache.setQueryData(['session'], null)
      navigate('/')
    } catch (failure) { setError(failure) }
  }
  return <div className="workspace">
    <a className="skip-link" href="#workspace-content">Skip to content</a>
    <aside className="workspace-sidebar" data-menu-open={menuOpen}>
      <div className="sidebar-header">
        <Link className="sidebar-brand" to="/" onClick={() => setMenuOpen(false)}><Brand /></Link>
        <button type="button" className="sidebar-toggle" aria-expanded={menuOpen} aria-controls="workspace-navigation"
          aria-label={menuOpen ? 'Close navigation' : 'Open navigation'} onClick={() => setMenuOpen(!menuOpen)}>
          {menuOpen ? <X size={22} /> : <Menu size={22} />}
        </button>
      </div>
      <nav aria-label="Workspace" id="workspace-navigation">
        {navigation.filter(item => (!account.personal || (!item.team && item.path !== '/')) && (!item.write || canWrite(account)) && (!item.admin || account.role === 'admin')).map(({ path, label, icon: Icon }) =>
          <NavLink key={path} to={path} end={path === '/'} onClick={() => setMenuOpen(false)}>
            <Icon size={17} strokeWidth={1.9} aria-hidden="true" />{label}
          </NavLink>)}
      </nav>
      <div className="account">
        <span className="account-avatar" aria-hidden="true">{account.email.slice(0, 2).toUpperCase()}</span>
        <div className="account-info"><div title={identity}>{identity}</div><small>{account.personal ? 'Personal workspace' : roles[account.role] ?? account.role}</small></div>
        <button type="button" className="sidebar-signout" aria-label="Sign out" title="Sign out" onClick={signOut}>
          <LogOut size={17} aria-hidden="true" />
        </button>
      </div>
    </aside>
    <div className="workspace-body">
      <div className="workspace-topbar">
        <nav aria-label="Breadcrumb">
          <Link to="/">Workspace</Link><ChevronRight size={14} aria-hidden="true" />
          <span>{currentPage}</span>
        </nav>
      </div>
      <main id="workspace-content" tabIndex={-1}><ErrorMessage error={error} />{children}</main>
    </div>
  </div>
}

function Library({ account }: { account: Account }) {
  const [search, setSearch] = useSearchParams()
  const offset = Math.max(0, Number.parseInt(search.get('offset') ?? '0', 10) || 0)
  const q = search.get('q')?.slice(0, 160) ?? ''
  const kind = search.get('kind') ?? 'all'
  const sort = search.get('sort') ?? 'newest'
  function filter(key: string, value: string) {
    const params = new URLSearchParams(search)
    params.set(key, value)
    if (key !== 'offset') params.delete('offset')
    setSearch(params, { replace: key === 'q' })
  }
  const list = useQuery({
    queryKey: ['documents', offset, q, kind, sort],
    queryFn: () => api<Catalog>('/documents?' + new URLSearchParams({ offset: String(offset), q, kind, sort })),
    refetchInterval: result => result.state.data?.items.some(doc => doc.status === 'queued') ? 1500 : false,
  })
  return <>
    <header><div><h1>Document library</h1><p>Invoices and purchase orders</p></div>
      {canWrite(account) && <DetailLink className="button" to="/upload"><CloudUpload size={17} aria-hidden="true" />Upload PDF</DetailLink>}</header>
    <div className="panel library-controls">
      <label>Search files<span className="search-control"><Search size={17} aria-hidden="true" />
        <input value={q} maxLength={160} placeholder="Search by filename" onChange={event => filter('q', event.target.value)} />
      </span></label>
      <label>Type<select aria-label="Document type" value={kind} onChange={event => filter('kind', event.target.value)}>
        <option value="all">All types</option><option value="invoice">Invoices</option>
        <option value="purchase_order">Purchase orders</option>
      </select></label>
      <label>Sort<select aria-label="Sort documents" value={sort} onChange={event => filter('sort', event.target.value)}>
        <option value="newest">Newest first</option><option value="oldest">Oldest first</option>
        <option value="filename">Filename</option>
      </select></label>
    </div>
    {list.isPending && <p role="status">Loading documents…</p>}
    <ErrorMessage error={list.error} />
    {list.data && <section className="panel library-table">
      {list.data.items.length === 0
        ? <p>{offset ? 'No documents on this page.' : q || kind !== 'all' ? 'No documents match these filters.' : 'No documents uploaded yet.'}</p>
        : <div className="table-wrap"><table>
          <thead><tr><th>Document</th><th>Type</th><th>Pages</th><th>Status</th><th>Uploaded</th></tr></thead>
          <tbody>{list.data.items.map(doc => <tr key={doc.id}>
            <td><DetailLink className="document-name" to={'/documents/' + doc.id}><FileIcon kind={doc.kind} /><span>{doc.filename}</span></DetailLink></td>
            <td>{doc.kind === 'invoice' ? 'Invoice' : 'Purchase order'}</td>
            <td>{doc.page_count}</td><td><DocumentStatus state={doc.status} /></td>
            <td className="table-date">{new Date(doc.created_at).toLocaleDateString()}</td>
          </tr>)}</tbody>
        </table></div>}
      {(offset > 0 || list.data.has_more) && <div className="pager">
        {offset > 0 && <button onClick={() => filter('offset', String(Math.max(0, offset - 50)))}>Previous</button>}
        {list.data.has_more && <button onClick={() => filter('offset', String(offset + 50))}>Next</button>}
      </div>}
    </section>}
  </>
}

function Upload() {
  const options = useQuery(authOptions).data
  const navigate = useNavigate()
  const { state } = useLocation()
  const cache = useQueryClient()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const [selected, setSelected] = useState<File | null>(null)
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    if (selected) form.set('file', selected)
    setBusy(true)
    setError(null)
    try {
      const result = await api<{ id: number }>('/documents', { method: 'POST', body: form })
      void cache.invalidateQueries({ queryKey: ['documents'] })
      void cache.invalidateQueries({ queryKey: ['overview'] })
      navigate('/documents/' + result.id, { replace: true, state })
    } catch (failure) { setError(failure) }
    finally { setBusy(false) }
  }
  return <>
    <BackButton fallback="/documents" />
    <header><div><h1>Upload PDF</h1>{options && <p>
      Up to {options.upload_limit_mib} MiB and {options.upload_page_limit} pages per document.
      {options.digital_only && ' PDFs must contain selectable text.'}
    </p>}</div></header>
    <form className="panel upload" onSubmit={submit}>
      <label>Document type<select name="kind"><option value="invoice">Invoice</option>
        <option value="purchase_order">Purchase order</option></select></label>
      <label className="drop" onDragOver={event => event.preventDefault()} onDrop={event => {
        event.preventDefault()
        setSelected(event.dataTransfer.files[0] ?? null)
      }}>
        <span className="upload-symbol"><UploadCloud size={25} aria-hidden="true" /></span>
        <strong>{selected ? selected.name : 'Drop your PDF here'}</strong>
        <span className="drop-action">{selected ? 'Choose a different file' : 'Browse files'}</span>
        <input className="visually-hidden" aria-label="Choose PDF" name="file" type="file" accept=".pdf,application/pdf"
          required={!selected} onChange={event => setSelected(event.target.files?.[0] ?? null)} />
      </label>
      <ErrorMessage error={error} />
      {error instanceof RequestError && error.documentId && <Link to={'/documents/' + error.documentId + (error.versionId ? '?version=' + error.versionId : '')}>Open existing document</Link>}
      <button disabled={busy}>{busy ? 'Uploading…' : 'Upload and read PDF'}</button>
    </form>
  </>
}

function Detail({ account }: { account: Account }) {
  const { id } = useParams<{id: string}>()
  const [search, setSearch] = useSearchParams()
  const location = useLocation()
  const citation = location.state?.citation as Source | undefined
  const [retryError, setRetryError] = useState<unknown>(null)
  const [retrying, setRetrying] = useState(false)
  const [refreshed, setRefreshed] = useState(false)
  const retryOperation = useRef<{ version: number; id: string } | null>(null)
  const cache = useQueryClient()
  const version = search.get('version')
  const [source, setSource] = useState<Source | null>(null)
  const pdfDialog = useRef<HTMLDialogElement>(null)
  const [pdfPreview, setPdfPreview] = useState<{ url: string; page: number } | null>(null)
  const doc = useQuery({
    queryKey: ['document', id, version],
    queryFn: () => api<Doc>('/documents/' + id + (version ? '?version_id=' + encodeURIComponent(version) : '')),
    refetchInterval: result => {
      const value = result.state.data
      return value && (['queued', 'processing'].includes(value.status) ||
        (value.status !== 'failed' && !value.extraction)) ? 1200 : false
    },
  })
  async function retry() {
    if (!doc.data) return
    const target = doc.data.version_id
    if (retryOperation.current?.version !== target) {
      retryOperation.current = { version: target, id: crypto.randomUUID() }
    }
    setRetrying(true)
    setRetryError(null)
    try {
      const params = new URLSearchParams({ version_id: String(target), operation_id: retryOperation.current.id })
      await api('/documents/' + id + '/retry?' + params, { method: 'POST' })
      retryOperation.current = null
      await Promise.all([
        doc.refetch(),
        cache.invalidateQueries({ queryKey: ['activity', doc.data.id] }),
        cache.invalidateQueries({ queryKey: ['versions', doc.data.id] }),
      ])
    } catch (failure) { setRetryError(failure) }
    finally { setRetrying(false) }
  }
  async function refreshExtraction() {
    if (!doc.data) return
    const document = doc.data
    setRetrying(true)
    setRetryError(null)
    setRefreshed(false)
    try {
      await api('/documents/' + document.id + '/versions/' + document.version_id + '/refresh-extraction', { method: 'POST' })
      await Promise.all([
        doc.refetch(),
        cache.invalidateQueries({ queryKey: ['activity', document.id] }),
        cache.invalidateQueries({ queryKey: ['assistant-index', document.version_id] }),
        cache.invalidateQueries({ queryKey: ['po-candidates'] }),
      ])
      setRefreshed(true)
    } catch (failure) { setRetryError(failure) }
    finally { setRetrying(false) }
  }
  if (doc.isPending) return <p role="status">Loading document…</p>
  if (!doc.data) return <ErrorMessage error={doc.error} />
  const data = doc.data
  const number = Math.min(data.page_count, Math.max(1, Number.parseInt(search.get('page') ?? '1', 10) || 1))
  const page = data.pages.find(item => item.page_number === number)
  const pdf = root + '/documents/' + id + '/versions/' + data.version_id + '/pdf'
  const showText = search.has('page') && search.get('view') !== 'fields'
  const selectedSource = source ?? citation
  const snippet = selectedSource?.page_number === number ? selectedSource.source_text : undefined
  const match = snippet && page ? page.text.indexOf(snippet) : -1
  function showPage(params: Record<string, string>) {
    setSearch(version ? { ...params, version } : params, { replace: true, state: location.state })
  }
  function openPdf(pageNumber: number) {
    setPdfPreview({ url: pdf, page: pageNumber })
    pdfDialog.current?.showModal()
  }
  function showSource(item: Source) {
    setSource(item)
    showPage({ page: String(item.page_number), view: 'fields' })
    openPdf(item.page_number)
  }
  return <>
    <BackButton fallback="/documents" />
    <header><div><h1>{data.filename}</h1><p>Version {data.version} · {data.page_count} {data.page_count === 1 ? 'page' : 'pages'}</p></div>
      <div className="header-actions">
        <DocumentStatus state={data.status} announce />
        <button type="button" className="source-link" onClick={() => openPdf(number)}>View PDF</button>
        {canWrite(account) && data.extraction && ['ready', 'partial'].includes(data.status) &&
          data.page_count <= 10 && data.pages.length > 0 && data.pages.every(page => page.method === 'native') &&
          !data.corrections?.some(correction => correction.line_key) &&
          <button type="button" className="source-link" disabled={retrying} onClick={() => void refreshExtraction()}>
            {retrying ? 'Working…' : 'Refresh extraction'}
          </button>}
        {data.extraction && <Link className="source-link" to={'/assistant?' + new URLSearchParams({
          scope: 'document', document: String(data.id), version: String(data.version_id),
        })}>Ask about document</Link>}
        {!version && canWrite(account) && data.kind === 'invoice' && data.extraction &&
          ['ready', 'partial'].includes(data.status) && <DetailLink className="button" to={'/matching/new/' + id}>Compare with PO</DetailLink>}
        {!account.personal && canWrite(account) && data.kind === 'invoice' && <DetailLink className="source-link" to={'/workflows/new?' +
          new URLSearchParams({ invoice: String(data.version_id) })}>Start workflow</DetailLink>}
      </div></header>
    <ErrorMessage error={doc.error ?? retryError} />
    {refreshed && <p role="status">Extraction refreshed.</p>}
    {data.error && <p role="alert" className="error">{data.error}</p>}
    {canWrite(account) && ['partial', 'failed'].includes(data.status) && data.attempts < 3 &&
      <button disabled={retrying} onClick={retry}>Retry unread pages</button>}
    <DocumentHistory key={data.id} documentId={data.id} versionId={data.version_id} writable={canWrite(account)} />
    <dialog key={pdf} ref={pdfDialog} className="panel pdf-dialog" aria-labelledby="pdf-dialog-title"
      onClose={() => setPdfPreview(null)}>
      <div className="section-title">
        <h2 id="pdf-dialog-title">Original PDF</h2>
        <div className="pdf-dialog-actions">
          {pdfPreview?.url === pdf && <a href={pdf + '#page=' + pdfPreview.page} target="_blank" rel="noreferrer">Open in new tab</a>}
          <button type="button" className="source-link" onClick={() => pdfDialog.current?.close()}>Close</button>
        </div>
      </div>
      {pdfPreview?.url === pdf && <iframe title={'Original PDF, page ' + pdfPreview.page}
        src={pdf + '#page=' + pdfPreview.page} />}
    </dialog>
    <section className="panel document-information">
      <nav className="detail-tabs" aria-label="Document information">
        <button aria-pressed={!showText} onClick={() => showPage({ page: String(number), view: 'fields' })}>
          Extracted fields
        </button>
        <button aria-pressed={showText} onClick={() => showPage({ page: String(number) })}>Page text</button>
      </nav>
      {showText ? <>
        <div className="section-title"><h2>Page text</h2><label>Page
          <select aria-label="Page" value={number} onChange={event => {
            setSource(null)
            showPage({ page: event.target.value })
          }}>
            {Array.from({ length: data.page_count }, (_, index) => <option key={index}>{index + 1}</option>)}
          </select></label></div>
        {page
          ? <><span className="status">{page.method === 'ocr' ? 'OCR' : 'Native text'}</span>
              {page.warning && <p role="alert" className="error">{page.warning}</p>}
              {match >= 0 && snippet
                ? <pre>{page.text.slice(0, match)}<mark>{snippet}</mark>{page.text.slice(match + snippet.length)}</pre>
                : page.text && <pre>{page.text}</pre>}</>
          : <p>{data.status === 'queued' ? 'Page text will appear after processing.' : 'No page text is available.'}</p>}
      </> : <>
        <h2>Extracted fields</h2>
        {data.extraction
          ? <><ExtractedFields extraction={data.extraction} kind={data.kind} onSource={showSource}
              correctedFields={new Set(data.corrections?.map(correction => correction.field))} />
              <CorrectionControls key={data.version_id} documentId={data.id} versionId={data.version_id}
                extraction={data.extraction} kind={data.kind} corrections={data.corrections ?? []}
                writable={canWrite(account) && ['ready', 'partial'].includes(data.status)} /></>
          : <p>{data.status === 'failed' ? 'No extracted fields are available.' : 'Fields will appear after processing.'}</p>}
      </>}
    </section>
  </>
}

function isSessionConnectionError(error: unknown) {
  return error instanceof TypeError || (error instanceof RequestError && [502, 503, 504].includes(error.status))
}

function App() {
  const { pathname } = useLocation()
  const session = useQuery({
    queryKey: ['session'],
    enabled: pathname !== '/activate',
    retry: (failures, error) => failures < 3 &&
      !(error instanceof RequestError && error.status === 504) && isSessionConnectionError(error),
    queryFn: async ({ signal }) => {
      const controller = new AbortController()
      const timeoutId = window.setTimeout(() => controller.abort(), 20_000)
      const abort = () => controller.abort()
      signal.addEventListener('abort', abort, { once: true })
      try {
        return await api<Account>('/auth/me', { signal: controller.signal })
      } catch (error) {
        if (controller.signal.aborted && !signal.aborted) {
          throw new RequestError('The backend API did not respond in time.', 504)
        }
        if (error instanceof RequestError && error.status === 401) return null
        throw error
      } finally {
        window.clearTimeout(timeoutId)
        signal.removeEventListener('abort', abort)
      }
    },
  })
  if (pathname === '/activate') return <ActivateAccount />
  if (session.isPending) return <main className="login" role="status">Loading workspace…</main>
  if (session.error) return <main className="login"><div>
    {session.error instanceof RequestError && session.error.status === 504
      ? <p role="alert" className="error">The backend API did not respond. Check that the service is running, then retry.</p>
      : isSessionConnectionError(session.error)
      ? <p role="alert" className="error">Couldn’t connect to DocuMind. Try again in a moment.</p>
      : <ErrorMessage error={session.error} />}
    <button disabled={session.isFetching} onClick={() => void session.refetch()}>
      {session.isFetching ? 'Connecting…' : 'Retry'}
    </button>
  </div></main>
  if (!session.data) return <SignIn />
  const account = session.data
  return <Workspace account={account}><Routes>
    <Route path="/" element={account.personal ? <Navigate to="/documents" replace /> : <Overview canUpload={canWrite(account)} />} />
    <Route path="/documents" element={<Library account={account} />} />
    <Route path="/admin" element={account.role === 'admin' ? <WorkspaceAccess /> : <Navigate to="/" replace />} />
    <Route path="/reviews" element={account.personal ? <Navigate to="/matching" replace /> : <ReviewQueue />} />
    <Route path="/assistant" element={<Assistant canReindex={canWrite(account) && !account.personal} personal={account.personal} />} />
    <Route path="/workflows" element={account.personal ? <Navigate to="/matching" replace /> : <WorkflowList canStart={canWrite(account)} />} />
    <Route path="/workflows/new" element={!account.personal && canWrite(account) ? <NewWorkflow /> : <Navigate to="/workflows" replace />} />
    <Route path="/workflows/:id" element={account.personal ? <Navigate to="/matching" replace /> : <WorkflowDetail canManage={canWrite(account)} />} />
    <Route path="/upload" element={canWrite(account) ? <Upload /> : <Navigate to="/" replace />} />
    <Route path="/documents/:id" element={<Detail account={account} />} />
    <Route path="/matching" element={<ComparisonHistory canWrite={canWrite(account)} />} />
    <Route path="/matching/new/:invoiceId" element={canWrite(account) ? <NewComparison /> : <Navigate to="/matching" replace />} />
    <Route path="/matching/:id" element={<ComparisonDetail showTeamTools={!account.personal} analystEmail={account.role === 'analyst' ? account.email : undefined} canRequest={canWrite(account)} canDecide={account.role === 'reviewer'} />} />
    <Route path="*" element={<Navigate to="/" replace />} />
  </Routes></Workspace>
}

createRoot(document.getElementById('root')!).render(
  <QueryClientProvider client={client}><BrowserRouter><App /></BrowserRouter></QueryClientProvider>,
)
