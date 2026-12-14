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
    <section className="mx-auto max-w-4xl">
      <div className="workspace-head">
      <p className="eyebrow">Workspaces</p>
      <h1 className="mt-2 text-4xl font-bold tracking-tight">Clients</h1>
      <p className="mt-2 text-ink-muted">
        A client is the brand or channel owner whose videos you clip. Their
        default caption style is applied to new jobs and monitors, and you
        can filter the Jobs list by client. Deleting a client keeps all
        their work — it just becomes unassigned.
      </p>

      <p className="mt-4 font-mono text-sm font-semibold">{clients.length} clients · {clients.reduce((sum, client) => sum + client.job_count, 0)} assigned jobs</p>
      </div>
      {error && (
        <p role="alert" className="mt-4 rounded-lg bg-red-50 px-4 py-3 text-red-800">
          {error}
        </p>
      )}

      <form onSubmit={add} className="card mt-6 space-y-5 p-5">
        <p className="eyebrow">Add a client</p>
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

      {clients.length === 0 ? (
        <div className="empty-state mt-6">
          No clients yet. Jobs without a client are simply “personal”.
        </div>
      ) : (
        <ul className="mt-6 space-y-3">
          {clients.map((client) => (
            <li key={client.id} className="card card-hover p-4 sm:p-5">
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
                <div className="flex flex-wrap items-center gap-3">
                  <span
                    className="h-10 w-10 shrink-0 rounded-xl border border-ink/10 shadow-[inset_0_0_0_1px_rgba(255,255,255,0.35),0_4px_10px_-4px_rgba(28,42,33,0.4)]"
                    style={{ backgroundColor: client.default_brand_color ?? '#ffff00' }}
                    title={`Brand colour ${client.default_brand_color ?? 'default'}`}
                    aria-hidden
                  />
                  <div className="min-w-0 flex-1">
                    <p className="truncate font-medium">{client.name}</p>
                    <p className="mt-0.5 font-mono text-xs text-ink-muted">
                      {TEMPLATE_LABELS[client.default_caption_template] ??
                        client.default_caption_template}{' '}
                      captions · {client.job_count} job{client.job_count === 1 ? '' : 's'}
                      {client.notes ? ` · ${client.notes}` : ''}
                    </p>
                  </div>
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
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}
