import { useState, type FormEvent } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useSearchParams } from 'react-router-dom'
import { DetailLink } from './back-navigation'
import { api, message } from './api'

type Scope = 'document' | 'pair' | 'comparison' | 'organization'
type IndexState = { indexed: number; semantic: number; pending: number; unavailable: number }
export type Citation = { document_id: number; version_id: number; filename: string; page: number; quote: string }
type SearchResponse = { retrieval: string; hits: Citation[]; index: IndexState }
type AnswerResponse = { status: 'answered' | 'abstained'; answer: string; citations: Citation[]; retrieval: string; index: IndexState }
type Choice = { id: number; version_id: number; filename: string; kind: string }
type ComparisonChoice = { id: number; invoice_filename: string; po_filename: string }
type IndexInfo = { status: string | null; processing_status: string; chunk_count: number; note: string | null }

export function EvidenceList({ citations }: { citations: Citation[] }) {
  return <ol className="assistant-evidence">
    {citations.map((entry, index) => <li key={entry.version_id + ':' + entry.page + ':' + index}>
      <DetailLink to={'/documents/' + entry.document_id + '?' + new URLSearchParams({
        version: String(entry.version_id), page: String(entry.page),
      })} state={{ citation: { page_number: entry.page, source_text: entry.quote } }}>
        {entry.filename} · Page {entry.page}
      </DetailLink>
      <blockquote>{entry.quote}</blockquote>
    </li>)}
  </ol>
}

export function Assistant({ canReindex, personal = false }: { canReindex: boolean; personal?: boolean }) {
  const [params, setParams] = useSearchParams()
  const [text, setText] = useState('')
  const [mode, setMode] = useState<'ask' | 'search'>('ask')
  const [busy, setBusy] = useState(false)
  const [indexing, setIndexing] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const [result, setResult] = useState<AnswerResponse | SearchResponse | null>(null)
  const [offset, setOffset] = useState(0)
  const cache = useQueryClient()
  const initialScope = params.get('scope')
  const scope: Scope = personal ? 'document' :
    initialScope === 'document' || initialScope === 'comparison' || initialScope === 'pair' ? initialScope : 'organization'
  const document = scope === 'document' ? Number(params.get('document')) || null : null
  const version = document ? Number(params.get('version')) || null : null
  const comparison = scope === 'comparison' ? Number(params.get('comparison')) || null : null

  const invoiceVersion = scope === 'pair' ? Number(params.get('invoice')) || null : null
  const poVersion = scope === 'pair' ? Number(params.get('po')) || null : null
  const invoices = useQuery({
    queryKey: ['assistant-invoices', offset], enabled: scope === 'pair',
    queryFn: () => api<{items: Choice[]; has_more: boolean}>('/documents?kind=invoice&offset=' + offset),
  })
  const purchaseOrders = useQuery({
    queryKey: ['assistant-purchase-orders', offset], enabled: scope === 'pair',
    queryFn: () => api<{items: Choice[]; has_more: boolean}>('/documents?kind=purchase_order&offset=' + offset),
  })

  const docs = useQuery({
    queryKey: ['assistant-documents', offset], enabled: scope === 'document',
    queryFn: () => api<{items: Choice[]; has_more: boolean}>('/documents?offset=' + offset),
  })
  const pairs = useQuery({
    queryKey: ['assistant-comparisons', offset], enabled: scope === 'comparison',
    queryFn: () => api<{items: ComparisonChoice[]; has_more: boolean}>('/matching?offset=' + offset),
  })
  const index = useQuery({
    queryKey: ['assistant-index', version], enabled: !!version,
    queryFn: () => api<IndexInfo>('/rag/versions/' + version + '/status'),
    refetchInterval: query => !query.state.data || query.state.data.status === 'queued' ||
      ['queued', 'processing'].includes(query.state.data.processing_status) ? 1500 : false,
  })

  function selectScope(next: Scope) {
    setResult(null)
    setError(null)
    setOffset(0)
    setParams({ scope: next })
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    void runQuery(mode, text.trim())
  }

  async function runQuery(action: 'ask' | 'search', query: string) {
    setBusy(true)
    setError(null)
    setResult(null)
    try {
      setResult(await api<AnswerResponse | SearchResponse>('/rag/' + action, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          scope, text: query, ...(document ? { document_id: document, version_id: version } : {}),
          ...(comparison ? { comparison_id: comparison } : {}),
          ...(scope === 'pair' ? { invoice_version_id: invoiceVersion, po_version_id: poVersion } : {}),
        }),
      }))
      if (version) void cache.invalidateQueries({ queryKey: ['assistant-index', version] })
    } catch (failure) { setError(failure) }
    finally { setBusy(false) }
  }

  async function reindex() {
    setIndexing(true)
    setError(null)
    try {
      await api('/rag/versions/' + version + '/reindex', { method: 'POST' })
      await cache.invalidateQueries({ queryKey: ['assistant-index', version] })
    } catch (failure) { setError(failure) }
    finally { setIndexing(false) }
  }

  const choices = scope === 'document' ? docs : pairs
  const hasMore = scope === 'pair' ? invoices.data?.has_more || purchaseOrders.data?.has_more : choices.data?.has_more
  const choicesError = scope === 'pair' ? invoices.error ?? purchaseOrders.error : choices.error

  function selectVersion(field: 'invoice' | 'po', value: string) {
    const next = new URLSearchParams(params)
    next.set(field, value)
    setParams(next)
    setResult(null)
    setError(null)
  }
  const indexLabel = index.data && ({
    queued: 'Indexing pending', ready: 'Keyword and semantic index ready',
    keyword_only: 'Keyword index ready', empty: 'No readable text to index',
  }[index.data.status ?? 'queued'] ?? 'Waiting for pages')

  return <>
    <header><div><h1>Document assistant</h1><p>{personal
      ? 'Ask questions about your document using retrieved page text and citations.'
      : 'Search page text or ask a question with citations.'}</p></div></header>
    <form className="panel assistant-form" onSubmit={submit}>
      <div className="detail-tabs" role="group" aria-label="Assistant mode">
        <button type="button" disabled={busy} aria-pressed={mode === 'ask'} onClick={() => { setMode('ask'); setResult(null) }}>Ask</button>
        <button type="button" disabled={busy} aria-pressed={mode === 'search'} onClick={() => { setMode('search'); setResult(null) }}>Search text</button>
      </div>
      {!personal && <label>Scope<select aria-label="Scope" value={scope} disabled={busy}
        onChange={event => selectScope(event.target.value as Scope)}>
          <option value="document">This document</option>
          <option value="pair">Choose an invoice and PO</option>
          <option value="comparison">Saved comparison</option>
          <option value="organization">Accessible organization documents</option>
        </select></label>}
      {scope === 'document' && <label>Document<select aria-label="Document" value={document ?? ''} disabled={busy}
        onChange={event => {
          const item = docs.data?.items.find(choice => choice.id === Number(event.target.value))
          if (item) {
            setParams({ scope: 'document', document: String(item.id), version: String(item.version_id) })
            setResult(null)
          }
        }}>
        <option value="" disabled>Choose a document</option>
        {document && !docs.data?.items.some(item => item.id === document) &&
          <option value={document}>Selected document {document}</option>}
        {docs.data?.items.map(item => <option key={item.id} value={item.id}>{item.filename}</option>)}
      </select></label>}
      {scope === 'pair' && ([
        ['invoice', 'Invoice', invoiceVersion, invoices], ['po', 'Purchase order', poVersion, purchaseOrders],
      ] as const).map(([field, label, selected, query]) => <label key={field}>{label}
        <select aria-label={label} value={selected ?? ''} disabled={busy} required onChange={event => selectVersion(field, event.target.value)}>
          <option value="" disabled>{query.isPending ? 'Loading…' : 'Choose ' + label.toLowerCase()}</option>
          {selected && !query.data?.items.some(item => item.version_id === selected) &&
            <option value={selected}>Selected version {selected}</option>}
          {query.data?.items.map(item => <option key={item.version_id} value={item.version_id}>{item.filename}</option>)}
        </select>
      </label>)}
      {scope === 'pair' && invoiceVersion && poVersion && <button type="button" disabled={busy}
        onClick={() => {
          const question = 'Compare the invoice and purchase order. What are the discrepancies?'
          setMode('ask')
          setText(question)
          void runQuery('ask', question)
        }}>
        Check invoice against PO
      </button>}
      {scope === 'comparison' && <label>Saved comparison<select aria-label="Saved comparison"
        value={comparison ?? ''} disabled={busy} onChange={event => {
          setParams({ scope: 'comparison', comparison: event.target.value })
          setResult(null)
        }}>
        <option value="" disabled>Choose an invoice and PO</option>
        {comparison && !pairs.data?.items.some(item => item.id === comparison) &&
          <option value={comparison}>Selected comparison {comparison}</option>}
        {pairs.data?.items.map(item => <option key={item.id} value={item.id}>
          {item.invoice_filename} / {item.po_filename}
        </option>)}
      </select></label>}
      {scope !== 'organization' && (offset > 0 || hasMore) && <div className="pager">
        {offset > 0 && <button type="button" disabled={busy} onClick={() => setOffset(offset - 50)}>Previous choices</button>}
        {hasMore && <button type="button" disabled={busy} onClick={() => setOffset(offset + 50)}>More choices</button>}
      </div>}
      {scope !== 'organization' && choicesError && <p role="alert" className="error">{message(choicesError)}</p>}
      {index.data && <div className="assistant-index">
        <p>{index.data.processing_status === 'failed' ? 'Page processing failed.' : indexLabel}
          {index.data.note ? ' · ' + index.data.note : ''}</p>
        {canReindex && ['ready', 'partial'].includes(index.data.processing_status) &&
          <button type="button" disabled={indexing} className="source-link" onClick={() => void reindex()}>
            Refresh index
          </button>}
      </div>}
      <label>{mode === 'ask' ? 'Question' : 'Search terms'}
        <textarea aria-label={mode === 'ask' ? 'Question' : 'Search terms'} rows={3} value={text} onChange={event => setText(event.target.value)} maxLength={500} required
          placeholder={mode === 'ask' ? 'What is the total on this invoice?' : 'Invoice number, terms, or a phrase'} />
      </label>
      <button disabled={busy || text.trim().length < 2 || (scope === 'document' && !document) ||
        (scope === 'comparison' && !comparison) || (scope === 'pair' && (!invoiceVersion || !poVersion))}>
        {busy ? 'Checking evidence…' : mode === 'ask' ? 'Ask question' : 'Search documents'}
      </button>
      {error != null && <p role="alert" className="error">{message(error)}</p>}
    </form>
    {result && <section className="panel match-findings" aria-live="polite">
      {'answer' in result ? <><h2>Answer</h2><p className="assistant-answer">{result.answer}</p></> : <h2>Search results</h2>}
      {result.index.pending > 0 && <p>Some selected documents are still being indexed.</p>}
      {result.index.unavailable > 0 && <p>Some selected documents have no readable search index.</p>}
      {result.retrieval === 'hosted_rag' && <p>AI answer based on the cited excerpts.</p>}
      {result.retrieval === 'keyword_fallback' && <p>The local embedding model is unavailable. Showing keyword results.</p>}
      {!('answer' in result) && result.hits.length === 0 && <p>No matching passages found.</p>}
      <EvidenceList citations={'answer' in result ? result.citations : result.hits} />
    </section>}
  </>
}
