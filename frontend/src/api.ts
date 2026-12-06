export const root = '/api/v1'

export class RequestError extends Error {
  constructor(message: string, readonly status: number, readonly documentId?: number, readonly versionId?: number) { super(message) }
}

export async function api<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetch(root + path, {
    ...options, headers: { 'X-DocuMind-Request': '1', ...options?.headers },
  })
  if (!response.ok) {
    const body = await response.json().catch(() => ({}))
    throw new RequestError(typeof body.detail === 'string' ? body.detail : 'The request could not be completed.',
      response.status, body.id, body.version_id)
  }
  return response.status === 204 ? undefined as T : response.json()
}

export const message = (error: unknown) => error instanceof Error ? error.message : 'Something went wrong.'
