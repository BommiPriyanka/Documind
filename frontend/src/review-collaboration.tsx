import { useRef, type FormEvent } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api, message } from './api'
import { EvidenceList, type Citation } from './assistant'

export type ReviewQuestion = {
  id: number; finding_position: number; citation: Citation; reviewer_email: string; analyst_email: string;
  question: string; answer: string | null; created_at: string; answered_at: string | null;
}
export type ReviewFinding = {
  position: number; label: string; invoice_source: { page_number: number } | null;
  po_source: { page_number: number } | null;
}
type Participant = { id: number; email: string; role: 'reviewer' | 'analyst' }
type ReviewAssignment = {
  id: number; assigned_to: number | null; assigned_email: string | null; due_date: string | null;
  status: string; questions: ReviewQuestion[];
}

export function ReviewCollaboration({ item, canAssign, canAsk, analystEmail, findings, busy, save }: {
  item: ReviewAssignment; canAssign: boolean; canAsk: boolean; analystEmail?: string;
  findings: ReviewFinding[]; busy: boolean;
  save: (url: string, body: string, method?: string) => Promise<boolean>;
}) {
  const operation = useRef<{ text: string; id: string } | null>(null)
  const path = '/reviews/' + item.id
  const pending = item.status === 'pending'
  const participants = useQuery({
    queryKey: ['review-participants', item.id],
    queryFn: () => api<Participant[]>(path + '/participants'),
    enabled: pending && (canAssign || canAsk),
  })
  const reviewers = participants.data?.filter(person => person.role === 'reviewer') ?? []
  const analysts = participants.data?.filter(person => person.role === 'analyst') ?? []
  const sources = findings.flatMap(finding => (['invoice', 'po'] as const).flatMap(side => {
    const source = finding[side === 'invoice' ? 'invoice_source' : 'po_source']
    return source ? [{
      value: finding.position + ':' + side,
      label: finding.label + ' · ' + (side === 'po' ? 'PO' : 'Invoice') + ' page ' + source.page_number,
    }] : []
  }))

  function assign(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const data = new FormData(event.currentTarget)
    void save(path + '/assignment', JSON.stringify({
      assigned_to: data.get('reviewer') ? Number(data.get('reviewer')) : null,
      due_date: data.get('due_date') || null,
    }), 'PATCH')
  }

  async function ask(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = event.currentTarget
    const data = new FormData(form)
    const [position, side] = String(data.get('citation')).split(':')
    const values = { analyst_id: Number(data.get('analyst')), finding_position: Number(position),
      side, question: data.get('question') }
    const text = JSON.stringify(values)
    if (operation.current?.text !== text) operation.current = { text, id: crypto.randomUUID() }
    if (await save(path + '/questions', JSON.stringify({ ...values, operation_id: operation.current.id }))) {
      operation.current = null
      form.reset()
    }
  }

  return <>
    <h3>Assignment</h3>
    <p>{item.assigned_email ?? 'Unassigned'}{item.due_date && ' · Due ' + item.due_date}</p>
    {participants.error && <p role="alert" className="error">{message(participants.error)}</p>}
    {pending && canAssign && participants.data && <form key={item.assigned_to + ':' + item.due_date}
      className="integrity-form" onSubmit={assign}>
      <label>Finance reviewer<select name="reviewer" defaultValue={item.assigned_to ?? ''}>
        <option value="">Unassigned</option>
        {item.assigned_to !== null && !reviewers.some(person => person.id === item.assigned_to) &&
          <option value={item.assigned_to} disabled>{item.assigned_email} (role changed)</option>}
        {reviewers.map(person => <option key={person.id} value={person.id}>{person.email}</option>)}
      </select></label>
      <label>Due date<input name="due_date" type="date" defaultValue={item.due_date ?? ''} /></label>
      <button disabled={busy}>Save assignment</button>
    </form>}
    <h3>Case questions</h3>
    {item.questions.length === 0 && <p>No questions have been asked.</p>}
    {pending && canAsk && participants.data && (analysts.length && sources.length ? <form
      className="integrity-form" onSubmit={event => void ask(event)}>
      <label>Ask an analyst<select name="analyst" required defaultValue="">
        <option value="" disabled>Choose an analyst</option>
        {analysts.map(person => <option key={person.id} value={person.id}>{person.email}</option>)}
      </select></label>
      <label>Finding citation<select name="citation" required defaultValue="">
        <option value="" disabled>Choose a citation</option>
        {sources.map(source => <option key={source.value} value={source.value}>{source.label}</option>)}
      </select></label>
      <label>Question<textarea name="question" rows={3} maxLength={2000} required /></label>
      <button disabled={busy}>Send question</button>
    </form> : <p>Sending a question requires a workspace analyst and a finding with page evidence.</p>)}
    {!!item.questions.length && <ul className="decision-history">
      {item.questions.map(entry => <li key={entry.id}>
        <strong>{findings.find(finding => finding.position === entry.finding_position)?.label ?? 'Finding'}</strong>
        <p>{entry.question}</p>
        <small>{entry.reviewer_email} → {entry.analyst_email} · {new Date(entry.created_at).toLocaleString()}</small>
        <EvidenceList citations={[entry.citation]} />
        {entry.answer !== null ? <>
          <strong>Analyst response</strong><p>{entry.answer}</p>
          <small>{entry.analyst_email} · {entry.answered_at && new Date(entry.answered_at).toLocaleString()}</small>
        </> : analystEmail === entry.analyst_email ? <form className="integrity-form" onSubmit={event => {
          event.preventDefault()
          const data = new FormData(event.currentTarget)
          void save(path + '/questions/' + entry.id + '/answer', JSON.stringify({ answer: data.get('answer') }))
        }}>
          <label>Response<textarea name="answer" rows={3} maxLength={2000} required /></label>
          <button disabled={busy}>Save response</button>
        </form> : <p>Awaiting analyst response.</p>}
      </li>)}
    </ul>}
  </>
}
