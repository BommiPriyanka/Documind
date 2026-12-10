import { useState, type FormEvent } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { api, message } from './api'

export const roles = {
  admin: 'Workspace admin', public: 'Public user',
}
type Role = keyof typeof roles
type Member = { id: number; email: string; role: Role }
type Invitation = { id: number; email: string; role: Role; expires_at: string }
type InvitationLink = Pick<Invitation, 'id' | 'expires_at'> & { token: string }
type Event = { id: number; actor_email: string; subject_email: string; action: string; role: string;
  previous_role: string | null; created_at: string }
const historicalRoles: Record<string, string> = {
  analyst: 'Analyst (legacy)', reviewer: 'Finance reviewer (legacy)', viewer: 'Viewer (legacy)',
}
const roleName = (role: string) => roles[role as Role] ?? historicalRoles[role] ?? role

const actions: Record<string, string> = {
  member_invited: 'Invited', member_joined: 'Joined', invitation_revoked: 'Invitation revoked',
  role_changed: 'Role changed',
}

function RoleOptions() {
  return Object.entries(roles).map(([key, label]) => <option key={key} value={key}>{label}</option>)
}

function MemberRow({ member, onChange }: { member: Member; onChange: (id: number, role: Role) => Promise<void> }) {
  const [role, setRole] = useState(member.role)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setError(null)
    setBusy(true)
    try { await onChange(member.id, role) }
    catch (failure) { setError(failure) }
    finally { setBusy(false) }
  }

  return <tr>
    <td>{member.email}</td>
    <td><form className="access-role-form" onSubmit={save}>
      <select aria-label={'Role for ' + member.email} value={role} onChange={event => setRole(event.target.value as Role)}>
        <RoleOptions />
      </select>
      <button type="submit" className="source-link" disabled={busy || role === member.role}>Save role</button>
    </form>
      {error != null && <p role="alert" className="error">{message(error)}</p>}
    </td>
  </tr>
}

export function WorkspaceAccess() {
  const cache = useQueryClient()
  const [search, setSearch] = useState('')
  const [offset, setOffset] = useState(0)
  const [link, setLink] = useState<InvitationLink | null>(null)
  const [copied, setCopied] = useState(false)
  const [busy, setBusy] = useState(false)
  const [revoking, setRevoking] = useState<number | null>(null)
  const [error, setError] = useState<unknown>(null)
  const members = useQuery({
    queryKey: ['admin-members', search, offset],
    queryFn: () => api<{items: Member[]; has_more: boolean}>('/admin/members?' +
      new URLSearchParams({ q: search, offset: String(offset) })),
  })
  const invitations = useQuery({
    queryKey: ['admin-invitations'], queryFn: () => api<{items: Invitation[]}>('/admin/invitations'),
  })
  const activity = useQuery({
    queryKey: ['admin-activity'], queryFn: () => api<{items: Event[]}>('/admin/activity'),
  })

  const inviteUrl = link ? new URL('/activate#' + link.token, window.location.origin).href : ''

  async function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = event.currentTarget
    const data = Object.fromEntries(new FormData(form))
    setBusy(true)
    setCopied(false)
    setError(null)
    try {
      const result = await api<InvitationLink>('/admin/invitations', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data),
      })
      setLink(result)
      form.reset()
      await Promise.all([
        cache.invalidateQueries({ queryKey: ['admin-activity'] }),
        cache.invalidateQueries({ queryKey: ['admin-invitations'] }),
      ])
    } catch (failure) { setError(failure) }
    finally { setBusy(false) }
  }

  async function revoke(id: number) {
    setError(null)
    setRevoking(id)
    try {
      await api('/admin/invitations/' + id, { method: 'DELETE' })
      if (link?.id === id) setLink(null)
      await Promise.all([
        cache.invalidateQueries({ queryKey: ['admin-activity'] }),
        cache.invalidateQueries({ queryKey: ['admin-invitations'] }),
      ])
    } catch (failure) { setError(failure) }
    finally { setRevoking(null) }
  }

  async function changeRole(id: number, role: Role) {
    await api('/admin/members/' + id, {
      method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ role }),
    })
    await cache.invalidateQueries({ queryKey: ['session'] })
    await Promise.all([
      cache.invalidateQueries({ queryKey: ['admin-members'] }),
      cache.invalidateQueries({ queryKey: ['admin-activity'] }),
    ])
  }

  async function copy() {
    setCopied(false)
    try {
      await navigator.clipboard.writeText(inviteUrl)
      setCopied(true)
    } catch {
      document.getElementById('invitation-link')?.focus()
    }
  }

  return <>
    <header><div><h1>Users &amp; roles</h1><p>Manage access to this workspace.</p></div></header>
    <div className="access-grid">
      <section className="panel">
        <h2>Invite a member</h2>
        <form className="integrity-form" onSubmit={create}>
          <label>Email<input name="email" type="email" required maxLength={254} /></label>
          <label>Invitation role<select name="role" aria-label="Invitation role" defaultValue="public">
            <RoleOptions />
          </select></label>
          <button disabled={busy}>{busy ? 'Creating…' : 'Create invitation'}</button>
        </form>
        {error != null && <p role="alert" className="error">{message(error)}</p>}
        {link && <div className="access-link">
          <label htmlFor="invitation-link">One-time activation link</label>
          <input id="invitation-link" value={inviteUrl} readOnly onFocus={event => event.target.select()} />
          <p>Share privately with the invitee. Expires {new Date(link.expires_at).toLocaleString()}.</p>
          <button type="button" onClick={() => void copy()}>Copy link</button>
          {copied && <p role="status">Link copied.</p>}
        </div>}
      </section>
      <section className="panel">
        <h2>Members</h2>
        <label className="access-search">Search members<input type="search" value={search} maxLength={160}
          onChange={event => { setSearch(event.target.value); setOffset(0) }} /></label>
        {members.isPending && <p role="status">Loading members…</p>}
        {members.error && <p role="alert" className="error">{message(members.error)}</p>}
        {members.data?.items.length === 0 && <p>No members match this search.</p>}
        {!!members.data?.items.length && <div className="table-wrap"><table>
          <thead><tr><th>Account</th><th>Workspace role</th></tr></thead>
          <tbody>{members.data.items.map(member => <MemberRow key={member.id + member.role} member={member} onChange={changeRole} />)}</tbody>
        </table></div>}
        {(offset > 0 || members.data?.has_more) && <div className="pager">
          {offset > 0 && <button onClick={() => setOffset(offset - 50)}>Previous</button>}
          {members.data?.has_more && <button onClick={() => setOffset(offset + 50)}>Next</button>}
        </div>}
      </section>
      <section className="panel">
        <h2>Active invitations</h2>
        {invitations.error && <p role="alert" className="error">{message(invitations.error)}</p>}
        {invitations.data?.items.length === 0 && <p>No invitations awaiting activation.</p>}
        {!!invitations.data?.items.length && <div className="table-wrap"><table>
          <thead><tr><th>Account</th><th>Role</th><th>Action</th></tr></thead>
          <tbody>{invitations.data.items.map(entry => <tr key={entry.id}>
            <td>{entry.email}</td><td>{roles[entry.role]}</td><td><button type="button" className="source-link"
              disabled={revoking !== null} onClick={() => void revoke(entry.id)}>Revoke</button></td>
          </tr>)}</tbody>
        </table></div>}
      </section>
      <section className="panel">
        <h2>Recent access changes</h2>
        {activity.error && <p role="alert" className="error">{message(activity.error)}</p>}
        {activity.data?.items.length === 0 && <p>No access changes recorded.</p>}
        {!!activity.data?.items.length && <ul className="access-events">
          {activity.data.items.map(item => <li key={item.id}>
            <strong>{actions[item.action] ?? item.action} · {item.subject_email}</strong>
            <span>{item.previous_role ? roleName(item.previous_role) + ' → ' : ''}{roleName(item.role)}</span>
            <small>{item.actor_email} · {new Date(item.created_at).toLocaleString()}</small>
          </li>)}
        </ul>}
      </section>
    </div>
  </>
}

export function ActivateAccount() {
  const token = window.location.hash.slice(1)
  const [activated, setActivated] = useState<string | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [busy, setBusy] = useState(false)

  async function activate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const data = new FormData(event.currentTarget)
    if (data.get('password') !== data.get('confirmation')) {
      setError(new Error('The passwords don’t match.'))
      return
    }
    setBusy(true)
    setError(null)
    try {
      const result = await api<{email: string}>('/auth/activate', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ token, password: data.get('password') }),
      })
      window.history.replaceState(window.history.state, '', '/activate')
      setActivated(result.email)
    } catch (failure) { setError(failure) }
    finally { setBusy(false) }
  }

  return <main className="login">
    <div className="panel activation-panel">
      <h1>Activate account</h1>
      {activated ? <>
        <p>Your account is ready. Sign in with <strong>{activated}</strong>.</p>
        <Link className="button" to="/">Continue to sign in</Link>
      </> : token.length !== 43 ? <p role="alert" className="error">A valid invitation link is required.</p> :
        <form className="integrity-form" onSubmit={activate}>
          <p>Choose a password with at least 12 characters.</p>
          <label>New password<input name="password" type="password" autoComplete="new-password"
            minLength={12} maxLength={256} required /></label>
          <label>Confirm password<input name="confirmation" type="password" autoComplete="new-password"
            minLength={12} maxLength={256} required /></label>
          {error != null && <p role="alert" className="error">{message(error)}</p>}
          <button disabled={busy}>{busy ? 'Activating…' : 'Activate account'}</button>
        </form>}
    </div>
  </main>
}
