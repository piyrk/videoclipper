import { useState } from 'react'
import type { FormEvent } from 'react'
import { login } from '../api'
import type { AuthState } from '../api'

interface Props {
  onLoggedIn: (state: AuthState) => void
}

/** Series 4 admin gate. This screen is rendered ONLY when the backend
 * reports auth_required=true (i.e. CLIPPER_ADMIN_PASSWORD is set on the
 * server). With no password configured it never appears — there is no
 * setup wizard and no first-run prompt. */
export default function Login({ onLoggedIn }: Props) {
  const [password, setPassword] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function submit(e: FormEvent) {
    e.preventDefault()
    setBusy(true)
    setError(null)
    try {
      const state = await login(password)
      if (state.authenticated) {
        onLoggedIn(state)
      } else {
        setError('Incorrect password')
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Login failed')
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="card mx-auto mt-10 max-w-md p-6 shadow-lift sm:p-8">
      <span
        className="flex h-11 w-11 items-center justify-center rounded-xl bg-[linear-gradient(135deg,#10b981_0%,#047857_60%,#065f46_100%)] shadow-glow"
        aria-hidden
      >
        <svg viewBox="0 0 24 24" className="ml-0.5 h-5 w-5" fill="white">
          <path d="M8 5.5v13l11-6.5z" />
        </svg>
      </span>
      <p className="eyebrow mt-5">Admin access</p>
      <h1 className="mt-2 text-3xl font-bold tracking-tight">
        This Clipper is password-protected
      </h1>
      <p className="mt-2 text-ink-muted">
        The owner enabled the optional admin password on this instance.
        Enter it to continue.
      </p>
      <form onSubmit={submit} className="mt-6 space-y-4">
        <div>
          <label htmlFor="admin_password" className="mb-1.5 block font-medium">
            Password
          </label>
          <input
            id="admin_password"
            type="password"
            autoFocus
            autoComplete="current-password"
            className="field"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
        </div>
        {error && (
          <p role="alert" className="rounded-lg bg-red-50 px-4 py-3 text-red-800">
            {error}
          </p>
        )}
        <button
          type="submit"
          className="btn-primary w-full"
          disabled={busy || password.length === 0}
        >
          {busy ? 'Checking…' : 'Log in'}
        </button>
      </form>
    </section>
  )
}
