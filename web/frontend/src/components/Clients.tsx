import { useCallback, useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { createClient, deleteClient, listClients, updateClient } from '../api'
import type { Client } from '../api'

const TEMPLATE_LABELS: Record<string, string> = {
  classic: 'Classic',
  bold: 'Bold',
  minimal: 'Minimal',
}

/** Series 4 workspaces: a client is the brand/channel owner whose work
 * this is. Clients carry default caption look (template + brand colour)
 * that new jobs and monitors inherit, and give the Jobs view a filter.
 * They are NOT accounts — nobody logs in as a client. */
export default function Clients() {
  const [clients, setClients] = useState<Client[]>([])
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  // Add-form state.
  const [name, setName] = useState('')
  const [template, setTemplate] = useState('classic')
  const [color, setColor] = useState('#ffff00')
  const [notes, setNotes] = useState('')

  // Inline edit state (one client at a time).
  const [editId, setEditId] = useState<string | null>(null)
  const [openId, setOpenId] = useState<string | null>(null)
  const [editName, setEditName] = useState('')
  const [editTemplate, setEditTemplate] = useState('classic')
  const [editColor, setEditColor] = useState('#ffff00')
  const [editNotes, setEditNotes] = useState('')

  const refresh = useCallback(async () => {
    try {
      setClients(await listClients())
      setError(null)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not reach the backend')
    }
  }, [])

  useEffect(() => {
    void refresh()
  }, [refresh])

  async function add(e: FormEvent) {
    e.preventDefault()
    setBusy(true)
    setError(null)
    try {
      await createClient({
        name: name.trim(),
        default_caption_template: template,
        default_brand_color: color || null,
        notes: notes.trim(),
      })
      setName('')
      setNotes('')
      setTemplate('classic')
      setColor('#ffff00')
      await refresh()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not add the client')
    } finally {
      setBusy(false)
    }
  }

  function startEdit(client: Client) {
    setEditId(client.id)
    setEditName(client.name)
    setEditTemplate(client.default_caption_template)
    setEditColor(client.default_brand_color ?? '#ffff00')
    setEditNotes(client.notes)
  }

  async function saveEdit(id: string) {
    setBusy(true)
    setError(null)
    try {
      await updateClient(id, {
        name: editName.trim(),
        default_caption_template: editTemplate,
        default_brand_color: editColor || null,
        notes: editNotes.trim(),
      })
      setEditId(null)
      await refresh()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not save the client')
    } finally {
      setBusy(false)
    }
  }

  async function remove(client: Client) {
    if (
      !window.confirm(
        `Delete client “${client.name}”? Their jobs and monitors are kept — they just become unassigned.`,
      )
    ) {
      return
    }
    setBusy(true)
    setError(null)
    try {
      await deleteClient(client.id)
      await refresh()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not delete the client')
    } finally {
      setBusy(false)
    }
  }

  return (
    <section>
      <div className="workspace-head flex flex-wrap items-end gap-5">
        <div className="min-w-0 flex-1">
          <p className="pg-kicker">Workspaces with their own defaults</p>
          <h1 className="pg-title">Every channel, its own flavour.</h1>
          <p className="pg-lede">
            Caption style, brand colour and language travel with the
            client — you just approve. Deleting a client keeps all their
            work — it just becomes unassigned.
          </p>
          <p className="num mt-4 text-sm font-semibold">
            {clients.length} clients ·{' '}
            {clients.reduce((sum, client) => sum + client.job_count, 0)} assigned jobs
          </p>
        </div>
        <a href="#add-client" className="btn-primary">+ Add client</a>
      </div>
      {error && (
        <p role="alert" className="mt-4 rounded-lg bg-red-50 px-4 py-3 text-red-800">
          {error}
        </p>
      )}

      {clients.length === 0 ? (
        <div className="empty-state mt-6">
          No clients yet. Jobs without a client are simply “personal”.
        </div>
      ) : (
        <ul className="mt-6 grid gap-4 md:grid-cols-2 xl:grid-cols-3">
          {clients.map((client) => (
            <li key={client.id} className="card card-hover flex flex-col p-4 sm:p-5">
              {editId === client.id ? (
                <div className="space-y-4">
                  <div className="grid gap-4 sm:grid-cols-2">
                    <div>
                      <label htmlFor={`edit_name_${client.id}`} className="mb-1.5 block font-medium">
                        Name
                      </label>
                      <input
                        id={`edit_name_${client.id}`}
                        type="text"
                        required
                        className="field"
                        value={editName}
                        onChange={(e) => setEditName(e.target.value)}
                      />
                    </div>
                    <div>
                      <label htmlFor={`edit_template_${client.id}`} className="mb-1.5 block font-medium">
                        Default caption style
                      </label>
                      <select
                        id={`edit_template_${client.id}`}
                        className="field"
                        value={editTemplate}
                        onChange={(e) => setEditTemplate(e.target.value)}
                      >
                        <option value="classic">Classic</option>
                        <option value="bold">Bold</option>
                        <option value="minimal">Minimal</option>
                      </select>
                    </div>
                  </div>
                  <div className="grid gap-4 sm:grid-cols-2">
                    <div>
                      <label htmlFor={`edit_color_${client.id}`} className="mb-1.5 block font-medium">
                        Default brand colour
                      </label>
                      <input
                        id={`edit_color_${client.id}`}
                        type="color"
                        className="field h-11 w-16 cursor-pointer p-1"
                        value={editColor}
                        onChange={(e) => setEditColor(e.target.value)}
                      />
                    </div>
                    <div>
                      <label htmlFor={`edit_notes_${client.id}`} className="mb-1.5 block font-medium">
                        Notes
                      </label>
                      <input
                        id={`edit_notes_${client.id}`}
                        type="text"
                        className="field"
                        value={editNotes}
                        onChange={(e) => setEditNotes(e.target.value)}
                      />
                    </div>
                  </div>
                  <p className="flex gap-2">
                    <button
                      type="button"
                      className="btn-primary"
                      disabled={busy || !editName.trim()}
                      onClick={() => void saveEdit(client.id)}
                    >
                      Save
                    </button>
                    <button
                      type="button"
                      className="btn-secondary"
                      onClick={() => setEditId(null)}
                    >
                      Cancel
                    </button>
                  </p>
                </div>
              ) : (
                <div className="flex flex-col gap-3">
                  <div className="flex items-center gap-3">
                  <span
                    className="grid h-[46px] w-[46px] shrink-0 place-items-center rounded-full text-lg font-extrabold"
                    style={{
                      backgroundColor: client.default_brand_color ?? '#12d98c',
                      color: '#04150c',
                      fontFamily: 'var(--font-display)',
                    }}
                    title={`Brand colour ${client.default_brand_color ?? 'default'}`}
                    aria-hidden
                  >
                    {(client.name || '?').trim().charAt(0).toUpperCase()}
                  </span>
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-[15px] font-semibold">{client.name}</p>
                    <p className="mt-0.5 font-mono text-xs text-ink-muted">
                      {TEMPLATE_LABELS[client.default_caption_template] ??
                        client.default_caption_template}{' '}
                      captions · {client.job_count} job{client.job_count === 1 ? '' : 's'}
                      {client.notes ? ` · ${client.notes}` : ''}
                    </p>
                  </div>
                  </div>
                  <p className="flex flex-wrap gap-1.5">
                    <span className="pg-pill ok">{TEMPLATE_LABELS[client.default_caption_template] ?? client.default_caption_template} captions</span>
                    <span className="pg-pill">{client.job_count} job{client.job_count === 1 ? '' : 's'}</span>
                    {client.default_brand_color && <span className="pg-pill">brand {client.default_brand_color}</span>}
                  </p>
                  {openId === client.id && (
                    <div className="rounded-[13px] border border-ink/10 bg-[var(--panel2)] p-3.5 text-sm">
                      <p className="font-semibold">Workspace defaults</p>
                      <ul className="num mt-1.5 space-y-1 text-ink-muted">
                        <li>Caption style: {TEMPLATE_LABELS[client.default_caption_template] ?? client.default_caption_template}</li>
                        <li>Brand colour: {client.default_brand_color ?? 'not set'}</li>
                        <li>Assigned jobs: {client.job_count}</li>
                        <li>Since: {new Date(client.created_at * 1000).toLocaleDateString()}</li>
                        {client.notes && <li>Notes: {client.notes}</li>}
                      </ul>
                      <p className="mt-2 text-xs text-ink-muted">
                        New jobs and monitors picked for this client inherit
                        these defaults. Filter their work on the Jobs page.
                      </p>
                    </div>
                  )}
                  <div className="mt-auto flex flex-wrap gap-2">
                    <button
                      type="button"
                      className="btn-primary flex-1"
                      aria-expanded={openId === client.id}
                      onClick={() => setOpenId(openId === client.id ? null : client.id)}
                    >
                      {openId === client.id ? 'Close workspace' : 'Open workspace'}
                    </button>
                    <button
                      type="button"
                      className="btn-secondary"
                      onClick={() => startEdit(client)}
                    >
                      Edit
                    </button>
                    <button
                      type="button"
                      className="btn-secondary hover:border-red-300 hover:text-red-700"
                      disabled={busy}
                      onClick={() => void remove(client)}
                    >
                      Delete
                    </button>
                  </div>
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
      <form id="add-client" onSubmit={add} className="card mt-8 scroll-mt-28 space-y-5 p-5">
        <div className="card-head"><h2>Add a client</h2><span className="sub">its own defaults</span></div>
        <div className="grid gap-4 sm:grid-cols-2">
          <div>
            <label htmlFor="client_name" className="mb-1.5 block font-medium">
              Name
            </label>
            <input
              id="client_name"
              type="text"
              required
              placeholder="e.g. FitWithRaj"
              className="field"
              value={name}
              onChange={(e) => setName(e.target.value)}
            />
          </div>
          <div>
            <label htmlFor="client_template" className="mb-1.5 block font-medium">
              Default caption style
            </label>
            <select
              id="client_template"
              className="field"
              value={template}
              onChange={(e) => setTemplate(e.target.value)}
            >
              <option value="classic">Classic — the original look</option>
              <option value="bold">Bold — bigger, boxed, uppercase</option>
              <option value="minimal">Minimal — small and low</option>
            </select>
          </div>
        </div>
        <div className="grid gap-4 sm:grid-cols-2">
          <div>
            <label htmlFor="client_color" className="mb-1.5 block font-medium">
              Default brand colour
            </label>
            <input
              id="client_color"
              type="color"
              className="field h-11 w-16 cursor-pointer p-1"
              value={color}
              onChange={(e) => setColor(e.target.value)}
            />
          </div>
          <div>
            <label htmlFor="client_notes" className="mb-1.5 block font-medium">
              Notes
            </label>
            <input
              id="client_notes"
              type="text"
              placeholder="Anything worth remembering about this client"
              className="field"
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
            />
          </div>
        </div>
        <button type="submit" className="btn-primary w-full" disabled={busy || !name.trim()}>
          {busy ? 'Adding…' : 'Add client'}
        </button>
      </form>

    </section>
  )
}
