import { FileText } from 'lucide-react'

const statusLabels: Record<string, string> = {
  queued: 'Awaiting page text',
  processing: 'Processing',
  ready: 'Ready',
  partial: 'Needs attention',
  failed: 'Failed',
}

export function FileIcon({ kind }: { kind: string }) {
  return <span className="file-icon" data-kind={kind}><FileText size={17} aria-hidden="true" /></span>
}

export function DocumentStatus({ state, announce = false }: { state: string; announce?: boolean }) {
  return <span role={announce ? 'status' : undefined} className="status" data-state={state}>
    {statusLabels[state] ?? state}
  </span>
}
