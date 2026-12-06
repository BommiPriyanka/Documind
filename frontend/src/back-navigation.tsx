import { ArrowLeft } from 'lucide-react'
import { Link, useLocation, useNavigate, type LinkProps } from 'react-router-dom'

export function DetailLink({ state, ...props }: LinkProps) {
  return <Link {...props} state={{ ...state, canGoBackInWorkspace: true }} />
}

export function BackButton({ fallback }: { fallback: string }) {
  const { state } = useLocation()
  const navigate = useNavigate()

  return <button type="button" className="back-link" onClick={() => {
    if (state?.canGoBackInWorkspace === true) navigate(-1)
    else navigate(fallback, { replace: true })
  }}><ArrowLeft size={16} aria-hidden="true" />Back</button>
}
